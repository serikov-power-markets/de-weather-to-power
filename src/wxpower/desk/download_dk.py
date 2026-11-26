"""Download the Danish inputs: ENTSO-E generation and forecasts and day-ahead weather at the Danish points.

    python -m wxpower.desk.download_dk
"""
from __future__ import annotations

import time
from pathlib import Path

from .. import openmeteo
from . import denmark

ROOT = Path(__file__).resolve().parents[3]
RAW = ROOT / "data" / "raw"
START, END = "2024-02-20", "2026-09-30"


def main() -> None:
    gen = denmark.generation(RAW, "2024-02-01", "2026-09-01")
    print("entsoe", gen.shape, gen.index.min(), gen.index.max(), gen.isna().sum().to_dict(), flush=True)
    sites = denmark.sites()
    for source in ("icon", "ecmwf"):
        for i, s in enumerate(sites.itertuples(), start=1):
            cached = (RAW / "weather" / source / f"{s.name}.csv").exists()
            w = openmeteo.load_point(source, s.name, s.lat, s.lon, START, END, RAW / "weather")
            print(source, i, len(sites), s.name, w.shape, int(w.isna().sum().sum()), flush=True)
            if not cached:
                time.sleep(8)                               # well inside the free API's per-minute limit


if __name__ == "__main__":
    main()
