"""What do the fallbacks cost? Replay one month three times: healthy inputs, ECMWF missing, all weather missing.

Writes results/tables/fault_drill.md. Uses the models in data/ops/models and a separate store per scenario.
usage: python scripts/fault_drill.py 2026-09-01 2026-09-30
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from wxpower.ops.pipeline import Pipeline
from wxpower.ops.providers import CachedProvider
from wxpower.ops.registry import Registry
from wxpower.ops.store import Store

ROOT = Path(__file__).resolve().parents[1]


class Outage(CachedProvider):
    """The cached inputs with some weather sources delivering nothing."""

    def __init__(self, raw: Path, missing: tuple[str, ...]):
        super().__init__(raw)
        self.missing = missing

    def weather(self, source, hours):
        frames = super().weather(source, hours)
        if source in self.missing and len(hours) <= 25:        # the delivery day fails, the training history is intact
            frames = {v: f * np.nan for v, f in frames.items()}
        return frames


def main(start: str, end: str) -> None:
    days = pd.date_range(start, end).strftime("%Y-%m-%d")
    warmup = pd.date_range(pd.Timestamp(start) - pd.Timedelta(days=45), pd.Timestamp(start) - pd.Timedelta(days=1))
    registry = Registry(ROOT / "data" / "ops" / "models")
    rows = []
    for label, missing in (("healthy", ()), ("ECMWF missing", ("ecmwf",)), ("all weather missing", ("icon", "ecmwf"))):
        path = ROOT / "data" / "ops" / f"drill_{label.replace(' ', '_')}.duckdb"
        path.unlink(missing_ok=True)
        store = Store(path)
        healthy = Pipeline(CachedProvider(ROOT / "data" / "raw"), registry, store, ROOT)
        for day in warmup.strftime("%Y-%m-%d"):           # history for the level correction
            healthy.run(day, note="warm-up")
        pipe = Pipeline(Outage(ROOT / "data" / "raw", missing), registry, store, ROOT)
        status = [pipe.run(day, note=label)["status"] for day in days]
        pipe.score(start, end)
        kpi = store.query("SELECT tech, avg(abs(error_mw)) AS mae, avg(abs(tso_error_mw)) AS tso, count(*) AS n "
                          "FROM forecast_errors WHERE delivery_date BETWEEN ? AND ? GROUP BY tech", [start, end])
        for r in kpi.itertuples():
            rows.append({"scenario": label, "run status": ", ".join(sorted(set(status))), "tech": r.tech,
                         "MAE (MW)": r.mae, "TSO MAE (MW)": r.tso, "hours": int(r.n)})
        store.close()
        path.unlink()
    table = pd.DataFrame(rows).sort_values(["tech", "scenario"])
    text = (f"# Fault drill, {start} to {end}\n\nEvery delivery day of the period is run with the stated weather "
            "sources delivering nothing; the quality checks detect it and the job falls back. The models, the "
            "training data and the level correction history are the same in all scenarios.\n\n"
            + table.round(0).to_markdown(index=False) + "\n")
    (ROOT / "results" / "tables" / "fault_drill.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main(*sys.argv[1:3])
