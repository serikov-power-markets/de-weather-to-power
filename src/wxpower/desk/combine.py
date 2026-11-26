"""Meta-forecasts: combine providers day by day using only errors published before the forecast is made.

  equal           mean of the available providers
  median          median of the available providers
  best of past    the provider with the lowest MAE of the last window
  inverse error   weights proportional to 1 / MAE^2 over the last window
  regression      non-negative least squares on the last window (weights need not add to one)
  online          exponentially weighted aggregation of daily absolute errors with a small share of equal weights,
                  so that a provider can come back after a bad spell

A provider without a value for a day is left out of that day and the weights of the others are rescaled.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.optimize import nnls

from .vendors import LAG_DAYS

METHODS = ("equal", "median", "best of past", "inverse error", "regression", "online")


def _rescale(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """values: hours x providers (NaN where missing); weights per provider."""
    present = ~np.isnan(values)
    w = present * weights
    total = w.sum(axis=1, keepdims=True)
    fallback = present / np.maximum(present.sum(axis=1, keepdims=True), 1)
    w = np.where(total > 1e-12, w / np.maximum(total, 1e-12), fallback)
    out = np.nansum(np.where(present, values, 0.0) * w, axis=1)
    return np.where(present.any(axis=1), out, np.nan)


def combine(frame: pd.DataFrame, actual: pd.Series, method: str, window_days: int = 30, eta: float = 4.0,
            share: float = 0.02, scale: float | None = None) -> pd.Series:
    """eta: learning rate of the online method per unit of relative daily error; scale: error unit (default: the
    mean absolute error of the equal combination over the first window)."""
    if method not in METHODS:
        raise ValueError(method)
    values = frame.to_numpy(float)
    days = frame.index.floor("D")
    unique = days.unique()
    abs_err = (frame.sub(actual, axis=0)).abs().resample("D").mean().reindex(unique)
    out = np.full(len(frame), np.nan)
    k = frame.shape[1]
    log_w = np.zeros(k)
    used = 0                                                 # days already fed to the online weights
    for i, day in enumerate(unique):
        hours = days == day
        block = values[hours]
        known_end = day - pd.Timedelta(days=LAG_DAYS - 1)    # errors strictly before this day are published
        history = abs_err[abs_err.index < known_end]
        recent = history.iloc[-window_days:]
        enough = len(recent) >= window_days // 2
        weights = np.full(k, 1.0 / k)
        if method == "median":
            out[hours] = np.nanmedian(block, axis=1)
            continue
        if method == "best of past" and enough:
            score = recent.mean().to_numpy()
            available = ~np.isnan(block).all(axis=0)
            score = np.where(available & ~np.isnan(score), score, np.inf)
            weights = np.eye(k)[int(np.argmin(score))]
        elif method == "inverse error" and enough:
            score = recent.mean().to_numpy()
            weights = np.where(np.isnan(score), 0.0, 1.0 / np.maximum(score, 1e-9) ** 2)
        elif method == "regression" and enough:
            mask = (days < known_end) & (days >= known_end - pd.Timedelta(days=3 * window_days))
            a, b = values[mask], actual.to_numpy()[mask]
            ok = ~np.isnan(a).any(axis=1) & ~np.isnan(b)
            if ok.sum() > 10 * k:
                coef, _ = nnls(a[ok], b[ok])
                present = ~np.isnan(block).any(axis=0)
                if present.all():
                    out[hours] = block @ coef
                    continue
                weights = coef                               # rescaled over the providers that are present
        elif method == "online":
            unit = scale
            while used < len(history):                       # feed every newly published day once
                day_err = history.iloc[used].to_numpy()
                if unit is None and used >= 5:
                    unit = float(np.nanmean(history.iloc[:used].to_numpy()))
                if unit:
                    loss = np.where(np.isnan(day_err), np.nanmean(day_err), day_err) / unit
                    log_w = log_w - eta * np.nan_to_num(loss)
                    w = np.exp(log_w - log_w.max())
                    w = (1 - share) * w / w.sum() + share / k
                    log_w = np.log(w)
                used += 1
            weights = np.exp(log_w - log_w.max())
        out[hours] = _rescale(block, weights)
    return pd.Series(out, index=frame.index, name=method)
