"""Does a renewable forecast carry money? Two tests on German data, with the information known at each moment.

1. A day-ahead position from price-dependent bids. Before the auction the desk knows its own wind and solar
   forecast, the TSO load forecast and yesterday's gas price. A regression learnt on past days gives the price
   these inputs imply. The desk offers to sell above that value plus a threshold and to buy below it minus the
   threshold, and closes the position at the intraday index ID-AEP:

       P&L = side x (day-ahead price - ID-AEP) - cost,    side = +1 sold, -1 bought

2. An information test, not a trade: after the auction, how much of the gap between day-ahead and intraday prices
   is explained by the difference between the own forecast and the TSO forecast published that evening.

ID-AEP is a volume-weighted index, not a price that can be dealt at; a half spread is charged on the closing
trade. Positions are small price-taking volumes. No balancing-group positions against the imbalance price are
taken: those are not allowed.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor


THRESHOLDS = (0.0, 5.0, 10.0, 20.0, 30.0)


def fair_value(inputs: pd.DataFrame, price: pd.Series, test_start: str, seed: int = 0,
               window_days: int = 365) -> pd.Series:
    """Out-of-sample price implied by the pre-auction inputs, refitted monthly on the past window."""
    months = pd.date_range(pd.Timestamp(test_start, tz="UTC"), inputs.index.max(), freq="MS")
    out = []
    for m0 in months:
        train = ((inputs.index < m0 - pd.Timedelta(days=1)) & (inputs.index >= m0 - pd.Timedelta(days=window_days))
                 & price.notna() & inputs.notna().all(axis=1))
        test = (inputs.index >= m0) & (inputs.index < m0 + pd.offsets.MonthBegin(1))
        if train.sum() < 24 * 60 or not test.any():
            continue
        model = HistGradientBoostingRegressor(loss="absolute_error", max_iter=300, learning_rate=0.05,
                                              min_samples_leaf=50, random_state=seed)
        model.fit(inputs[train].to_numpy(), price[train].to_numpy())
        out.append(pd.Series(model.predict(inputs[test].to_numpy()), index=inputs.index[test]))
    return pd.concat(out)


def positions(price: pd.Series, fair: pd.Series, threshold: float) -> pd.Series:
    gap = price.reindex(fair.index) - fair
    return pd.Series(np.where(gap > threshold, 1.0, np.where(gap < -threshold, -1.0, 0.0)), index=fair.index)


def pnl(side: pd.Series, price: pd.Series, idaep: pd.Series, volume_mw: float = 10.0,
        half_spread: float = 1.0) -> pd.Series:
    d = (price - idaep).reindex(side.index)
    return (volume_mw * (side * d - half_spread * side.abs())).where(d.notna(), 0.0)


def statistics(p: pd.Series, side: pd.Series, volume_mw: float = 10.0) -> dict:
    daily = p.resample("D").sum()
    traded = float(side.abs().sum() * volume_mw)
    equity = daily.cumsum()
    return {"pnl_eur": float(p.sum()), "traded_mwh": traded,
            "eur_per_mwh": float(p.sum() / traded) if traded else 0.0,
            "share_of_hours_traded": float(side.abs().mean()),
            "hit_rate": float((p[side != 0] > 0).mean()) if (side != 0).any() else 0.0,
            "daily_sharpe_annualised": float(daily.mean() / daily.std() * np.sqrt(365)) if daily.std() > 0 else 0.0,
            "max_drawdown_eur": float((equity - equity.cummax()).min()),
            "worst_day_eur": float(daily.min()),
            "best_10_days_share": float(daily.sort_values(ascending=False).head(10).sum() / p.sum())
            if p.sum() > 0 else float("nan")}


def placebo(side: pd.Series, price: pd.Series, idaep: pd.Series, volume_mw: float = 10.0,
            half_spread: float = 1.0) -> np.ndarray:
    """P&L of the same positions moved by whole weeks: same trading pattern, no link to the day."""
    weeks = len(side) // 168
    values = side.to_numpy()
    out = []
    for w in range(1, weeks - 1):
        shifted = pd.Series(np.roll(values, w * 168), index=side.index)
        out.append(pnl(shifted, price, idaep, volume_mw, half_spread).sum())
    return np.array(out)


def information(own: pd.Series, tso: pd.Series, price: pd.Series, idaep: pd.Series) -> dict:
    """OLS of (ID-AEP - day-ahead) on (own - TSO) renewable forecast in GW, HAC t statistic from daily means."""
    d = pd.concat({"x": (own - tso) / 1000.0, "y": idaep - price}, axis=1).dropna()
    x, y = d.x - d.x.mean(), d.y - d.y.mean()
    slope = float((x * y).sum() / (x * x).sum())
    score = (x * (y - slope * x)).resample("D").sum().dropna().to_numpy()
    n = len(score)
    lag = int(n ** (1 / 3))
    var = float(np.sum(score ** 2))
    for k in range(1, lag + 1):
        var += 2 * (1 - k / (lag + 1)) * float(np.sum(score[k:] * score[:-k]))
    se = np.sqrt(var) / float((x * x).sum())
    return {"slope_eur_mwh_per_gw": slope, "t_hac": float(slope / se), "correlation": float(d.x.corr(d.y)),
            "hours": int(len(d))}
