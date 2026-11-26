"""One daily forecasting run: check the inputs, choose a model, forecast, correct, check, store.

Order of fallbacks, recorded as the run status:
  ok        ICON and ECMWF pass the checks: two-model forecast
  degraded  one of them fails: ICON-only models (a failed ICON leaves no model set and leads to fallback)
  fallback  no usable weather: the actual generation of the same hour two days earlier, never silently
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .. import models
from . import quality
from .contracts import TECHS, ContractError, delivery_hours
from .registry import MODEL_SETS, PUBLICATION_LAG_DAYS, Registry, code_version, design, frame_hash
from .store import Store

CORRECTION_DAYS = 30


def issue_time(day: str) -> pd.Timestamp:
    """The forecast for `day` is made on the previous day; data from before this moment may be used."""
    return pd.Timestamp(day, tz="UTC") - pd.Timedelta(days=PUBLICATION_LAG_DAYS - 1)


def long_actuals(actuals: pd.DataFrame, hours: pd.DatetimeIndex) -> pd.DataFrame:
    a = actuals.reindex(hours)
    parts = [pd.DataFrame({"ts_utc": hours, "tech": t, "actual_mw": a[t].to_numpy(),
                           "tso_mw": a[f"{t}_tso"].to_numpy()}) for t in TECHS]
    out = pd.concat(parts, ignore_index=True)
    return out.dropna(subset=["actual_mw", "tso_mw"], how="all")


class Pipeline:
    def __init__(self, provider, registry: Registry, store: Store, root: Path):
        self.provider, self.registry, self.store, self.root = provider, registry, store, Path(root)

    def ensure_models(self, month: str, model_set: str) -> dict:
        if not self.registry.exists(month, model_set):
            self.registry.train(self.provider, month, model_set, self.root)
        return self.registry.load(month, model_set)

    def choose_set(self, hours: pd.DatetimeIndex) -> tuple[str | None, list[dict]]:
        """The richest model set whose weather sources all pass the blocking checks."""
        records, usable = [], {}
        for source in sorted({s for srcs in MODEL_SETS.values() for s in srcs}):
            try:
                weather = self.provider.weather(source, hours)
                checks = quality.weather_checks(weather, hours, source)
            except (ContractError, FileNotFoundError, RuntimeError, OSError) as err:
                checks = [quality.record(f"load_failed: {type(err).__name__}", source, "block", 1, 0, False)]
            records += checks
            usable[source] = not quality.blocked(checks, source)
        for name, sources in MODEL_SETS.items():          # ordered from richest to poorest
            if all(usable[s] for s in sources):
                return name, records
        return None, records

    def correct(self, raw: pd.Series, tech: str, issued: pd.Timestamp) -> pd.Series:
        """Rolling level correction from the stored forecasts and actuals known at issue time."""
        past = self.store.history(tech, issued, CORRECTION_DAYS + 5).dropna(subset=["raw_mw", "actual_mw"])
        if past["raw_mw"].count() < 24 * CORRECTION_DAYS // 2:
            return raw
        series = pd.concat([past["raw_mw"], raw])
        actual = pd.concat([past["actual_mw"], pd.Series(0.0, index=raw.index)])
        out = models.rolling_scale(series, actual, CORRECTION_DAYS, PUBLICATION_LAG_DAYS)
        return out.reindex(raw.index)

    def run(self, day: str, note: str = "") -> dict:
        hours = delivery_hours(day)
        issued = issue_time(day)
        actuals = self.provider.actuals()
        self.store.upsert_actuals(long_actuals(actuals, actuals.index[(actuals.index < issued)
                                                                        & (actuals.index >= issued
                                                                           - pd.Timedelta(days=40))]))
        cap = self.provider.capacity(hours)
        model_set, records = self.choose_set(hours)
        records += quality.actual_checks(actuals, issued)
        month = f"{pd.Timestamp(day):%Y-%m}"
        forecast, raw, input_hash, status = {}, {}, None, "fallback"
        if model_set is not None:
            fitted, _ = self.ensure_models(month, model_set)
            inputs = []
            for tech in TECHS:
                phys, full = design(self.provider, MODEL_SETS[model_set], tech, hours)
                phys, full = phys.ffill(limit=2).bfill(limit=2), full.ffill(limit=2).bfill(limit=2)
                full = full.fillna(full.mean()).fillna(0.0)
                inputs.append(full)
                cf = self.registry.predict(fitted, tech, phys.fillna(0.0), full)
                raw[tech] = cf * cap[tech]
                forecast[tech] = np.minimum(self.correct(raw[tech], tech, issued), cap[tech])
            input_hash = frame_hash(pd.concat(inputs, axis=1))
            status = "ok" if model_set == next(iter(MODEL_SETS)) else "degraded"
        else:
            for tech in TECHS:
                persisted = actuals[tech].reindex(hours - pd.Timedelta(days=PUBLICATION_LAG_DAYS))
                raw[tech] = pd.Series(persisted.to_numpy(), index=hours)
                forecast[tech] = raw[tech].copy()
        f = pd.DataFrame(forecast)
        tso = pd.DataFrame({t: actuals[f"{t}_tso"].reindex(hours) for t in TECHS})
        output = quality.forecast_checks(f, cap, tso)
        records += output
        published = not quality.blocked(output)
        if not published:
            status = "rejected"
        run = {"run_id": f"{day}_{uuid.uuid4().hex[:8]}", "created_at": datetime.now(timezone.utc),
               "delivery_date": pd.Timestamp(day).date(), "status": status, "model_set": model_set,
               "model_month": month if model_set else None, "code_version": code_version(self.root),
               "input_hash": input_hash, "note": note}
        table = pd.concat([pd.DataFrame({"ts_utc": hours, "tech": t, "raw_mw": raw[t].to_numpy(),
                                         "forecast_mw": forecast[t].to_numpy(), "capacity_mw": cap[t].to_numpy()})
                           for t in TECHS], ignore_index=True) if published else pd.DataFrame()
        self.store.save_run(run, table, records)
        failed = [r for r in records if not r["passed"]]
        return {**run, "hours": len(hours), "published": published,
                "failed_checks": [f"{r['source']}:{r['check']}={r['value']:.3g}" for r in failed]}

    def score(self, start: str, end: str) -> int:
        """Store the actuals of a period so that the error views are complete."""
        actuals = self.provider.actuals()
        hours = pd.date_range(delivery_hours(start)[0], delivery_hours(end)[-1], freq="h")
        return self.store.upsert_actuals(long_actuals(actuals, hours))
