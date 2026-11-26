"""Model registry: one directory per training month with the fitted models and a manifest.

The manifest records what a model was trained on (period, rows, input hash, code version, parameters), so a
stored forecast can be traced back to its model and data.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from .. import __version__, features, models
from ..sites import all_sites
from .contracts import TECHS, check_actuals, check_weather

MODEL_SETS = {"nwp2": ("icon", "ecmwf"), "icon": ("icon",)}
WINDOW_DAYS = 365
PUBLICATION_LAG_DAYS = 2      # actual generation of day D-2 is the newest available when day D is forecast
MIN_TRAIN_HOURS = 150 * 12


def code_version(root: Path) -> str:
    try:
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True,
                             timeout=20, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        rev = "unknown"
    return f"{__version__}+{rev}"


def frame_hash(frame: pd.DataFrame) -> str:
    h = hashlib.sha256()
    h.update(",".join(map(str, frame.columns)).encode())
    h.update(frame.index.asi8.tobytes())
    h.update(np.ascontiguousarray(frame.to_numpy(dtype=float)).round(6).tobytes())
    return h.hexdigest()[:16]


def design(provider, sources: tuple[str, ...], tech: str, hours: pd.DatetimeIndex):
    """(physical features, full features) of one technology for a set of weather sources."""
    sites = all_sites()
    on = sites.loc[sites.kind == "onshore", "name"].tolist()
    off = sites.loc[sites.kind == "offshore", "name"].tolist()
    phys, full = [], []
    for src in sources:
        weather = provider.weather(src, hours)
        check_weather(weather, on + off, src)
        p, f = features.build(weather, tech, on, off)
        phys.append(p.add_prefix(f"{src}_"))
        full.append(f.add_prefix(f"{src}_"))
    return pd.concat(phys, axis=1), pd.concat(full, axis=1)


class Registry:
    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def path(self, month: str, model_set: str) -> Path:
        return self.folder / f"{month}_{model_set}"

    def exists(self, month: str, model_set: str) -> bool:
        return (self.path(month, model_set) / "manifest.json").exists()

    def train(self, provider, month: str, model_set: str, root: Path, seed: int = 0) -> dict:
        """Fit the three models per technology for forecasts of `month` (YYYY-MM) on the last year of data
        known before the month starts."""
        m0 = pd.Timestamp(f"{month}-01", tz="UTC")
        end = m0 - pd.Timedelta(days=PUBLICATION_LAG_DAYS - 1)
        hours = pd.date_range(end - pd.Timedelta(days=WINDOW_DAYS), end, freq="h", inclusive="left")
        actuals = provider.actuals()
        check_actuals(actuals)
        cap = provider.capacity(hours)
        fitted, rows, hashes = {}, {}, {}
        for tech in TECHS:
            phys, full = design(provider, MODEL_SETS[model_set], tech, hours)
            y = actuals[tech].reindex(hours) / cap[tech]
            ok = phys.notna().all(axis=1) & full.notna().all(axis=1) & y.notna()
            if tech == "solar":
                ok &= phys.sum(axis=1) > 0
            if ok.sum() < MIN_TRAIN_HOURS:
                raise ValueError(f"{tech} {model_set} {month}: only {int(ok.sum())} training hours")
            fitted[tech] = {}
            for name in models.MODELS:
                x = phys if name == "linear" else full
                fitted[tech][name] = models.make(name, seed).fit(x[ok].to_numpy(), y[ok].to_numpy())
            fitted[tech]["columns"] = {"phys": list(phys.columns), "full": list(full.columns)}
            rows[tech] = int(ok.sum())
            hashes[tech] = frame_hash(pd.concat([full[ok], y[ok].rename("y")], axis=1))
        manifest = {"month": month, "model_set": model_set, "sources": list(MODEL_SETS[model_set]),
                    "train_start": str(hours[0]), "train_end_exclusive": str(end), "rows": rows,
                    "data_hash": hashes, "code_version": code_version(root), "seed": seed,
                    "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        out = self.path(month, model_set)
        out.mkdir(parents=True, exist_ok=True)
        joblib.dump(fitted, out / "models.joblib", compress=3)
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest

    def load(self, month: str, model_set: str) -> tuple[dict, dict]:
        """Models written by this package on this machine (joblib files are code: never load foreign ones)."""
        out = self.path(month, model_set)
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        return joblib.load(out / "models.joblib"), manifest

    @staticmethod
    def predict(fitted: dict, tech: str, phys: pd.DataFrame, full: pd.DataFrame) -> pd.Series:
        """Mean of the three models as a capacity factor; solar is zero when no point has irradiance."""
        cols = fitted[tech]["columns"]
        if list(phys.columns) != cols["phys"] or list(full.columns) != cols["full"]:
            raise ValueError(f"{tech}: features differ from those the model was trained on")
        preds = [np.clip(fitted[tech][n].predict((phys if n == "linear" else full).to_numpy()), 0.0, 1.0)
                 for n in models.MODELS]
        cf = pd.Series(np.mean(preds, axis=0), index=phys.index)
        if tech == "solar":
            cf[phys.sum(axis=1) <= 0] = 0.0
        return cf
