"""Paper trading in the German day-ahead market: a decision journal with a risk limit. Simulation only: no orders are
sent anywhere and no money is involved.

    python -m wxpower.paper decide  [--date YYYY-MM-DD]   before 12:00 Europe/Berlin on the day before delivery
    python -m wxpower.paper settle                        fills open decisions once prices are published
    python -m wxpower.paper review                        journal/README.md: record, drawdown, forecast errors

The rule. Before the auction a price model (gradient boosting quantiles on the trailing year) gives for every
4-hour block a median and a 10-90% band from the load forecast, the wind and solar forecast (own, from
`wxpower daily --live`), yesterday's gas price and earlier day-ahead prices. A sell limit is set above the median
and a buy limit below it, each half way to the edge of the band. A block is "executed" if the auction clears beyond
a limit, and closed at the intraday index ID-AEP with a half spread. ID-AEP is a volume-weighted index, not a price
that can be dealt at.

Risk. The volume per block is chosen so that being wrong in every block on a bad day (95th percentile of the summed
absolute spreads of the last year) loses at most the daily limit. After a cumulative drawdown above the stop level
no further orders are placed until the journal has been reviewed.

A decision is written once, with a hash of its content; settlement is added next to it and never changes it. A
decision made after the auction deadline is kept but marked late and left out of the record.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from . import netztransparenz, smard

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
STORE = ROOT / "data" / "ops" / "forecasts.duckdb"
JOURNAL = ROOT / "journal"
TZ = "Europe/Berlin"
BLOCKS = ((0, 4), (4, 8), (8, 12), (12, 16), (16, 20), (20, 24))
DAILY_LIMIT_EUR = 5000.0
STOP_DRAWDOWN_EUR = 15000.0
MAX_MW = 10.0
HALF_SPREAD = 1.0
DEADLINE_HOUR = 12
FEATURES = ["residual_gw", "wind_solar_gw", "load_gw", "gas", "price_lag24", "price_lag168", "hour", "weekday"]


def gas_daily() -> pd.Series:
    """TTF front month, refreshed once per calendar day."""
    import requests

    path = RAW / "paper" / f"ttf_{pd.Timestamp.now():%Y-%m-%d}.json"
    if not path.exists():
        content = None
        for attempt in range(4):
            host = "query1" if attempt % 2 == 0 else "query2"
            url = f"https://{host}.finance.yahoo.com/v8/finance/chart/TTF=F?range=2y&interval=1d"
            agent = "de-weather-to-power (research)"
            try:
                r = requests.get(url, headers={"User-Agent": agent}, timeout=30)
                r.raise_for_status()
                content = r.content
                break
            except requests.RequestException:                 # the same request through curl, which has been
                done = subprocess.run(["curl", "-sf", "--max-time", "60", "-A", agent, url],   # more reliable
                                      capture_output=True)
                if done.returncode == 0:
                    content = done.stdout
                    break
                time.sleep(5 * (attempt + 1))
        if content is None:
            raise RuntimeError("the gas price could not be downloaded")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    res = json.loads(path.read_text())["chart"]["result"][0]
    s = pd.Series(res["indicators"]["quote"][0]["close"], dtype=float,
                  index=pd.to_datetime(res["timestamp"], unit="s").normalize())
    return s[~s.index.duplicated(keep="last")].dropna()


def local_hours(day: str) -> pd.DatetimeIndex:
    start = pd.Timestamp(day, tz=TZ)
    return pd.date_range(start, start + pd.DateOffset(days=1), freq="h", inclusive="left").tz_convert("UTC")


def market_history(first: str, last: str) -> pd.DataFrame:
    """Hourly price, TSO wind and solar forecasts and TSO load forecast from SMARD."""
    smard.SERIES.setdefault("load_tso", 411)
    cols = {n: smard.load_series(n, first, last, RAW / "smard")
            for n in ("price", "onshore_tso", "offshore_tso", "solar_tso", "load_tso")}
    d = pd.DataFrame(cols)
    d["wind_solar"] = d[["onshore_tso", "offshore_tso", "solar_tso"]].sum(axis=1, min_count=3)
    return d


def own_forecast(day: str) -> tuple[pd.Series, str]:
    """Wind plus solar of the newest operational run for the delivery day."""
    from .ops.store import Store

    store = Store(STORE)
    try:
        rows = store.query(
            "WITH latest AS (SELECT run_id FROM runs WHERE delivery_date = ? AND status <> 'rejected' "
            "ORDER BY created_at DESC LIMIT 1) "
            "SELECT f.ts_utc, sum(f.forecast_mw) AS mw, any_value(f.run_id) AS run_id FROM forecasts f "
            "JOIN latest USING (run_id) GROUP BY f.ts_utc ORDER BY f.ts_utc", [day])
    finally:
        store.close()
    if rows.empty:
        raise RuntimeError(f"no operational forecast for {day}: run `wxpower daily --live --date {day}` first")
    index = pd.to_datetime(rows["ts_utc"], utc=True)
    return pd.Series(rows["mw"].to_numpy(), index=index), str(rows["run_id"].iloc[0])


def design(d: pd.DataFrame, gas: pd.Series) -> pd.DataFrame:
    local = d.index.tz_convert(TZ)
    known = gas.reindex(pd.date_range(gas.index[0], local.max().tz_localize(None).normalize(), freq="D")).ffill().shift(1)
    return pd.DataFrame({
        "residual_gw": (d["load_tso"] - d["wind_solar"]) / 1000, "wind_solar_gw": d["wind_solar"] / 1000,
        "load_gw": d["load_tso"] / 1000, "gas": known.reindex(local.normalize().tz_localize(None)).to_numpy(),
        "price_lag24": d["price"].shift(24), "price_lag168": d["price"].shift(168),
        "hour": local.hour, "weekday": local.dayofweek}, index=d.index)


def fit_quantiles(x: pd.DataFrame, y: pd.Series, new: pd.DataFrame, seed: int = 0) -> pd.DataFrame:
    ok = y.notna() & x.notna().all(axis=1)
    out = {}
    for q in (0.1, 0.5, 0.9):
        model = HistGradientBoostingRegressor(loss="quantile", quantile=q, max_iter=250, learning_rate=0.05,
                                              min_samples_leaf=40, random_state=seed)
        model.fit(x[ok].to_numpy(), y[ok].to_numpy())
        out[f"q{int(q * 100)}"] = model.predict(new.to_numpy())
    res = pd.DataFrame(out, index=new.index)
    return pd.DataFrame(np.sort(res.to_numpy(), axis=1), index=res.index, columns=res.columns)  # quantiles must not cross


def fill_price_lags(new: pd.DataFrame, price: pd.Series) -> tuple[pd.DataFrame, list[str]]:
    """The source can lack a whole day of prices (SMARD has none for 21 November 2026). The same hour further back
    stands in for a missing price input, and the decision says so."""
    new, notes = new.copy(), []
    for column, lag, back in (("price_lag24", 24, 168), ("price_lag168", 168, 336)):
        missing = new.index[new[column].isna()]
        if len(missing):
            new.loc[missing, column] = price.shift(back).reindex(missing)
            notes.append(f"no price {lag} hours earlier for {len(missing)} hours: price {back} hours earlier used")
    return new, notes


def block_means(frame: pd.DataFrame) -> pd.DataFrame:
    hour = frame.index.tz_convert(TZ).hour
    return pd.DataFrame([frame[(hour >= a) & (hour < b)].mean() for a, b in BLOCKS],
                        index=[f"{a:02d}-{b:02d}" for a, b in BLOCKS])


def volume(spread: pd.Series, limit: float = DAILY_LIMIT_EUR) -> tuple[float, float]:
    """spread: hourly day-ahead minus ID-AEP of the past year. Returns (MW per block, 95% daily loss per MW)."""
    hour = spread.index.tz_convert(TZ)
    blocks = spread.groupby([hour.normalize(), hour.hour // 4]).sum()
    per_day = blocks.abs().groupby(level=0).sum() + 24 * HALF_SPREAD
    loss = float(per_day.quantile(0.95))
    return float(min(MAX_MW, np.floor(10 * limit / loss) / 10)), loss


def orders(quantiles: pd.DataFrame, mw: float) -> list[dict]:
    out = []
    for name, r in quantiles.iterrows():
        out.append({"block": name, "q10": round(float(r.q10), 1), "q50": round(float(r.q50), 1),
                    "q90": round(float(r.q90), 1),
                    "sell_if_at_least": round(float(r.q50 + 0.5 * (r.q90 - r.q50)), 1),
                    "buy_if_at_most": round(float(r.q50 - 0.5 * (r.q50 - r.q10)), 1), "mw": mw})
    return out


def digest(decision: dict) -> str:
    return hashlib.sha256(json.dumps(decision, sort_keys=True).encode()).hexdigest()


def drawdown(entries: list[dict]) -> float:
    total, peak, worst = 0.0, 0.0, 0.0
    for e in entries:
        if e.get("settlement") and not e["decision"]["late"]:
            total += e["settlement"]["pnl_eur"]
            peak = max(peak, total)
            worst = peak - total
    return worst                                              # current distance below the highest total


def entries(folder: Path = JOURNAL) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("20*.json"))]


def rationale(history: pd.DataFrame, new: pd.DataFrame, day: pd.Timestamp) -> list[str]:
    local = history.index.tz_convert(TZ)
    same = [history[local.normalize() == day - pd.Timedelta(weeks=k)] for k in range(1, 5)]
    base = pd.concat(same)
    residual_before = float(((base.load_tso - base.wind_solar) / 1000).mean())
    residual = float(new.residual_gw.mean())
    yesterday = history[local.normalize() == day - pd.Timedelta(days=1)]
    return [f"Residual load forecast {residual:.1f} GW against {residual_before:.1f} GW on the same weekday of the "
            f"last four weeks ({residual - residual_before:+.1f} GW).",
            f"Wind and solar {new.wind_solar_gw.mean():.1f} GW against "
            f"{yesterday.wind_solar.mean() / 1000:.1f} GW forecast for the day before delivery.",
            f"Day-ahead base price of the day before delivery {yesterday.price.mean():.1f} EUR/MWh; gas "
            f"{new.gas.mean():.1f} EUR/MWh."]


def decide(day: str | None = None, folder: Path = JOURNAL) -> dict:
    now = pd.Timestamp.now(tz=TZ)
    day = day or f"{now + pd.Timedelta(days=1):%Y-%m-%d}"
    path = folder / f"{day}.json"
    if path.exists():
        raise RuntimeError(f"a decision for {day} exists already and is not overwritten")
    delivery = pd.Timestamp(day, tz=TZ)
    first = f"{delivery - pd.Timedelta(days=400):%Y-%m-%d}"
    history = market_history(first, day)
    hours = local_hours(day)
    history = history.reindex(history.index.union(hours))
    notes = []
    if history.loc[hours, "load_tso"].isna().any():
        history.loc[hours, "load_tso"] = history["load_tso"].shift(168).loc[hours]
        notes.append("load forecast for the delivery day not yet published: last week's forecast used")
    own, run_id = own_forecast(day)
    history.loc[hours, "wind_solar"] = own.reindex(hours)
    history.loc[hours, "price"] = np.nan                      # never use the price that is being decided on
    gas = gas_daily()
    x = design(history, gas)
    train = (x.index < hours[0]) & (x.index >= hours[0] - pd.Timedelta(days=365))
    new, lag_notes = fill_price_lags(x.loc[hours], history["price"])
    notes += lag_notes
    if new.isna().any().any():
        raise RuntimeError(f"missing inputs for {day}: {new.columns[new.isna().any()].tolist()}")
    quantiles = fit_quantiles(x[train], history["price"][train], new)
    # evidence on the model: the 60 days before delivery, fitted on the year before them
    test = (x.index < hours[0]) & (x.index >= hours[0] - pd.Timedelta(days=60))
    before = (x.index < hours[0] - pd.Timedelta(days=60)) & (x.index >= hours[0] - pd.Timedelta(days=400))
    check = fit_quantiles(x[before], history["price"][before], x[test].dropna())
    actual = history["price"].reindex(check.index)
    prices = netztransparenz.hourly(f"{delivery - pd.Timedelta(days=365):%Y-%m-%d}", f"{now:%Y-%m-%d}",
                                    RAW / "netztransparenz")
    spread = (history["price"] - prices["idaep"]).dropna()
    spread = spread[(spread.index < hours[0]) & (spread.index >= hours[0] - pd.Timedelta(days=365))]
    mw, loss = volume(spread)
    current = drawdown(entries(folder))
    if current > STOP_DRAWDOWN_EUR:
        mw = 0.0
        notes.append(f"stop: drawdown {current:.0f} EUR above {STOP_DRAWDOWN_EUR:.0f}; review before trading again")
    deadline = delivery - pd.Timedelta(days=1) + pd.Timedelta(hours=DEADLINE_HOUR)
    decision = {
        "delivery_date": day, "created_at": now.isoformat(timespec="seconds"), "late": bool(now >= deadline),
        "forecast_run": run_id, "orders": orders(block_means(quantiles), mw),
        "risk": {"daily_limit_eur": DAILY_LIMIT_EUR, "loss95_per_mw_eur": round(loss), "mw_per_block": mw,
                 "drawdown_eur": round(current)},
        "model_check_60_days": {"mae_median": round(float((check.q50 - actual).abs().mean()), 2),
                                "coverage_10_90": round(float(((actual >= check.q10) & (actual <= check.q90)).mean()), 3),
                                "mae_same_hour_yesterday": round(float((history["price"].shift(24).reindex(check.index)
                                                                        - actual).abs().mean()), 2)},
        "rationale": rationale(history[history.index < hours[0]], new, delivery), "notes": notes,
    }
    folder.mkdir(parents=True, exist_ok=True)
    entry = {"decision": decision, "sha256": digest(decision)}
    path.write_text(json.dumps(entry, indent=2), encoding="utf-8")
    return entry


def fill(decision: dict, day_ahead: pd.Series, idaep: pd.Series) -> dict:
    """day_ahead, idaep: block means in the order of the orders."""
    rows, total = [], 0.0
    for order, da, intraday in zip(decision["orders"], day_ahead, idaep):
        side = 1 if da >= order["sell_if_at_least"] else -1 if da <= order["buy_if_at_most"] else 0
        energy = order["mw"] * 4
        pnl = side * (da - intraday) * energy - HALF_SPREAD * energy * abs(side)
        total += pnl
        rows.append({"block": order["block"], "day_ahead": round(float(da), 2), "idaep": round(float(intraday), 2),
                     "side": side, "pnl_eur": round(float(pnl), 2),
                     "inside_band": bool(order["q10"] <= da <= order["q90"])})
    errors = np.array([r["day_ahead"] - o["q50"] for r, o in zip(rows, decision["orders"])])
    return {"blocks": rows, "pnl_eur": round(float(total), 2), "mae_median_blocks": round(float(np.abs(errors).mean()), 2),
            "blocks_traded": traded_blocks(rows, decision["orders"])}


def traded_blocks(rows: list[dict], orders_: list[dict]) -> int:
    """Blocks with a direction and a volume; with 0 MW (stop rule) nothing is traded."""
    return int(sum(1 for r, o in zip(rows, orders_) if r["side"] and o["mw"] > 0))


def settle(folder: Path = JOURNAL) -> list[str]:
    done = []
    for path in sorted(folder.glob("20*.json")):
        entry = json.loads(path.read_text(encoding="utf-8"))
        if entry.get("settlement"):
            continue
        assert digest(entry["decision"]) == entry["sha256"], f"{path.name}: the decision was changed"
        day = entry["decision"]["delivery_date"]
        hours = local_hours(day)
        if hours[-1] + pd.Timedelta(hours=2) > pd.Timestamp.now(tz="UTC"):
            continue
        smard.SERIES.setdefault("load_actual", 410)
        series = {n: smard.load_series(n, f"{hours[0]:%Y-%m-%d}", f"{hours[-1]:%Y-%m-%d}", RAW / "smard").reindex(hours)
                  for n in ("price", "onshore", "offshore", "solar")}
        # the running month is not cached: asking again gives the values published since
        # first and last hour in UTC: on the 1st of a month the delivery day begins in the previous month's file
        px = netztransparenz.hourly(f"{hours[0]:%Y-%m-%d}", f"{hours[-1]:%Y-%m-%d}",
                                    RAW / "netztransparenz")["idaep"].reindex(hours)
        if series["price"].isna().any() or px.isna().any():
            continue
        blocks = block_means(pd.DataFrame({"da": series["price"], "id": px}))
        result = fill(entry["decision"], blocks["da"], blocks["id"])
        actual = series["onshore"] + series["offshore"] + series["solar"]
        if actual.notna().all():
            try:
                own, _ = own_forecast(day)
            except RuntimeError:        # a store without this day (for example a new runner) must not stop the journal
                pass
            else:
                result["wind_solar_error_gw"] = round(float((own.reindex(hours) - actual).mean() / 1000), 2)
        entry["settlement"] = result
        path.write_text(json.dumps(entry, indent=2), encoding="utf-8")
        done.append(day)
    return done


def review(folder: Path = JOURNAL) -> str:
    all_ = entries(folder)
    lines = ["# Paper trading journal, German day-ahead auction", "",
             "Simulation only: no orders are sent and no money is involved. Rule, risk limit and limits of the "
             "simulation are described in `src/wxpower/paper.py`.", "",
             "| Delivery | Decided | MW | Blocks traded | P&L (EUR) | Cumulative | Price error (blocks) | Wind and solar "
             "error (GW) |", "|---|---|---|---|---|---|---|---|"]
    total = 0.0
    for e in all_:
        d, s = e["decision"], e.get("settlement")
        late = " (late, not counted)" if d["late"] else ""
        if s:
            total += 0.0 if d["late"] else s["pnl_eur"]
            lines.append(f"| {d['delivery_date']} | {d['created_at'][:16]}{late} | {d['risk']['mw_per_block']} | "
                         f"{traded_blocks(s['blocks'], d['orders'])} | {s['pnl_eur']:.0f} | {total:.0f} | {s['mae_median_blocks']:.1f} | "
                         f"{s.get('wind_solar_error_gw', '')} |")
        else:
            lines.append(f"| {d['delivery_date']} | {d['created_at'][:16]}{late} | {d['risk']['mw_per_block']} | open |"
                         " | | | |")
    settled = [e for e in all_ if e.get("settlement") and not e["decision"]["late"]]
    counted = [e["settlement"] for e in settled]
    if counted:
        traded = [b for e in settled for b, o in zip(e["settlement"]["blocks"], e["decision"]["orders"])
                  if b["side"] and o["mw"] > 0]
        wins = sum(b["pnl_eur"] > 0 for b in traded)
        inside = np.mean([b["inside_band"] for s in counted for b in s["blocks"]])
        lines += ["", f"Settled days: {len(counted)}. Blocks traded: {len(traded)}, of which profitable: {wins}. "
                  f"Share of block prices inside the 10-90% band: {inside:.0%}. Distance below the highest total: "
                  f"{drawdown(all_):.0f} EUR."]
    text = "\n".join(lines) + "\n"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "README.md").write_text(text, encoding="utf-8")
    return text


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="wxpower.paper", description=__doc__.splitlines()[0])
    p.add_argument("command", choices=["decide", "settle", "review"])
    p.add_argument("--date")
    p.add_argument("--folder", type=Path, default=JOURNAL, help="journal directory (default: journal/)")
    args = p.parse_args(argv)
    if args.command == "decide":
        print(json.dumps(decide(args.date, args.folder), indent=2))
    elif args.command == "settle":
        print("settled:", settle(args.folder))
    text = review(args.folder)
    if args.command != "decide":
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
