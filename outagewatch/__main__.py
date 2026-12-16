"""CLI: python -m outagewatch {collect|sync-targets|init-db|probe URL}"""
from __future__ import annotations

import argparse
import logging
import sys
import time

from . import uptime
from .collect import run_once, sync_targets
from .db import init_db, session
from .fetch import Fetcher


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="outagewatch")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect", help="poll every target once and update incidents")
    sub.add_parser("sync-targets", help="load targets.yaml into the DB")
    sub.add_parser("init-db", help="create tables")
    lp = sub.add_parser("loop", help="local stand-in for the cron: collect every N minutes until Ctrl+C")
    lp.add_argument("--every", type=float, default=15, help="minutes between runs (default 15)")
    sub.add_parser("x-plan", help="print X queries and worst-case cost; never calls X")
    xr = sub.add_parser("x-resume", help="un-suspend an X query after tightening it")
    xr.add_argument("key")
    pr = sub.add_parser("probe", help="check one URL and print the state (no DB)")
    pr.add_argument("url")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if a.cmd == "init-db":
        init_db()
    elif a.cmd == "sync-targets":
        init_db()
        with session() as s:
            sync_targets(s)
    elif a.cmd == "probe":
        f = Fetcher(per_host_delay=0)
        r = f.get(a.url)
        f.close()
        print(*uptime.classify(r), r.status, f"{r.latency_ms} ms", sep=" | ")
    elif a.cmd == "x-plan":
        from . import xsearch
        init_db()
        with session() as s:
            sync_targets(s)
            print(xsearch.plan(xsearch.load_queries(s)))
    elif a.cmd == "x-resume":
        from .db import XQuery
        init_db()
        with session() as s:
            st = s.get(XQuery, a.key)
            if st is None:
                print(f"no state for {a.key}: it has never run")
            else:
                st.suspended, st.suspended_reason = False, ""
                print(f"{a.key} resumed")
    elif a.cmd == "collect":
        _collect()
    elif a.cmd == "loop":
        logging.getLogger("httpx").setLevel(logging.WARNING)
        while True:
            started = time.monotonic()
            try:
                _collect()
            except Exception:  # a bad run must not stop the loop; the next one may work
                logging.exception("collector run failed")
            time.sleep(max(0.0, a.every * 60 - (time.monotonic() - started)))
    return 0


def _collect() -> None:
    run = run_once()
    print(f"{time.strftime('%H:%M')} run {run.id}: {run.checks} checks, {run.failures} not up"
          + (f" | {run.note}" if run.note else ""), flush=True)


if __name__ == "__main__":
    sys.exit(main())
