"""Command line interface.

  wxpower train --month 2026-08                 fit and register the models of a month
  wxpower forecast --date 2026-08-15            one run on cached data
  wxpower backtest --start 2026-07-01 --end 2026-09-30     replay the daily job over a period
  wxpower daily [--date tomorrow] [--live]      the scheduled job: forecast, store, report
  wxpower report --start ... --end ...          Markdown summary and Excel workbook
  wxpower sql "SELECT * FROM daily_kpi LIMIT 5" query the store
  wxpower publish [--run-id ID]                 send a run to the Kafka topic (extra "stream")
  wxpower consume --sink data/ops/desk.duckdb   write the topic into a consumer-side store

Exit code 0: published with the two-model set; 2: published degraded or fallback; 3: nothing published.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

from . import stream
from .pipeline import Pipeline
from .providers import CachedProvider, LiveProvider
from .registry import MODEL_SETS, Registry
from .report import excel, summary_markdown
from .store import Store

EXIT = {"ok": 0, "degraded": 2, "fallback": 2, "rejected": 3}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wxpower", description="Day-ahead wind and solar forecasts for Germany")
    p.add_argument("--root", type=Path, default=Path.cwd(), help="project directory (default: current directory)")
    p.add_argument("--raw", type=Path, help="raw data cache (default: <root>/data/raw)")
    p.add_argument("--work", type=Path, help="models, store and reports (default: <root>/data/ops)")
    sub = p.add_subparsers(dest="command", required=True)
    t = sub.add_parser("train", help="fit and register the models of one month")
    t.add_argument("--month", required=True, help="YYYY-MM")
    t.add_argument("--sets", default=",".join(MODEL_SETS))
    f = sub.add_parser("forecast", help="one run on cached data")
    f.add_argument("--date", required=True)
    b = sub.add_parser("backtest", help="replay the daily job over a period")
    b.add_argument("--start", required=True)
    b.add_argument("--end", required=True)
    d = sub.add_parser("daily", help="the scheduled job")
    d.add_argument("--date", default="tomorrow")
    d.add_argument("--live", action="store_true", help="refresh actuals from SMARD and weather from Open-Meteo")
    d.add_argument("--history-start", default="2024-02-20")
    r = sub.add_parser("report", help="Markdown summary and Excel workbook of a period")
    r.add_argument("--start", required=True)
    r.add_argument("--end", required=True)
    q = sub.add_parser("sql", help="query the store")
    q.add_argument("query")
    pb = sub.add_parser("publish", help="send the forecasts of a run to Kafka")
    pb.add_argument("--run-id")
    pb.add_argument("--bootstrap", default="localhost:9092")
    cs = sub.add_parser("consume", help="read the Kafka topic into a consumer-side store until it is idle")
    cs.add_argument("--bootstrap", default="localhost:9092")
    cs.add_argument("--group", default="desk")
    cs.add_argument("--sink", type=Path)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    raw = args.raw or args.root / "data" / "raw"
    work = args.work or args.root / "data" / "ops"
    store = Store(work / "forecasts.duckdb")
    try:
        if args.command == "sql":
            print(store.query(args.query).to_string(index=False))
            return 0
        if args.command == "publish":
            producer = stream.kafka_producer(args.bootstrap)
            print(f"published {stream.publish(producer, store, args.run_id)} events to {stream.TOPIC}")
            producer.close()
            return 0
        if args.command == "consume":
            sink = stream.Sink(args.sink or work / "desk.duckdb")
            consumer = stream.kafka_consumer(args.bootstrap, args.group)
            print(json.dumps(stream.consume(consumer, sink)))
            consumer.close()
            sink.close()
            return 0
        if args.command == "report":
            text = summary_markdown(store, args.start, args.end)
            out = work / "reports" / f"report_{args.start}_{args.end}.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            book = excel(store, args.start, args.end, out.with_suffix(".xlsx"))
            print(text)
            print(f"written: {out} and {book}")
            return 0
        live = args.command == "daily" and args.live
        provider = LiveProvider(raw, args.history_start) if live else CachedProvider(raw)
        registry = Registry(work / "models")
        pipe = Pipeline(provider, registry, store, args.root)
        if args.command == "train":
            for name in args.sets.split(","):
                m = registry.train(provider, args.month, name, args.root)
                print(json.dumps({k: m[k] for k in ("month", "model_set", "rows", "code_version")}))
            return 0
        if args.command == "backtest":
            worst = 0
            for day in pd.date_range(args.start, args.end, freq="D").strftime("%Y-%m-%d"):
                res = pipe.run(day, note="backtest")
                worst = max(worst, EXIT[res["status"]])
                print(day, res["status"], res["model_set"], ";".join(res["failed_checks"]), flush=True)
            pipe.score(args.start, args.end)
            print(summary_markdown(store, args.start, args.end))
            return worst
        day = args.date
        if day == "tomorrow":
            day = (pd.Timestamp.now(tz="Europe/Berlin") + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        res = pipe.run(day, note="live" if live else args.command)
        print(json.dumps(res, default=str, indent=2))
        if args.command == "daily":
            start = (pd.Timestamp(day) - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
            # live scoring: earlier published forecasts against the actuals that have arrived since
            scored = pipe.score(start, (pd.Timestamp(day) - pd.Timedelta(days=2)).strftime("%Y-%m-%d"))
            print(f"scored: {scored} actual values stored")
            report = work / "reports" / f"daily_{day}.md"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(summary_markdown(store, start, day), encoding="utf-8")
            store.export_parquet(work / "parquet")
            print(f"report: {report}")
        return EXIT[res["status"]]
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
