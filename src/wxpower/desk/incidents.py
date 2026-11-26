"""Operational incidents of a forecast feed: detect them before delivery and keep the combined forecast usable.

Checks that only need information available when the forecast arrives:
  missing      no values for part of the day
  stale        the same values as the day before (a feed that was not updated)
  frozen       the same non-zero value over the whole day
  outlier      the day's mean distance to the median of the other providers, relative to its own history
A provider that fails a check is removed from the combination for that day. The drill also measures a second
rule, added after seeing its first results: a feed with missing hours only keeps the hours it did deliver.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

KINDS = ("missing", "stale", "frozen", "scaled")


def inject(day: pd.Series, previous: pd.Series | None, kind: str, rng: np.random.Generator) -> pd.Series:
    """A faulty version of one provider's forecast for one day."""
    out = day.copy()
    if kind == "missing":
        start = int(rng.integers(0, max(1, len(out) - 8)))
        out.iloc[start:start + 8] = np.nan
    elif kind == "stale":
        out[:] = previous.to_numpy()[:len(out)]
    elif kind == "frozen":
        out[:] = float(day.iloc[0])
    elif kind == "scaled":                                   # wrong unit or capacity: 60% or 160% of the value
        out = out * (0.6 if rng.random() < 0.5 else 1.6)
    else:
        raise ValueError(kind)
    return out


def detect(day: pd.DataFrame, previous: pd.DataFrame | None, history_distance: pd.DataFrame,
           outlier_quantile: float = 0.995) -> dict[str, list[str]]:
    """day: one day's forecasts (hours x providers). history_distance: past daily mean absolute distances of every
    provider to the median of the others."""
    flags: dict[str, list[str]] = {p: [] for p in day}
    for p in day:
        x = day[p]
        if x.isna().any():
            flags[p].append("missing")
        values = x.dropna().to_numpy()
        if previous is not None and len(previous) == len(day) and np.allclose(x.to_numpy(), previous[p].to_numpy(),
                                                                             equal_nan=True) and values.any():
            flags[p].append("stale")
        if len(values) > 6 and np.ptp(values) < 1e-9 and values[0] != 0:
            flags[p].append("frozen")
        others = day.drop(columns=p).median(axis=1)
        distance = float((x - others).abs().mean())
        past = history_distance[p].dropna()
        if len(past) >= 30 and distance > past.quantile(outlier_quantile) * 1.2:
            flags[p].append("outlier")
    return flags


def daily_distance(frame: pd.DataFrame) -> pd.DataFrame:
    """Daily mean absolute distance of each provider to the median of the others."""
    cols = {p: (frame[p] - frame.drop(columns=p).median(axis=1)).abs() for p in frame}
    return pd.DataFrame(cols).resample("D").mean()


def drill(frame: pd.DataFrame, actual: pd.Series, provider: str, runs: int = 200, seed: int = 0) -> pd.DataFrame:
    """Inject each kind of fault into one provider on random days; report detection and the error of the equal
    combination with the faulty feed, with detection (provider dropped) and without the fault."""
    rng = np.random.default_rng(seed)
    days = frame.index.floor("D")
    unique = days.unique()
    distance = daily_distance(frame)
    rows = []
    for kind in KINDS:
        found, err_bad, err_checked, err_gaps, err_clean, tried = 0, [], [], [], [], 0
        for i in rng.choice(np.arange(40, len(unique)), size=runs, replace=False):
            today, before = frame[days == unique[i]], frame[days == unique[i - 1]]
            if len(today) != 24 or len(before) != 24:
                continue
            faulty = today.copy()
            faulty[provider] = inject(today[provider], before[provider], kind, rng)
            flags = detect(faulty, before, distance[distance.index < unique[i]])
            tried += 1
            found += bool(flags[provider])
            truth = actual[days == unique[i]]
            kept = [p for p in faulty if not flags[p]] or list(faulty)
            err_bad.append((faulty.mean(axis=1) - truth).abs().mean())
            err_checked.append((faulty[kept].mean(axis=1) - truth).abs().mean())
            kept = [p for p in faulty if not set(flags[p]) - {"missing"}] or list(faulty)
            err_gaps.append((faulty[kept].mean(axis=1) - truth).abs().mean())
            err_clean.append((today.mean(axis=1) - truth).abs().mean())
        rows.append({"fault": kind, "provider": provider, "days": tried, "detected_share": found / tried,
                     "mae_without_fault": float(np.mean(err_clean)), "mae_faulty_feed_used": float(np.mean(err_bad)),
                     "mae_with_checks": float(np.mean(err_checked)),
                     "mae_checks_keeping_partial_days": float(np.mean(err_gaps))})
    return pd.DataFrame(rows)


def false_alarms(frame: pd.DataFrame) -> pd.Series:
    """Share of real days on which each provider is flagged although nothing was injected."""
    days = frame.index.floor("D")
    unique = days.unique()
    distance = daily_distance(frame)
    counts = pd.Series(0.0, index=frame.columns)
    n = 0
    for i in range(40, len(unique)):
        today, before = frame[days == unique[i]], frame[days == unique[i - 1]]
        if len(today) != 24 or len(before) != 24:
            continue
        flags = detect(today, before, distance[distance.index < unique[i]])
        counts += pd.Series({p: float(bool(f)) for p, f in flags.items()})
        n += 1
    return counts / n
