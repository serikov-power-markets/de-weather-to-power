"""Where the daily job gets its inputs: the cached research files (replay) or the public APIs (live)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from .. import capacity, openmeteo, smard
from ..sites import all_sites

LIVE_URL = "https://api.open-meteo.com/v1/forecast"
LIVE_MODELS = {"icon": "icon_seamless", "ecmwf": "ecmwf_ifs025"}
BATCH = 26                  # points per request of the live forecast API


class CachedProvider:
    """Replay from data/raw as filled by scripts/download.py: forecasts issued about a day before each hour."""

    def __init__(self, raw: Path):
        self.raw = Path(raw)
        self.sites = all_sites()
        self._weather: dict[str, dict[str, pd.DataFrame]] = {}
        self._actuals: pd.DataFrame | None = None

    def weather(self, source: str, hours: pd.DatetimeIndex) -> dict[str, pd.DataFrame]:
        """variable -> (hour x point) on SMARD hour labels; hours without data are NaN."""
        if source not in self._weather:
            frames = {}
            for s in self.sites.itertuples():
                path = self.raw / "weather" / source / f"{s.name}.csv"
                if not path.exists():
                    raise FileNotFoundError(f"no cached weather for {source} at {s.name}: run scripts/download.py")
                frames[s.name] = openmeteo.to_interval_means(pd.read_csv(path, index_col=0, parse_dates=True))
            self._weather[source] = {v: pd.DataFrame({n: f[v] for n, f in frames.items()})
                                     for v in openmeteo.VARIABLES}
        return {v: f.reindex(hours) for v, f in self._weather[source].items()}

    def actuals(self) -> pd.DataFrame:
        if self._actuals is None:
            files = {}
            for name, fid in smard.SERIES.items():
                folder = self.raw / "smard" / f"{fid}_{smard.REGION}"
                parts = [smard.parse_chunk(json.loads(p.read_text(encoding="utf-8")))
                         for p in sorted(folder.glob("*.json"))]
                if not parts:
                    raise FileNotFoundError(f"no cached SMARD data in {folder}: run scripts/download.py")
                s = pd.concat(parts).drop_duplicates("ts_utc").set_index("ts_utc")["value"].sort_index()
                files[name] = s
            self._actuals = pd.DataFrame(files)
        return self._actuals

    def capacity(self, hours: pd.DatetimeIndex) -> pd.DataFrame:
        return capacity.hourly(capacity.load_monthly(self.raw / "capacity_energy_charts.json"), hours)


class LiveProvider(CachedProvider):
    """History from the cache; actuals refreshed from SMARD and tomorrow's weather from the forecast API.

    The models are trained on forecasts issued about 24 hours ahead; the latest run used here has a lead time
    of roughly 12 to 36 hours, so live accuracy can differ from the replay.
    """

    def __init__(self, raw: Path, start: str):
        super().__init__(raw)
        self.start = start
        self._live: dict[str, dict[str, pd.DataFrame]] = {}

    def actuals(self) -> pd.DataFrame:
        if self._actuals is None:
            end = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")
            self._actuals = smard.load_all(self.start, end, self.raw / "smard")
        return self._actuals

    def _forecast(self, source: str) -> dict[str, pd.DataFrame]:
        if source not in self._live:
            frames = {}
            for i in range(0, len(self.sites), BATCH):
                part = self.sites.iloc[i:i + BATCH]
                docs = openmeteo._get(LIVE_URL, {
                    "latitude": ",".join(f"{v:.2f}" for v in part["lat"]),
                    "longitude": ",".join(f"{v:.2f}" for v in part["lon"]),
                    "hourly": ",".join(openmeteo.VARIABLES), "timezone": "UTC", "wind_speed_unit": "ms",
                    "models": LIVE_MODELS[source], "past_days": 2, "forecast_days": 3})
                docs = docs if isinstance(docs, list) else [docs]
                for name, doc in zip(part["name"], docs):
                    frames[name] = openmeteo.to_interval_means(openmeteo.parse(doc, ""))
            self._live[source] = {v: pd.DataFrame({n: f[v] for n, f in frames.items()})
                                  for v in openmeteo.VARIABLES}
        return self._live[source]

    def weather(self, source: str, hours: pd.DatetimeIndex) -> dict[str, pd.DataFrame]:
        live = self._forecast(source)
        try:
            history = super().weather(source, hours)
        except FileNotFoundError:
            history = {v: pd.DataFrame(index=hours, columns=live[v].columns, dtype=float) for v in live}
        return {v: history[v].combine_first(live[v].reindex(hours)).reindex(index=hours, columns=live[v].columns)
                for v in live}
