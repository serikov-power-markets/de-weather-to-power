"""Publish the forecasts of a run as Kafka events and consume them into a consumer-side store.

Event design (schema forecast.v1): one message per delivery hour and technology, key = technology, so the
events of a technology stay ordered within its partition. The consumer is idempotent: it keeps, per hour and
technology, the row of the newest run, and commits its offsets only after the database commit. A message that
is delivered twice therefore changes nothing.

Needs the optional dependency kafka-python (`pip install -e ".[stream]"`) and a broker.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pandas as pd

from .contracts import TECHS
from .store import Store

TOPIC = "forecasts.dayahead.v1"
SCHEMA = "forecast.v1"
FIELDS = {"schema": str, "run_id": str, "run_created_at": str, "delivery_date": str, "status": str,
          "ts_utc": str, "tech": str, "forecast_mw": float, "capacity_mw": float}


def events(store: Store, run_id: str | None = None) -> list[dict]:
    """The events of one run (default: the newest run that published a forecast)."""
    if run_id is None:
        newest = store.query("SELECT run_id FROM runs WHERE status <> 'rejected' ORDER BY created_at DESC LIMIT 1")
        if newest.empty:
            return []
        run_id = newest["run_id"][0]
    df = store.query(
        "SELECT f.run_id, r.created_at, r.delivery_date, r.status, f.ts_utc, f.tech, f.forecast_mw, f.capacity_mw "
        "FROM forecasts f JOIN runs r USING (run_id) WHERE f.run_id = ? ORDER BY f.ts_utc, f.tech", [run_id])
    return [{"schema": SCHEMA, "run_id": r.run_id, "run_created_at": pd.Timestamp(r.created_at).isoformat(),
             "delivery_date": f"{pd.Timestamp(r.delivery_date):%Y-%m-%d}", "status": r.status,
             "ts_utc": pd.Timestamp(r.ts_utc).isoformat(), "tech": r.tech, "forecast_mw": float(r.forecast_mw),
             "capacity_mw": float(r.capacity_mw)} for r in df.itertuples()]


def encode(event: dict) -> tuple[bytes, bytes]:
    return event["tech"].encode(), json.dumps(event, sort_keys=True).encode()


def decode(value: bytes) -> dict:
    """Parse and validate one message; raises ValueError for anything that is not a forecast.v1 event."""
    try:
        e = json.loads(value)
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ValueError(f"not JSON: {err}") from err
    if not isinstance(e, dict) or e.get("schema") != SCHEMA:
        raise ValueError("unknown schema")
    for name, kind in FIELDS.items():
        if not isinstance(e.get(name), (int, float) if kind is float else kind):
            raise ValueError(f"field {name} missing or of the wrong type")
    if e["tech"] not in TECHS or not 0 <= e["forecast_mw"] <= e["capacity_mw"]:
        raise ValueError("value outside the contract")
    return e


def publish(producer, store: Store, run_id: str | None = None, topic: str = TOPIC) -> int:
    messages = events(store, run_id)
    futures = [producer.send(topic, key=k, value=v) for k, v in map(encode, messages)]
    producer.flush()
    for f in futures:
        f.get(timeout=30)             # raises if the broker did not acknowledge the message
    return len(messages)


class Sink:
    """Consumer-side table: the newest published forecast per hour and technology, plus rejected messages."""

    def __init__(self, path: Path | str):
        self.db = duckdb.connect(str(path))
        self.db.execute("SET TimeZone = 'UTC'")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS desk_forecast (ts_utc TIMESTAMPTZ, tech VARCHAR, forecast_mw DOUBLE, "
            "capacity_mw DOUBLE, run_id VARCHAR, run_created_at TIMESTAMPTZ, status VARCHAR, "
            "PRIMARY KEY (ts_utc, tech))")
        self.db.execute("CREATE TABLE IF NOT EXISTS rejected (reason VARCHAR, payload VARCHAR)")

    def write(self, values: list[bytes]) -> dict:
        """Apply a batch in one transaction."""
        applied = rejected = 0
        self.db.execute("BEGIN")
        for value in values:
            try:
                e = decode(value)
            except ValueError as err:
                self.db.execute("INSERT INTO rejected VALUES (?, ?)", [str(err), value[:500].decode("latin-1")])
                rejected += 1
                continue
            self.db.execute(
                "INSERT INTO desk_forecast VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (ts_utc, tech) DO UPDATE SET "
                "forecast_mw = excluded.forecast_mw, capacity_mw = excluded.capacity_mw, run_id = excluded.run_id, "
                "run_created_at = excluded.run_created_at, status = excluded.status "
                "WHERE excluded.run_created_at >= desk_forecast.run_created_at",
                [e["ts_utc"], e["tech"], e["forecast_mw"], e["capacity_mw"], e["run_id"], e["run_created_at"],
                 e["status"]])
            applied += 1
        self.db.execute("COMMIT")
        return {"applied": applied, "rejected": rejected}

    def close(self) -> None:
        self.db.close()


def consume(consumer, sink: Sink, idle_polls: int = 3, join_polls: int = 20) -> dict:
    """Poll until the topic is idle, writing each batch before committing its offsets.

    A new member of a consumer group receives nothing until the group has assigned it partitions, so empty
    polls count as idle only once partitions are assigned (or after join_polls attempts)."""
    total = {"applied": 0, "rejected": 0, "batches": 0}
    idle = waited = 0
    while idle < idle_polls:
        polled = consumer.poll(timeout_ms=2000, max_records=500)
        values = [m.value for batch in polled.values() for m in batch]
        if not values:
            assignment = getattr(consumer, "assignment", None)
            if assignment is not None and not assignment() and waited < join_polls:
                waited += 1
            else:
                idle += 1
            continue
        idle = 0
        done = sink.write(values)
        consumer.commit()
        total = {"applied": total["applied"] + done["applied"], "rejected": total["rejected"] + done["rejected"],
                 "batches": total["batches"] + 1}
    return total


def kafka_producer(bootstrap: str):
    from kafka import KafkaProducer

    return KafkaProducer(bootstrap_servers=bootstrap, acks="all", retries=5)


def kafka_consumer(bootstrap: str, group: str, topic: str = TOPIC):
    from kafka import KafkaConsumer

    return KafkaConsumer(topic, bootstrap_servers=bootstrap, group_id=group, enable_auto_commit=False,
                         auto_offset_reset="earliest", consumer_timeout_ms=5000)
