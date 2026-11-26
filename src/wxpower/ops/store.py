"""DuckDB store: every run, its forecasts, the checks and the actuals, with views for analysts.

Forecast rows are never overwritten: a new run for the same delivery day gets a new run id, and the view
`latest_forecast` picks the newest run per hour and technology.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY, created_at TIMESTAMPTZ, delivery_date DATE, status VARCHAR, model_set VARCHAR,
    model_month VARCHAR, code_version VARCHAR, input_hash VARCHAR, note VARCHAR);
CREATE TABLE IF NOT EXISTS forecasts (
    run_id VARCHAR, ts_utc TIMESTAMPTZ, tech VARCHAR, raw_mw DOUBLE, forecast_mw DOUBLE, capacity_mw DOUBLE,
    PRIMARY KEY (run_id, ts_utc, tech));
CREATE TABLE IF NOT EXISTS checks (
    run_id VARCHAR, check_name VARCHAR, source VARCHAR, severity VARCHAR, value DOUBLE, threshold DOUBLE,
    passed BOOLEAN);
CREATE TABLE IF NOT EXISTS actuals (
    ts_utc TIMESTAMPTZ, tech VARCHAR, actual_mw DOUBLE, tso_mw DOUBLE, PRIMARY KEY (ts_utc, tech));
CREATE OR REPLACE VIEW latest_forecast AS
    SELECT f.ts_utc, f.tech, f.forecast_mw, f.raw_mw, f.capacity_mw, r.run_id, r.delivery_date, r.status,
           r.model_set, r.model_month
    FROM forecasts f JOIN runs r USING (run_id)
    QUALIFY row_number() OVER (PARTITION BY f.ts_utc, f.tech ORDER BY r.created_at DESC, r.run_id DESC) = 1;
CREATE OR REPLACE VIEW forecast_errors AS
    SELECT l.*, a.actual_mw, a.tso_mw, l.forecast_mw - a.actual_mw AS error_mw,
           a.tso_mw - a.actual_mw AS tso_error_mw
    FROM latest_forecast l JOIN actuals a USING (ts_utc, tech)
    WHERE a.actual_mw IS NOT NULL;
CREATE OR REPLACE VIEW daily_kpi AS
    SELECT delivery_date, tech, any_value(status) AS status, count(*) AS hours,
           avg(abs(error_mw)) AS mae_mw, avg(error_mw) AS bias_mw, avg(abs(tso_error_mw)) AS tso_mae_mw,
           100 * avg(abs(error_mw)) / avg(capacity_mw) AS nmae_pct
    FROM forecast_errors GROUP BY delivery_date, tech;
"""


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = duckdb.connect(str(path))
        self.db.execute("SET TimeZone = 'UTC'")
        self.db.execute(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def save_run(self, run: dict, forecast: pd.DataFrame, checks: list[dict]) -> None:
        """forecast: columns ts_utc, tech, raw_mw, forecast_mw, capacity_mw (empty if nothing was published)."""
        self.db.execute("BEGIN")
        try:
            cols = ["run_id", "created_at", "delivery_date", "status", "model_set", "model_month",
                    "code_version", "input_hash", "note"]
            self.db.execute(f"INSERT INTO runs VALUES ({', '.join('?' * len(cols))})", [run.get(c) for c in cols])
            if len(forecast):
                f = forecast.assign(run_id=run["run_id"])[
                    ["run_id", "ts_utc", "tech", "raw_mw", "forecast_mw", "capacity_mw"]]
                self.db.register("f_new", f)
                self.db.execute("INSERT INTO forecasts SELECT * FROM f_new")
                self.db.unregister("f_new")
            for c in checks:
                self.db.execute("INSERT INTO checks VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [run["run_id"], c["check"], c["source"], c["severity"], c["value"], c["threshold"],
                                 c["passed"]])
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def upsert_actuals(self, long: pd.DataFrame) -> int:
        """long: columns ts_utc, tech, actual_mw, tso_mw. Revised values replace earlier ones."""
        if long.empty:
            return 0
        self.db.register("a_new", long[["ts_utc", "tech", "actual_mw", "tso_mw"]])
        self.db.execute("INSERT OR REPLACE INTO actuals SELECT * FROM a_new")
        self.db.unregister("a_new")
        return len(long)

    def query(self, sql: str, params: list | None = None) -> pd.DataFrame:
        return self.db.execute(sql, params or []).df()

    def history(self, tech: str, before: pd.Timestamp, days: int) -> pd.DataFrame:
        """Raw forecasts and actuals of the last `days` before `before`, indexed by UTC hour."""
        df = self.query(
            "SELECT l.ts_utc, l.raw_mw, a.actual_mw, a.tso_mw FROM latest_forecast l "
            "JOIN actuals a USING (ts_utc, tech) WHERE l.tech = ? AND l.ts_utc >= ? AND l.ts_utc < ? "
            "ORDER BY l.ts_utc", [tech, before - pd.Timedelta(days=days), before])
        df["ts_utc"] = pd.to_datetime(df["ts_utc"], utc=True)
        return df.set_index("ts_utc")

    def export_parquet(self, folder: Path) -> list[Path]:
        folder.mkdir(parents=True, exist_ok=True)
        out = []
        for name in ("runs", "latest_forecast", "daily_kpi", "checks"):
            path = folder / f"{name}.parquet"
            self.db.execute(f"COPY (SELECT * FROM {name}) TO '{path.as_posix()}' (FORMAT PARQUET)")
            out.append(path)
        return out

    def manifest(self) -> str:
        counts = {t: int(self.query(f"SELECT count(*) AS n FROM {t}")["n"][0])
                  for t in ("runs", "forecasts", "checks", "actuals")}
        return json.dumps(counts)
