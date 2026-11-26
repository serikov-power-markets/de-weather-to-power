"""Quality checks on the data flows and on the forecast before it is published.

Every check returns a record (check, source, severity, value, threshold, passed). Severity "block" means the
input or output must not be used; "warn" means it is used and reported.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .contracts import TECHS, WEATHER

MAX_MISSING_SHARE = 0.02      # share of missing point-hours a weather source may have
FROZEN_HOURS = 24             # identical values over this many hours at one point count as a stuck feed
MAX_ACTUAL_AGE_DAYS = 4       # newest actual generation older than this is stale
MAX_TSO_GAP = 0.20            # forecast minus TSO forecast, share of installed capacity, averaged over the day
MAX_RAMP = 0.25               # hour-to-hour change as a share of installed capacity


def record(check: str, source: str, severity: str, value: float, threshold: float, passed: bool) -> dict:
    return {"check": check, "source": source, "severity": severity, "value": float(value),
            "threshold": float(threshold), "passed": bool(passed)}


def longest_constant_run(x: np.ndarray) -> int:
    """Length of the longest run of identical non-missing values."""
    best = run = 0
    previous = np.nan
    for v in x:
        run = run + 1 if v == previous else (0 if np.isnan(v) else 1)
        previous = v
        best = max(best, run)
    return best


def weather_checks(weather: dict[str, pd.DataFrame], hours: pd.DatetimeIndex, source: str) -> list[dict]:
    out = []
    frames = {v: weather[v].reindex(hours) for v in WEATHER}
    missing = float(np.mean([f.isna().to_numpy().mean() for f in frames.values()]))
    out.append(record("missing_share", source, "block", missing, MAX_MISSING_SHARE, missing <= MAX_MISSING_SHARE))
    outside = sum(int(((f < WEATHER[v].low) | (f > WEATHER[v].high)).to_numpy().sum()) for v, f in frames.items())
    out.append(record("values_out_of_range", source, "block", outside, 0, outside == 0))
    # wind at 100 m is the variable a stuck feed shows first; radiation is legitimately constant at night
    runs = max(longest_constant_run(frames["wind_speed_100m"][c].to_numpy()) for c in frames["wind_speed_100m"])
    out.append(record("longest_constant_wind_hours", source, "block", runs, FROZEN_HOURS - 1, runs < FROZEN_HOURS))
    return out


def actual_checks(actuals: pd.DataFrame, asof: pd.Timestamp) -> list[dict]:
    seen = actuals[actuals.index < asof]
    newest = seen[list(TECHS)].dropna().index.max() if len(seen) else pd.NaT
    age = (asof - newest).total_seconds() / 86400 if pd.notna(newest) else np.inf
    negative = int((seen[list(TECHS)] < 0).to_numpy().sum())
    return [record("actuals_age_days", "smard", "warn", age, MAX_ACTUAL_AGE_DAYS, age <= MAX_ACTUAL_AGE_DAYS),
            record("negative_generation", "smard", "warn", negative, 0, negative == 0)]


def forecast_checks(forecast: pd.DataFrame, capacity: pd.DataFrame, tso: pd.DataFrame | None) -> list[dict]:
    """forecast and capacity: hour x technology in MW."""
    out = []
    for t in TECHS:
        f, c = forecast[t], capacity[t]
        bad = int((f.isna() | (f < 0) | (f > c)).sum())
        out.append(record("outside_zero_to_capacity", t, "block", bad, 0, bad == 0))
        ramp = float((f.diff().abs() / c).max())
        out.append(record("max_hourly_ramp", t, "warn", ramp, MAX_RAMP, ramp <= MAX_RAMP))
        if tso is not None and tso[t].notna().all():
            gap = float(((f - tso[t]).abs() / c).mean())
            out.append(record("mean_gap_to_tso", t, "warn", gap, MAX_TSO_GAP, gap <= MAX_TSO_GAP))
    return out


def blocked(records: list[dict], source: str | None = None) -> bool:
    return any(r["severity"] == "block" and not r["passed"] and (source is None or r["source"] == source)
               for r in records)
