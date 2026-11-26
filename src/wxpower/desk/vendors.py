"""Benchmark forecast providers: who is most accurate, when, and whether the ranking is stable.

A "provider" is any hourly day-ahead forecast. Here the TSO forecast and the models of this repository stand in
for external vendors; the functions only need a frame with one column per provider and the actual generation.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .. import metrics

LAG_DAYS = 2             # errors of day D-2 are the newest known when day D is forecast


def errors(frame: pd.DataFrame, actual: pd.Series) -> pd.DataFrame:
    return frame.sub(actual, axis=0)


def monthly(frame: pd.DataFrame, actual: pd.Series, capacity: pd.Series) -> pd.DataFrame:
    """nMAE (% of installed capacity) by month and provider."""
    e = errors(frame, actual).abs().div(capacity, axis=0) * 100
    month = e.index.tz_convert("Europe/Berlin").strftime("%Y-%m")
    return e.groupby(month).mean()[e.groupby(month).size() >= 240]      # a few hours are not a month


def regimes(actual: pd.Series, price: pd.Series | None = None) -> dict[str, pd.Series]:
    """Boolean masks: low and high generation, fast ramps and negative prices."""
    low, high = actual.quantile([0.2, 0.8])
    ramp = actual.diff(3).abs()
    out = {"all hours": pd.Series(True, index=actual.index), "low generation (bottom 20%)": actual <= low,
           "high generation (top 20%)": actual >= high, "ramps (top 10% of 3 h changes)": ramp >= ramp.quantile(0.9)}
    if price is not None:
        out["negative prices"] = price.reindex(actual.index) < 0
    return out


def by_regime(frame: pd.DataFrame, actual: pd.Series, price: pd.Series | None = None) -> pd.DataFrame:
    rows = []
    for name, mask in regimes(actual, price).items():
        e = errors(frame[mask], actual[mask])
        for provider in frame:
            rows.append({"regime": name, "provider": provider, "hours": int(mask.sum()),
                         "mae": e[provider].abs().mean(), "bias": e[provider].mean()})
    return pd.DataFrame(rows)


def leaderboard(frame: pd.DataFrame, actual: pd.Series, window_days: int = 30) -> pd.DataFrame:
    """For every day the provider with the lowest MAE over the previous window, known with the publication lag."""
    daily = errors(frame, actual).abs().resample("D").mean()
    rolling = daily.rolling(window_days, min_periods=window_days // 2).mean().shift(LAG_DAYS).dropna()
    return pd.DataFrame({"leader": rolling.idxmin(axis=1), "mae": rolling.min(axis=1)})


def summary(frame: pd.DataFrame, actual: pd.Series, capacity: pd.Series, reference: str) -> pd.DataFrame:
    """MAE, nMAE, bias, RMSE, share of months ranked first and the Diebold-Mariano test against a reference."""
    m = monthly(frame, actual, capacity)
    first = m.idxmin(axis=1).value_counts() / len(m)
    rows = []
    for p in frame:
        e = (frame[p] - actual).dropna()
        row = {"provider": p, "mae": e.abs().mean(), "nmae_pct": (e.abs() / capacity).mean() * 100,
               "rmse": float(np.sqrt((e ** 2).mean())), "bias": e.mean(),
               "months_ranked_first": float(first.get(p, 0.0))}
        if p != reference:
            stat, pvalue = metrics.diebold_mariano(actual, frame[p], frame[reference])
            row.update(dm_stat=stat, dm_p=pvalue)
        rows.append(row)
    return pd.DataFrame(rows).sort_values("mae")
