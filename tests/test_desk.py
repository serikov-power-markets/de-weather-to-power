import numpy as np
import pandas as pd

from wxpower.desk import combine, denmark, improve, incidents, trading, vendors


def toy(days=90, seed=0):
    rng = np.random.default_rng(seed)
    index = pd.date_range("2025-01-01", periods=24 * days, freq="h", tz="UTC")
    actual = pd.Series(1000 + 400 * np.sin(np.arange(len(index)) / 17) + rng.normal(0, 20, len(index)), index=index)
    frame = pd.DataFrame({"good": actual + rng.normal(0, 30, len(index)),
                          "bad": actual + 100 + rng.normal(0, 200, len(index)),
                          "other": actual + rng.normal(0, 80, len(index))}, index=index)
    return frame, actual


def test_combinations_use_published_errors_only():
    frame, actual = toy()
    cut = pd.Timestamp("2025-03-01", tz="UTC")
    changed = actual.copy()
    changed[changed.index >= cut - pd.Timedelta(days=1)] += 5000          # the day before delivery is not published
    for method in combine.METHODS:
        a = combine.combine(frame, actual, method, scale=100.0)
        b = combine.combine(frame, changed, method, scale=100.0)
        day = (a.index >= cut) & (a.index < cut + pd.Timedelta(days=1))
        np.testing.assert_allclose(a[day], b[day], err_msg=method)


def test_weighted_methods_favour_the_accurate_provider():
    frame, actual = toy()
    start = 24 * 30
    equal = (combine.combine(frame, actual, "equal") - actual).abs().iloc[start:].mean()
    for method in ("best of past", "inverse error", "regression", "online"):
        assert (combine.combine(frame, actual, method) - actual).abs().iloc[start:].mean() < equal, method


def test_missing_provider_is_left_out():
    frame, actual = toy()
    frame.iloc[24 * 60:24 * 61, 0] = np.nan
    for method in combine.METHODS:
        out = combine.combine(frame, actual, method)
        assert out.iloc[24 * 60:24 * 61].notna().all(), method


def test_leaderboard_and_summary():
    frame, actual = toy()
    assert (vendors.leaderboard(frame, actual)["leader"] == "good").mean() > 0.95
    capacity = pd.Series(2000.0, index=actual.index)
    table = vendors.summary(frame, actual, capacity, "other")
    assert table.iloc[0].provider == "good" and table.iloc[0].dm_p < 0.01


def test_conformal_calibration_restores_coverage():
    frame, actual = toy(150)
    narrow = pd.DataFrame({"q10": frame["good"] - 5, "q50": frame["good"], "q90": frame["good"] + 5})
    wide = improve.calibrate(narrow, actual)
    inside = ((actual >= wide.q10) & (actual <= wide.q90)).iloc[24 * 40:].mean()
    assert 0.72 < inside < 0.88
    assert (wide.q10 <= wide.q50).all() and (wide.q50 <= wide.q90).all()


def test_incident_detection():
    frame, actual = toy()
    distance = incidents.daily_distance(frame)
    today, before = frame.iloc[24 * 60:24 * 61].copy(), frame.iloc[24 * 59:24 * 60]
    history = distance[distance.index < today.index[0]]
    for kind in ("missing", "stale", "frozen"):
        faulty = today.copy()
        faulty["good"] = incidents.inject(today["good"], before["good"], kind, np.random.default_rng(1))
        assert kind in incidents.detect(faulty, before, history)["good"]
    faulty = today.copy()
    faulty["good"] = today["good"] * 3
    assert "outlier" in incidents.detect(faulty, before, history)["good"]


def test_trading_profit_and_loss():
    index = pd.date_range("2026-01-01", periods=4, freq="h", tz="UTC")
    price = pd.Series([100.0, 100.0, 50.0, 80.0], index=index)
    idaep = pd.Series([90.0, 120.0, 60.0, np.nan], index=index)
    fair = pd.Series([70.0, 130.0, 52.0, 10.0], index=index)
    side = trading.positions(price, fair, 10.0)
    assert side.tolist() == [1.0, -1.0, 0.0, 1.0]
    p = trading.pnl(side, price, idaep, volume_mw=10.0, half_spread=1.0)
    assert p.tolist() == [90.0, 190.0, 0.0, 0.0]


def test_entsoe_generation_parser_repeats_omitted_points():
    xml = b"""<GL_MarketDocument xmlns="urn:x"><TimeSeries><curveType>A03</curveType>
    <MktPSRType><psrType>B19</psrType></MktPSRType><Period><timeInterval><start>2025-01-01T00:00Z</start>
    <end>2025-01-01T04:00Z</end></timeInterval><resolution>PT60M</resolution>
    <Point><position>1</position><quantity>10</quantity></Point>
    <Point><position>3</position><quantity>30</quantity></Point></Period></TimeSeries>
    <TimeSeries><outBiddingZone_Domain.mRID>x</outBiddingZone_Domain.mRID><MktPSRType><psrType>B19</psrType>
    </MktPSRType></TimeSeries></GL_MarketDocument>"""
    df = denmark.parse(xml)
    assert df["value"].tolist() == [10, 10, 30, 30] and (df["tech"] == "onshore").all()
