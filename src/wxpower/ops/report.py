"""Reports from the store: a Markdown summary and an Excel workbook whose KPIs are formulas."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .contracts import TECHS
from .store import Store


def summary_markdown(store: Store, start: str, end: str) -> str:
    runs = store.query("SELECT status, count(*) AS runs FROM runs WHERE delivery_date BETWEEN ? AND ? "
                       "GROUP BY status ORDER BY status", [start, end])
    kpi = store.query(
        "SELECT tech, count(*) AS hours, avg(abs(error_mw)) AS mae_mw, avg(abs(tso_error_mw)) AS tso_mae_mw, "
        "avg(error_mw) AS bias_mw, 100 * avg(abs(error_mw)) / avg(capacity_mw) AS nmae_pct "
        "FROM forecast_errors WHERE delivery_date BETWEEN ? AND ? GROUP BY tech ORDER BY tech", [start, end])
    failed = store.query(
        "SELECT c.source, c.check_name, c.severity, count(*) AS runs FROM checks c JOIN runs r USING (run_id) "
        "WHERE NOT c.passed AND r.delivery_date BETWEEN ? AND ? GROUP BY ALL ORDER BY runs DESC", [start, end])
    lines = [f"# Forecast report {start} to {end}", "", "## Runs by status", "", runs.to_markdown(index=False), "",
             "## Accuracy (MW), newest run per hour", "", kpi.round(2).to_markdown(index=False), "",
             "## Failed checks", "", failed.to_markdown(index=False) if len(failed) else "None.", ""]
    return "\n".join(lines)


def excel(store: Store, start: str, end: str, path: Path) -> Path:
    """One sheet of hourly data per technology and a KPI sheet that computes errors with Excel formulas."""
    data = store.query(
        "SELECT ts_utc, tech, forecast_mw, tso_mw, actual_mw, capacity_mw, status FROM forecast_errors "
        "WHERE delivery_date BETWEEN ? AND ? ORDER BY tech, ts_utc", [start, end])
    wb = Workbook()
    kpi = wb.active
    kpi.title = "KPI"
    kpi.append(["Technology", "Hours", "MAE forecast (MW)", "MAE TSO (MW)", "Skill against TSO", "Bias (MW)",
                "nMAE forecast"])
    for cell in kpi[1]:
        cell.font = Font(bold=True)
    for tech in TECHS:
        d = data[data["tech"] == tech]
        ws = wb.create_sheet(tech)
        ws.append(["Hour (UTC)", "Forecast (MW)", "TSO forecast (MW)", "Actual (MW)", "Capacity (MW)", "Status",
                   "Abs error (MW)", "Abs TSO error (MW)", "Error (MW)"])
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for i, r in enumerate(d.itertuples(), start=2):
            ts = pd.Timestamp(r.ts_utc).tz_convert("UTC").tz_localize(None).to_pydatetime()
            ws.append([ts, r.forecast_mw, r.tso_mw, r.actual_mw, r.capacity_mw, r.status,
                       f"=ABS(B{i}-D{i})", f"=ABS(C{i}-D{i})", f"=B{i}-D{i}"])
            ws.cell(i, 1).number_format = "yyyy-mm-dd hh:mm"
        ws.freeze_panes = "B2"
        for c in range(1, 10):
            ws.column_dimensions[get_column_letter(c)].width = 18
        n = max(len(d) + 1, 2)
        row = kpi.max_row + 1
        kpi.append([tech, f"=COUNT({tech}!D2:D{n})", f"=AVERAGE({tech}!G2:G{n})", f"=AVERAGE({tech}!H2:H{n})",
                    f"=1-C{row}/D{row}", f"=AVERAGE({tech}!I2:I{n})", f"=C{row}/AVERAGE({tech}!E2:E{n})"])
        for col, fmt in ((3, "0"), (4, "0"), (5, "0.0%"), (6, "0"), (7, "0.00%")):
            kpi.cell(row, col).number_format = fmt
    for c in range(1, 8):
        kpi.column_dimensions[get_column_letter(c)].width = 20
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
