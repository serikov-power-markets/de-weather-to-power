"""Statistical post-processing of a combined forecast: correct its residual and give it an uncertainty band.

Gradient boosting predicts actual minus combined forecast (median) and its 10% and 90% quantiles from the
combined forecast, the spread between providers, the hour and the season; refitted every month on the data
published before the month starts.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from .vendors import LAG_DAYS

QUANTILES = (0.1, 0.5, 0.9)


def features(frame: pd.DataFrame, combined: pd.Series) -> pd.DataFrame:
    hour = combined.index.hour
    day = combined.index.day_of_year
    return pd.DataFrame({
        "combined": combined, "spread": frame.std(axis=1), "range": frame.max(axis=1) - frame.min(axis=1),
        "hour_sin": np.sin(2 * np.pi * hour / 24), "hour_cos": np.cos(2 * np.pi * hour / 24),
        "doy_sin": np.sin(2 * np.pi * day / 365.25), "doy_cos": np.cos(2 * np.pi * day / 365.25),
        "ramp": combined.diff(3)}, index=combined.index)


def rolling(frame: pd.DataFrame, combined: pd.Series, actual: pd.Series, test_start: str,
            min_days: int = 90, seed: int = 0) -> pd.DataFrame:
    """Columns q10, q50 (corrected forecast) and q90 on the hours from test_start."""
    x = features(frame, combined)
    y = actual - combined
    months = pd.date_range(pd.Timestamp(test_start, tz="UTC"), combined.index.max(), freq="MS")
    out = []
    for m0 in months:
        train = (x.index < m0 - pd.Timedelta(days=LAG_DAYS - 1)) & y.notna() & x["combined"].notna()
        test = (x.index >= m0) & (x.index < m0 + pd.offsets.MonthBegin(1))
        if train.sum() < min_days * 24 or not test.any():
            continue
        part = pd.DataFrame(index=x.index[test])
        for q in QUANTILES:
            model = HistGradientBoostingRegressor(loss="quantile", quantile=q, max_iter=150, learning_rate=0.05,
                                                  max_leaf_nodes=15, min_samples_leaf=100, random_state=seed)
            model.fit(x[train].to_numpy(), y[train].to_numpy())
            part[f"q{int(q * 100)}"] = combined[test] + model.predict(x[test].to_numpy())
        out.append(part)
    res = pd.concat(out)
    res = pd.DataFrame(np.sort(res.to_numpy(), axis=1), index=res.index, columns=res.columns)  # no crossing
    return res.clip(lower=0)


def calibrate(q: pd.DataFrame, actual: pd.Series, window_days: int = 60, coverage: float = 0.8) -> pd.DataFrame:
    """Conformal correction of the band: widen (or narrow) both ends day by day by the quantile of the recent
    published conformity scores max(q10 - y, y - q90)."""
    y = actual.reindex(q.index)
    score = pd.concat([q["q10"] - y, y - q["q90"]], axis=1).max(axis=1)
    days = q.index.floor("D")
    shift = pd.Series(0.0, index=q.index)
    for day in days.unique():
        end = day - pd.Timedelta(days=LAG_DAYS - 1)
        past = score[(score.index < end) & (score.index >= end - pd.Timedelta(days=window_days))].dropna()
        if len(past) >= 24 * 20:
            shift[days == day] = past.quantile(coverage)
    out = q.copy()
    out["q10"] = np.minimum(q["q10"] - shift, q["q50"]).clip(lower=0)
    out["q90"] = np.maximum(q["q90"] + shift, q["q50"])
    return out


def pinball(actual: pd.Series, forecast: pd.Series, q: float) -> float:
    d = actual - forecast
    return float(np.maximum(q * d, (q - 1) * d).mean())
