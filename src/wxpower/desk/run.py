"""Version 0.5 experiments: provider benchmark, combinations, post-processing, incidents, trading test and the
Danish portfolio. Needs data/forecasts.parquet (python -m wxpower.run) and the Danish files
(python -m wxpower.desk.download_dk).

    python -m wxpower.desk.run [part ...]     parts: benchmark incidents trading denmark weekly
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd

from .. import capacity, features, metrics, models, netztransparenz, openmeteo, smard
from . import combine, denmark, improve, incidents, trading, vendors

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "results" / "desk"
FIG = ROOT / "results" / "figures"
TECHS = ("onshore", "offshore", "solar")
# providers: the TSO forecast and models of this repository standing in for external vendors
PROVIDERS = {"tso": "TSO", "nwp2_linear": "linear (ICON+ECMWF)", "nwp2_gbm": "boosting (ICON+ECMWF)",
             "nwp2_mlp": "neural net (ICON+ECMWF)", "icon_ensemble": "ICON only"}
EVAL_START = "2025-03-01"            # three months of out-of-sample history before the combinations are scored
SELECT_END = "2026-01-01"            # trading threshold chosen before, tested after


def save(name: str, df: pd.DataFrame, index: bool = False) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT / f"{name}.csv", index=index, float_format="%.5g")
    print(f"== {name}\n{df.to_string(index=index)}\n", flush=True)


def providers() -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame]:
    """Per technology: provider frame; the actuals; installed capacity."""
    f = pd.read_parquet(ROOT / "data" / "forecasts.parquet")
    frames = {t: pd.DataFrame({label: f[(t, key)] for key, label in PROVIDERS.items()}) for t in TECHS}
    actual = pd.DataFrame({t: f[(t, "actual")] for t in TECHS})
    cap = capacity.hourly(capacity.load_monthly(RAW / "capacity_energy_charts.json"), f.index)
    return frames, actual, cap


def benchmark() -> None:
    frames, actual, cap = providers()
    price = smard.load_series("price", "2024-12-01", "2026-09-30", RAW / "smard")
    summaries, regime_rows, combos, post, leaders = [], [], [], [], []
    series = {}
    for tech in TECHS:
        frame, y = frames[tech], actual[tech]
        mask = frame.index >= pd.Timestamp(EVAL_START, tz="UTC")
        s = vendors.summary(frame[mask], y[mask], cap[tech][mask], "TSO")
        summaries.append(s.assign(tech=tech))
        regime_rows.append(vendors.by_regime(frame[mask], y[mask], price).assign(tech=tech))
        lead = vendors.leaderboard(frame, y)
        leaders.append(lead[lead.index >= EVAL_START]["leader"].value_counts(normalize=True)
                       .rename("share_of_days").reset_index().assign(tech=tech))
        meta = {m: combine.combine(frame, y, m) for m in combine.METHODS}
        best_single = (frame[mask].sub(y[mask], axis=0).abs().mean()).min()
        for name, value in meta.items():
            err = (value - y)[mask]
            stat, p = metrics.diebold_mariano(y[mask], value[mask], frame["TSO"][mask])
            combos.append({"tech": tech, "method": name, "mae": err.abs().mean(), "bias": err.mean(),
                           "against_best_provider_pct": 100 * (1 - err.abs().mean() / best_single),
                           "against_tso_pct": 100 * (1 - err.abs().mean() / (frame["TSO"] - y)[mask].abs().mean()),
                           "dm_p_against_tso": p})
        # post-processing of the online combination
        base = meta["online"]
        q = improve.rolling(frame, base, y, EVAL_START)
        idx = q.index
        c = improve.calibrate(q, y)
        post.append({"tech": tech, "hours": len(idx), "mae_online": (base[idx] - y[idx]).abs().mean(),
                     "mae_post_processed": (q["q50"] - y[idx]).abs().mean(),
                     "pinball_10": improve.pinball(y[idx], q["q10"], 0.1),
                     "pinball_90": improve.pinball(y[idx], q["q90"], 0.9),
                     "coverage_10_90": ((y[idx] >= q["q10"]) & (y[idx] <= q["q90"])).mean(),
                     "coverage_conformal": ((y[idx] >= c["q10"]) & (y[idx] <= c["q90"])).mean(),
                     "pinball_10_conformal": improve.pinball(y[idx], c["q10"], 0.1),
                     "pinball_90_conformal": improve.pinball(y[idx], c["q90"], 0.9),
                     "dm_p_post_against_online": metrics.diebold_mariano(y[idx], q["q50"], base[idx])[1]})
        series[tech] = (frame, y, meta)
    save("providers", pd.concat(summaries))
    save("providers_by_regime", pd.concat(regime_rows))
    save("leaders", pd.concat(leaders))
    save("combinations", pd.DataFrame(combos))
    save("post_processing", pd.DataFrame(post))
    fig, ax = plt.subplots(1, 3, figsize=(13, 3.6))
    for a, tech in zip(ax, TECHS):
        frame, y, meta = series[tech]
        m = vendors.monthly(frame.assign(**{"online combination": meta["online"]}), y, cap[tech])
        m = m[m.index >= EVAL_START[:7]]
        for col in m:
            a.plot(pd.to_datetime(m.index), m[col], label=col, lw=2 if col == "online combination" else 1)
        a.set(title=tech, ylabel="nMAE (% of capacity)")
        a.tick_params(axis="x", rotation=45)
    ax[0].legend(frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(FIG / "fig8_providers_monthly.png", dpi=140)


def incident_drill() -> None:
    frames, actual, _ = providers()
    rows, alarms = [], []
    for tech in TECHS:
        frame, y = frames[tech], actual[tech]
        for provider in ("boosting (ICON+ECMWF)", "TSO"):
            rows.append(incidents.drill(frame, y, provider).assign(tech=tech))
        alarms.append(incidents.false_alarms(frame).rename("share_of_real_days_flagged").reset_index()
                      .assign(tech=tech))
    save("incident_drill", pd.concat(rows))
    save("incident_false_alarms", pd.concat(alarms))


def ttf_daily() -> pd.Series:
    import requests

    path = RAW / "ttf_front_month.json"
    if not path.exists():
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/TTF=F?period1=1704067200&period2="
                         "1791000000&interval=1d", headers={"User-Agent": "de-weather-to-power (research)"}, timeout=60)
        r.raise_for_status()
        path.write_bytes(r.content)
    res = json.loads(path.read_text())["chart"]["result"][0]
    s = pd.Series(res["indicators"]["quote"][0]["close"], dtype=float,
                  index=pd.to_datetime(res["timestamp"], unit="s").normalize())
    return s[~s.index.duplicated(keep="last")].dropna()


def trading_study() -> None:
    f = pd.read_parquet(ROOT / "data" / "forecasts.parquet")
    own = sum(f[(t, "nwp2_ensemble")] for t in TECHS)
    tso = sum(f[(t, "tso")] for t in TECHS)
    smard.SERIES.setdefault("load_tso", 411)
    load = smard.load_series("load_tso", "2024-12-01", "2026-09-30", RAW / "smard").reindex(f.index)
    price = smard.load_series("price", "2024-12-01", "2026-09-30", RAW / "smard").reindex(f.index)
    px = netztransparenz.hourly("2024-12-01", "2026-09-30", RAW / "netztransparenz")
    idaep = px["idaep"].reindex(f.index)
    local = f.index.tz_convert("Europe/Berlin")
    gas = ttf_daily().reindex(pd.date_range("2024-11-01", "2026-10-01")).ffill().shift(1)
    inputs = pd.DataFrame({"residual_gw": (load - own) / 1000, "own_wind_solar_gw": own / 1000,
                           "load_gw": load / 1000, "gas": gas.reindex(local.normalize().tz_localize(None)).to_numpy(),
                           "hour": local.hour, "weekday": local.dayofweek}, index=f.index)
    fair = trading.fair_value(inputs, price, EVAL_START)
    results, curves = [], {}
    selection = fair.index < SELECT_END
    scores = {}
    for th in trading.THRESHOLDS:
        side = trading.positions(price, fair, th)
        for period, mask in (("selection", selection), ("test", ~selection)):
            p = trading.pnl(side[mask], price, idaep)
            st = trading.statistics(p, side[mask])
            results.append({"threshold_eur": th, "period": period, **st})
            if period == "selection":
                scores[th] = st["daily_sharpe_annualised"]
    chosen = max(scores, key=scores.get)
    save("trading_thresholds", pd.DataFrame(results))
    test = ~selection
    side = trading.positions(price, fair, chosen)[test]
    summary = {"chosen_threshold_eur": chosen, "test_start": SELECT_END,
               "mae_fair_value": float((fair - price.reindex(fair.index)).abs().mean())}
    sens = []
    for hs in (0.0, 1.0, 3.0):
        p = trading.pnl(side, price, idaep, half_spread=hs)
        sens.append({"half_spread_eur": hs, **trading.statistics(p, side)})
        if hs == 1.0:
            placebo = trading.placebo(side, price, idaep)
            summary.update(placebo_runs=int(len(placebo)), placebo_mean_eur=float(placebo.mean()),
                           placebo_p95_eur=float(np.quantile(placebo, 0.95)),
                           placebo_share_at_or_above=float((placebo >= p.sum()).mean()))
            curves["P&L"] = p.resample("D").sum().cumsum()
    save("trading_test", pd.DataFrame(sens))
    always = pd.Series(1.0, index=side.index)
    benchmarks = [{"strategy": "always sell day-ahead", **trading.statistics(trading.pnl(always, price, idaep), always)},
                  {"strategy": "always buy day-ahead", **trading.statistics(trading.pnl(-always, price, idaep), -always)}]
    save("trading_benchmarks", pd.DataFrame(benchmarks))
    info = [{"sample": s, **trading.information(own[m], tso[m], price[m], idaep[m])}
            for s, m in (("selection", own.index < SELECT_END), ("test", own.index >= SELECT_END))]
    save("trading_information", pd.DataFrame(info))
    (OUT / "trading_summary.json").write_text(json.dumps(summary, indent=2))
    print(summary)
    fig, ax = plt.subplots(figsize=(8, 3))
    ax.plot(curves["P&L"].index, curves["P&L"] / 1000)
    ax.set(ylabel="cumulative P&L (thousand EUR)", title=f"Test period, 10 MW, threshold {chosen:.0f} EUR/MWh")
    fig.tight_layout()
    fig.savefig(FIG / "fig9_trading_test.png", dpi=140)


def denmark_study() -> None:
    gen = denmark.generation(RAW, "2024-02-01", "2026-09-01")
    index = gen.index[(gen.index >= pd.Timestamp("2024-02-20", tz="UTC"))
                      & (gen.index < pd.Timestamp("2026-10-01", tz="UTC"))]
    gen = gen.reindex(pd.date_range(index[0], index[-1], freq="h"))
    sites = denmark.sites()
    on = sites.loc[sites.kind == "onshore", "name"].tolist()
    off = sites.loc[sites.kind == "offshore", "name"].tolist()
    wx = {}
    for source in ("icon", "ecmwf"):
        frames = {s.name: openmeteo.to_interval_means(
            openmeteo.load_point(source, s.name, s.lat, s.lon, "2024-02-20", "2026-09-30", RAW / "weather"))
            for s in sites.itertuples()}
        wx[source] = {v: pd.DataFrame({n: d[v] for n, d in frames.items()}).reindex(gen.index)
                      for v in openmeteo.VARIABLES}
    rows, bias_rows = [], []
    for tech in TECHS:
        proxy = denmark.capacity_proxy(gen[tech])
        cf = gen[tech] / proxy
        parts = [features.build(wx[s], tech, on, off) for s in ("icon", "ecmwf")]
        phys = pd.concat([p.add_prefix(f"{s}_") for (p, _), s in zip(parts, ("icon", "ecmwf"))], axis=1)
        full = pd.concat([q.add_prefix(f"{s}_") for (_, q), s in zip(parts, ("icon", "ecmwf"))], axis=1)
        pred = models.rolling_forecast(phys, full, cf, "2024-09-01", solar=tech == "solar", window_days=365)
        own = models.rolling_scale(pred["ensemble"] * proxy.reindex(pred.index), gen[tech])
        frame = pd.DataFrame({"own": own, "TSO": gen[f"{tech}_tso"].reindex(own.index)}).dropna()
        y = gen[tech].reindex(frame.index)
        meta = combine.combine(frame, y, "regression")
        mask = (frame.index >= pd.Timestamp(EVAL_START, tz="UTC")) & y.notna()
        scale = proxy.reindex(frame.index)
        # the published forecast has its own level: the same 30-day level correction as for the own forecast
        levelled = models.rolling_scale(frame["TSO"], gen[tech])
        for year, part in (frame["TSO"] - y)[mask].groupby(frame.index[mask].year):
            bias_rows.append({"tech": tech, "year": year, "tso_bias_mw": part.mean(),
                              "own_bias_mw": (frame["own"] - y)[part.index].mean(),
                              "mean_generation_mw": y[part.index].mean()})
        for name, value in (("TSO (Energinet)", frame["TSO"]), ("TSO, level corrected", levelled),
                            ("own (ICON+ECMWF)", frame["own"]), ("combination", meta)):
            err = (value - y)[mask]
            row = {"tech": tech, "forecast": name, "hours": int(mask.sum()), "mae_mw": err.abs().mean(),
                   "nmae_pct": (err.abs() / scale[mask]).mean() * 100, "bias_mw": err.mean(),
                   "mean_generation_mw": y[mask].mean()}
            if name != "TSO (Energinet)":
                row["dm_p_against_tso"] = metrics.diebold_mariano(y[mask], value[mask], frame["TSO"][mask])[1]
            rows.append(row)
    save("denmark", pd.DataFrame(rows))
    save("denmark_bias", pd.DataFrame(bias_rows))


def weekly(end: str = "2026-09-30", weeks: int = 4) -> None:
    """The regular stakeholder update: accuracy of the last weeks against the quarter before, per provider."""
    frames, actual, cap = providers()
    stop = pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)
    start = stop - pd.Timedelta(weeks=weeks)
    before = start - pd.Timedelta(days=91)
    lines = [f"# Renewable forecast performance, {weeks} weeks to {end}", ""]
    for tech in TECHS:
        frame, y = frames[tech], actual[tech]
        frame = frame.assign(**{"online combination": combine.combine(frame, y, "online")})
        now = (frame.index >= start) & (frame.index < stop)
        past = (frame.index >= before) & (frame.index < start)
        table = pd.DataFrame({
            "nMAE % now": (frame[now].sub(y[now], axis=0).abs().div(cap[tech][now], axis=0)).mean() * 100,
            "nMAE % quarter before": (frame[past].sub(y[past], axis=0).abs().div(cap[tech][past], axis=0)).mean() * 100,
            "bias MW now": frame[now].sub(y[now], axis=0).mean()}).sort_values("nMAE % now")
        worst = (frame["online combination"] - y)[now].resample("D").apply(lambda x: x.abs().mean()).idxmax()
        change = table["nMAE % now"] - table["nMAE % quarter before"]
        worse = (f"Largest deterioration: {change.idxmax()} ({change.max():+.2f} points)." if change.max() > 0.05
                 else "No provider deteriorated by more than 0.05 points.")
        lines += [f"## {tech}", "", table.round(2).to_markdown(), "",
                  f"Best now: **{table.index[0]}**. {worse} Worst day of the combination: {worst:%d %b}.", ""]
    (OUT / "weekly_update.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


PARTS = {"benchmark": benchmark, "incidents": incident_drill, "trading": trading_study, "denmark": denmark_study,
         "weekly": weekly}

if __name__ == "__main__":
    for part in sys.argv[1:] or PARTS:
        print(f"### {part}", flush=True)
        PARTS[part]()
