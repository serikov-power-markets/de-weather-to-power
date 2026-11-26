"""Does the daily job reproduce the research code? Compare a replayed period in the store with
data/forecasts.parquet (python -m wxpower.run) on the same hours and write results/tables/operations.md.

usage: python scripts/parity.py 2026-07-01 2026-09-30
"""
import json
import sys
from pathlib import Path

import pandas as pd

from wxpower.ops.contracts import TECHS
from wxpower.ops.store import Store

ROOT = Path(__file__).resolve().parents[1]


def main(start: str, end: str) -> None:
    store = Store(ROOT / "data" / "ops" / "forecasts.duckdb")
    ops = store.query("SELECT ts_utc, tech, forecast_mw, raw_mw, actual_mw, tso_mw, capacity_mw FROM forecast_errors "
                      "WHERE delivery_date BETWEEN ? AND ?", [start, end])
    ops["ts_utc"] = pd.to_datetime(ops["ts_utc"], utc=True)
    research = pd.read_parquet(ROOT / "data" / "forecasts.parquet")
    rows = []
    for month_from, label in ((start, f"{start} to {end}"), ("2026-08-01", f"2026-08-01 to {end}")):
        for tech in TECHS:
            o = ops[(ops["tech"] == tech) & (ops["ts_utc"] >= pd.Timestamp(month_from, tz="UTC"))].set_index("ts_utc")
            idx = o.index.intersection(research.index)
            o = o.loc[idx]
            r = research.loc[idx, (tech, "nwp2_ensemble")]
            r_raw = research.loc[idx, (tech, "nwp2_ensemble_raw")]
            rows.append({"period": label, "tech": tech, "hours": len(idx),
                         "daily job MAE": (o["forecast_mw"] - o["actual_mw"]).abs().mean(),
                         "research MAE": (r - o["actual_mw"]).abs().mean(),
                         "TSO MAE": (o["tso_mw"] - o["actual_mw"]).abs().mean(),
                         "daily job without correction": (o["raw_mw"] - o["actual_mw"]).abs().mean(),
                         "research without correction": (r_raw - o["actual_mw"]).abs().mean(),
                         "mean abs difference job-research": (o["forecast_mw"] - r).abs().mean(),
                         "correlation job-research": o["forecast_mw"].corr(r)})
    table = pd.DataFrame(rows)
    status = store.query("SELECT status, count(*) AS runs FROM runs WHERE delivery_date BETWEEN ? AND ? GROUP BY 1",
                         [start, end])
    text = ("# Replay of the daily job against the research code\n\n"
            f"Runs: {json.dumps(dict(zip(status['status'], status['runs'].astype(int).tolist())))}. "
            "Errors in MW. The job trains each month on data up to the day before the month starts minus the "
            "publication lag and corrects the level from its own stored forecasts, so the first half of July runs "
            "without correction; the research code corrects from its first month on.\n\n"
            + table.round(3).to_markdown(index=False) + "\n")
    (ROOT / "results" / "tables" / "operations.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main(*sys.argv[1:3])
