import json

import numpy as np
import pandas as pd

from wxpower import paper


def decision():
    q = pd.DataFrame({"q10": [40.0] * 6, "q50": [60.0] * 6, "q90": [100.0] * 6},
                     index=[f"{a:02d}-{b:02d}" for a, b in paper.BLOCKS])
    return {"delivery_date": "2026-01-02", "late": False, "orders": paper.orders(q, 2.0),
            "risk": {"mw_per_block": 2.0}, "created_at": "2026-01-01T08:00:00+01:00"}


def test_orders_sit_half_way_to_the_band_edges():
    o = decision()["orders"][0]
    assert o["sell_if_at_least"] == 80.0 and o["buy_if_at_most"] == 50.0


def test_execution_and_profit():
    da = [90.0, 45.0, 60.0, 80.0, 50.0, 120.0]
    intraday = [70.0, 55.0, 90.0, 90.0, 40.0, 150.0]
    s = paper.fill(decision(), da, intraday)
    assert [b["side"] for b in s["blocks"]] == [1, -1, 0, 1, -1, 1]
    # 2 MW x 4 h = 8 MWh per block, half spread 1 EUR
    expected = [20 * 8 - 8, 10 * 8 - 8, 0, -10 * 8 - 8, -10 * 8 - 8, -30 * 8 - 8]
    assert [b["pnl_eur"] for b in s["blocks"]] == expected
    assert s["pnl_eur"] == sum(expected) and s["blocks_traded"] == 5


def test_blocks_without_volume_are_not_traded():
    d = decision()
    for o in d["orders"]:
        o["mw"] = 0.0
    s = paper.fill(d, [90.0] * 6, [70.0] * 6)
    assert s["blocks_traded"] == 0 and s["pnl_eur"] == 0


def test_volume_respects_the_daily_limit():
    index = pd.date_range("2025-01-01", periods=24 * 300, freq="h", tz="UTC")
    spread = pd.Series(np.random.default_rng(1).normal(0, 40, len(index)), index=index)
    mw, loss = paper.volume(spread, limit=3000)
    assert 0 < mw <= paper.MAX_MW and mw * loss <= 3000 + 1e-6
    assert paper.volume(spread * 0, limit=1e9)[0] == paper.MAX_MW


def test_drawdown_and_review_ignore_late_decisions(tmp_path):
    for day, pnl, late in (("2026-01-02", 500.0, False), ("2026-01-03", -800.0, False), ("2026-01-04", 9000.0, True)):
        d = {**decision(), "delivery_date": day, "late": late}
        s = paper.fill(d, [60.0] * 6, [60.0] * 6)
        s["pnl_eur"] = pnl
        (tmp_path / f"{day}.json").write_text(json.dumps({"decision": d, "sha256": paper.digest(d), "settlement": s}))
    assert paper.drawdown(paper.entries(tmp_path)) == 800.0
    text = paper.review(tmp_path)
    assert "late, not counted" in text and "Settled days: 2." in text


def test_the_first_day_of_a_month_is_settled(tmp_path, monkeypatch):
    """Delivery on the 1st starts at 23:00 UTC of the previous month, which is in that month's price file."""
    def csv(url):
        if "IdAep" not in url:
            return "Datum;Zeitzone;von;bis;reBAP unterdeckt;reBAP ueberdeckt\n"
        first, end = url.split("/")[-2:]
        quarters = pd.date_range(first, end, freq="15min", inclusive="left")
        return "Datum von;von;Zeitzone;bis;Zeitzone;ID AEP\n" + "".join(
            f"{t:%Y-%m-%d};{t:%H:%M};UTC;;UTC;50,00\n" for t in quarters)

    def series(name, start, end, cache_dir):
        index = pd.date_range(start, pd.Timestamp(end) + pd.Timedelta(days=1), freq="h", tz="UTC", inclusive="left")
        return pd.Series(90.0, index=index)

    def no_forecast(day):
        raise RuntimeError("no run")

    monkeypatch.setattr(paper.netztransparenz, "_get_csv", csv)
    monkeypatch.setattr(paper.smard, "load_series", series)
    monkeypatch.setattr(paper, "own_forecast", no_forecast)
    monkeypatch.setattr(paper, "RAW", tmp_path / "raw")
    d = {**decision(), "delivery_date": "2026-02-01"}
    (tmp_path / "2026-02-01.json").write_text(json.dumps({"decision": d, "sha256": paper.digest(d)}))
    assert paper.settle(tmp_path) == ["2026-02-01"]


def test_a_day_without_prices_is_replaced_and_noted():
    index = pd.date_range("2026-11-01", periods=24 * 28, freq="h", tz="UTC")
    price = pd.Series(np.arange(len(index), dtype=float), index=index)
    hours = index[-24:]
    price.loc[hours - pd.Timedelta(hours=168)] = np.nan
    price.loc[hours] = np.nan
    new = pd.DataFrame({"price_lag24": price.shift(24), "price_lag168": price.shift(168)}).loc[hours]
    filled, notes = paper.fill_price_lags(new, price)
    assert list(filled.price_lag168) == list(price.shift(336).loc[hours])
    assert filled.price_lag24.equals(new.price_lag24) and len(notes) == 1


def test_price_quantiles_do_not_cross():
    rng = np.random.default_rng(2)
    x = pd.DataFrame(rng.normal(size=(300, 3)), columns=["a", "b", "c"])
    y = pd.Series(x.a * 10 + rng.normal(0, 5, 300))
    q = paper.fit_quantiles(x, y, x.head(40))
    assert list(q.columns) == ["q10", "q50", "q90"] and (q.q10 <= q.q50).all() and (q.q50 <= q.q90).all()


def test_a_changed_decision_is_detected():
    d = decision()
    h = paper.digest(d)
    d["orders"][0]["mw"] = 9.0
    assert paper.digest(d) != h
