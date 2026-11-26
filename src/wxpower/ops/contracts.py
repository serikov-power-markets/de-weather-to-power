"""Data contracts: the shape every input must have before it reaches a model.

A contract states the columns, the index, the unit and the physical range of a data flow. Violations of the
shape raise; values outside the ranges are reported by the quality checks (ops.quality).
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..openmeteo import VARIABLES


@dataclass(frozen=True)
class Variable:
    name: str
    unit: str
    low: float
    high: float


WEATHER = {
    v.name: v for v in (
        Variable("wind_speed_100m", "m/s", 0.0, 75.0),
        Variable("wind_speed_10m", "m/s", 0.0, 60.0),
        Variable("shortwave_radiation", "W/m2", 0.0, 1300.0),
        Variable("direct_radiation", "W/m2", 0.0, 1200.0),
        Variable("temperature_2m", "degC", -40.0, 48.0),
    )
}
TECHS = ("onshore", "offshore", "solar")
ACTUAL_COLUMNS = [c for t in TECHS for c in (t, f"{t}_tso")]
assert list(WEATHER) == VARIABLES


class ContractError(ValueError):
    """An input does not have the agreed shape."""


def check_index(index: pd.Index, name: str) -> None:
    if not isinstance(index, pd.DatetimeIndex) or str(index.tz) != "UTC":
        raise ContractError(f"{name}: index must be a UTC DatetimeIndex")
    if index.has_duplicates:
        raise ContractError(f"{name}: duplicate timestamps")
    if not index.is_monotonic_increasing:
        raise ContractError(f"{name}: timestamps not sorted")
    if len(index) and ((index.minute != 0) | (index.second != 0)).any():
        raise ContractError(f"{name}: timestamps must be full hours")


def check_weather(weather: dict[str, pd.DataFrame], points: list[str], name: str = "weather") -> None:
    """weather: variable -> wide frame (hour x point)."""
    missing = [v for v in WEATHER if v not in weather]
    if missing:
        raise ContractError(f"{name}: missing variables {missing}")
    for v in WEATHER:
        frame = weather[v]
        check_index(frame.index, f"{name}.{v}")
        lacking = [p for p in points if p not in frame.columns]
        if lacking:
            raise ContractError(f"{name}.{v}: missing points {lacking[:3]} ({len(lacking)} in total)")


def check_actuals(frame: pd.DataFrame, name: str = "actuals") -> None:
    check_index(frame.index, name)
    lacking = [c for c in ACTUAL_COLUMNS if c not in frame.columns]
    if lacking:
        raise ContractError(f"{name}: missing columns {lacking}")


def delivery_hours(day: str) -> pd.DatetimeIndex:
    """UTC hours of one German delivery day (23, 24 or 25 hours around the daylight saving changes)."""
    start = pd.Timestamp(day, tz="Europe/Berlin")
    end = (pd.Timestamp(day) + pd.Timedelta(days=1)).tz_localize("Europe/Berlin")
    return pd.date_range(start.tz_convert("UTC"), end.tz_convert("UTC"), freq="h", inclusive="left")
