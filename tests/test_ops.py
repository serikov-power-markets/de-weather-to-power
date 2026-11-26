"""The daily job on synthetic inputs: contracts, quality checks, fallbacks, store and reports."""

import numpy as np
import pandas as pd
import pytest
from openpyxl import load_workbook

from wxpower import models
from wxpower.ops import cli, contracts, pipeline, quality, report, stream
from wxpower.ops.registry import Registry
from wxpower.ops.store import Store
from wxpower.sites import all_sites

SITES = all_sites()
POINTS = SITES["name"].tolist()


class FakeProvider:
    """Smooth synthetic weather; generation follows it with noise."""

    def __init__(self, start="2025-01-01", end="2026-07-10", broken=()):
        self.index = pd.date_range(start, end, freq="h", tz="UTC")
        n, rng = len(self.index), np.random.default_rng(0)
        slow = pd.Series(rng.standard_normal(n)).rolling(36, min_periods=1).mean().to_numpy()
        wind = np.clip(8 + 14 * slow, 0, 24)
        sun = np.clip(700 * np.sin((self.index.hour.to_numpy() - 6) / 12 * np.pi), 0, None)
        self.base = {"wind_speed_100m": wind, "wind_speed_10m": 0.7 * wind, "shortwave_radiation": sun,
                     "direct_radiation": 0.6 * sun, "temperature_2m": 10 + 5 * slow}
        self.broken = dict(broken)
        cap = {"onshore": 60_000.0, "offshore": 9_000.0, "solar": 90_000.0}
        out = {}
        for t in contracts.TECHS:
            x = np.clip((wind - 3) / 14, 0, 1) if t != "solar" else sun / 1000
            out[t] = cap[t] * np.clip(x * 0.8 + 0.01 * rng.standard_normal(n), 0, 1)
            out[f"{t}_tso"] = cap[t] * np.clip(x * 0.8, 0, 1)
        self._actuals = pd.DataFrame(out, index=self.index)
        self.cap = cap

    def weather(self, source, hours):
        rng = np.random.default_rng(len(source))
        frames = {}
        for v, series in self.base.items():
            s = pd.Series(series, index=self.index).reindex(hours)
            noise = rng.uniform(0.98, 1.02, (len(hours), len(POINTS)))
            frames[v] = pd.DataFrame(s.to_numpy()[:, None] * noise, index=hours, columns=POINTS)
        kind = self.broken.get(source)
        if kind == "missing":
            frames["wind_speed_100m"] = frames["wind_speed_100m"] * np.nan
            frames["wind_speed_10m"] = frames["wind_speed_10m"] * np.nan
        elif kind == "range":
            frames["temperature_2m"].iloc[3, 2] = 99.0
        elif kind == "frozen":
            frames["wind_speed_100m"].iloc[:, 0] = 7.5
        return frames

    def actuals(self):
        return self._actuals

    def capacity(self, hours):
        return pd.DataFrame({k: np.full(len(hours), v) for k, v in self.cap.items()}, index=hours)


@pytest.fixture(autouse=True)
def small_models(monkeypatch):
    """Tiny models keep the tests fast; the pipeline logic is what is tested."""
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.linear_model import LinearRegression

    monkeypatch.setattr(models, "make", lambda name, seed=0: LinearRegression(positive=True) if name == "linear"
                        else HistGradientBoostingRegressor(max_iter=15, random_state=seed))


def build(tmp_path, **kwargs):
    store = Store(tmp_path / "s.duckdb")
    return pipeline.Pipeline(FakeProvider(**kwargs), Registry(tmp_path / "models"), store, tmp_path), store


def test_delivery_hours_follow_daylight_saving():
    assert len(contracts.delivery_hours("2026-03-29")) == 23
    assert len(contracts.delivery_hours("2026-10-25")) == 25
    assert contracts.delivery_hours("2026-07-01")[0] == pd.Timestamp("2026-06-30 22:00", tz="UTC")


def test_contract_rejects_a_wrong_shape():
    hours = contracts.delivery_hours("2026-07-01")
    weather = FakeProvider().weather("icon", hours)
    contracts.check_weather(weather, POINTS)
    with pytest.raises(contracts.ContractError):
        contracts.check_weather({k: v for k, v in weather.items() if k != "temperature_2m"}, POINTS)
    with pytest.raises(contracts.ContractError):
        contracts.check_weather(weather, POINTS + ["nowhere"])
    with pytest.raises(contracts.ContractError):
        contracts.check_index(hours.tz_localize(None), "x")


@pytest.mark.parametrize("fault,check", [("missing", "missing_share"), ("range", "values_out_of_range"),
                                         ("frozen", "longest_constant_wind_hours")])
def test_quality_checks_find_injected_faults(fault, check):
    hours = pd.date_range("2026-07-01", periods=48, freq="h", tz="UTC")
    clean = quality.weather_checks(FakeProvider().weather("icon", hours), hours, "icon")
    assert not quality.blocked(clean)
    bad = quality.weather_checks(FakeProvider(broken={"icon": fault}).weather("icon", hours), hours, "icon")
    assert [r["check"] for r in bad if not r["passed"]] == [check]


def test_longest_constant_run_ignores_gaps():
    assert quality.longest_constant_run(np.array([1.0, 1.0, np.nan, 1.0, 2.0, 2.0, 2.0])) == 3


def test_run_is_stored_and_rerun_replaces_the_view_without_deleting(tmp_path):
    pipe, store = build(tmp_path)
    first = pipe.run("2026-07-01")
    second = pipe.run("2026-07-01")
    assert first["status"] == "ok" and first["published"] and first["hours"] == 24
    assert first["input_hash"] == second["input_hash"]
    assert store.query("SELECT count(*) AS n FROM forecasts")["n"][0] == 2 * 24 * 3
    latest = store.query("SELECT DISTINCT run_id FROM latest_forecast")
    assert latest["run_id"].tolist() == [second["run_id"]]
    manifest = pipe.registry.load("2026-07", "nwp2")[1]
    assert pd.Timestamp(manifest["train_end_exclusive"]) == pd.Timestamp("2026-06-30", tz="UTC")


def test_training_uses_nothing_after_the_publication_lag(tmp_path):
    pipe, _ = build(tmp_path)
    changed, _ = build(tmp_path / "b")
    later = changed.provider.index >= pd.Timestamp("2026-06-30", tz="UTC")
    changed.provider._actuals.loc[later, "onshore"] = 0.0
    a = pipe.registry.train(pipe.provider, "2026-07", "icon", tmp_path)
    b = changed.registry.train(changed.provider, "2026-07", "icon", tmp_path)
    assert a["data_hash"] == b["data_hash"]


def test_one_bad_source_degrades_to_the_single_model(tmp_path):
    pipe, store = build(tmp_path, broken={"ecmwf": "frozen"})
    res = pipe.run("2026-07-01")
    assert (res["status"], res["model_set"], res["published"]) == ("degraded", "icon", True)
    assert any("ecmwf" in c for c in res["failed_checks"])


def test_no_weather_falls_back_to_persistence_and_says_so(tmp_path):
    pipe, store = build(tmp_path, broken={"icon": "missing", "ecmwf": "missing"})
    res = pipe.run("2026-07-01")
    assert res["status"] == "fallback" and res["model_set"] is None
    stored = store.query("SELECT forecast_mw FROM latest_forecast WHERE tech = 'onshore' ORDER BY ts_utc")
    hours = contracts.delivery_hours("2026-07-01")
    expected = pipe.provider.actuals()["onshore"].reindex(hours - pd.Timedelta(days=2))
    assert np.allclose(stored["forecast_mw"], expected)


def test_impossible_forecast_is_not_published(tmp_path):
    pipe, store = build(tmp_path, broken={"icon": "missing", "ecmwf": "missing"})
    pipe.provider._actuals["solar"] = 1e9
    res = pipe.run("2026-07-01")
    assert res["status"] == "rejected" and not res["published"]
    assert store.query("SELECT count(*) AS n FROM forecasts")["n"][0] == 0
    assert store.query("SELECT count(*) AS n FROM runs")["n"][0] == 1


def test_correction_removes_a_persistent_level_error(tmp_path):
    pipe, store = build(tmp_path)
    for day in pd.date_range("2026-05-25", "2026-07-02").strftime("%Y-%m-%d"):
        pipe.run(day)
    pipe.score("2026-05-25", "2026-07-02")
    issued = pipeline.issue_time("2026-07-05")
    store.db.execute("UPDATE actuals SET actual_mw = actual_mw * 0.8")
    hours = contracts.delivery_hours("2026-07-05")
    raw = pd.Series(1000.0, index=hours)
    corrected = pipe.correct(raw, "onshore", issued)
    assert 700 < corrected.mean() < 900


def test_report_workbook_has_formulas_that_match_the_store(tmp_path):
    pipe, store = build(tmp_path)
    pipe.run("2026-07-01")
    pipe.score("2026-07-01", "2026-07-01")
    text = report.summary_markdown(store, "2026-07-01", "2026-07-01")
    assert "onshore" in text and "ok" in text
    book = load_workbook(report.excel(store, "2026-07-01", "2026-07-01", tmp_path / "r.xlsx"))
    assert book["KPI"]["C2"].value == "=AVERAGE(onshore!G2:G25)"
    assert book["onshore"]["G2"].value == "=ABS(B2-D2)" and book["onshore"].max_row == 25


def test_command_line_interface(tmp_path, capsys):
    assert cli.main(["--root", str(tmp_path), "sql", "SELECT count(*) AS n FROM runs"]) == 0
    assert "0" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["--help"])


class FakeBroker:
    """Producer and consumer ends of one partition, enough to test the event handling without a broker."""

    def __init__(self):
        self.log, self.offset, self.committed = [], 0, 0

    def send(self, topic, key, value):
        self.log.append(value)
        return type("Done", (), {"get": lambda self, timeout: None})()

    def flush(self):
        pass

    def poll(self, timeout_ms, max_records):
        batch = self.log[self.offset:self.offset + max_records]
        self.offset += len(batch)
        return {"p0": [type("Msg", (), {"value": v}) for v in batch]} if batch else {}

    def commit(self):
        self.committed = self.offset


def test_events_reach_the_consumer_once_even_when_delivered_twice(tmp_path):
    pipe, store = build(tmp_path)
    first = pipe.run("2026-07-01")
    broker = FakeBroker()
    assert stream.publish(broker, store, first["run_id"]) == 72
    stream.publish(broker, store, first["run_id"])                       # redelivery
    broker.log.append(b"not json")
    broker.log.append(b'{"schema": "forecast.v0"}')
    sink = stream.Sink(tmp_path / "desk.duckdb")
    done = stream.consume(broker, sink)
    assert done["applied"] == 144 and done["rejected"] == 2 and broker.committed == 146
    assert sink.db.execute("SELECT count(*) FROM desk_forecast").fetchone()[0] == 72


def test_an_older_run_does_not_overwrite_a_newer_one(tmp_path):
    pipe, store = build(tmp_path)
    old, new = pipe.run("2026-07-01"), pipe.run("2026-07-01")
    broker = FakeBroker()
    stream.publish(broker, store, new["run_id"])
    stream.publish(broker, store, old["run_id"])                         # arrives late
    sink = stream.Sink(tmp_path / "desk.duckdb")
    stream.consume(broker, sink)
    ids = sink.db.execute("SELECT DISTINCT run_id FROM desk_forecast").fetchall()
    assert ids == [(new["run_id"],)]


def test_decode_rejects_values_outside_the_contract(tmp_path):
    pipe, store = build(tmp_path)
    pipe.run("2026-07-01")
    event = stream.events(store)[0]
    assert stream.decode(stream.encode(event)[1]) == event
    for change in ({"forecast_mw": -1.0}, {"tech": "coal"}, {"ts_utc": 5}):
        with pytest.raises(ValueError):
            stream.decode(stream.encode({**event, **change})[1])
