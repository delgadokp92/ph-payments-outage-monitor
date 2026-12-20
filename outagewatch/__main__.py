"""CLI: python -m outagewatch <command>. Run with -h for the list."""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from . import config, uptime
from .collect import run_once, sync_targets
from .db import init_db, session
from .fetch import Fetcher


def main(argv: list[str] | None = None) -> int:
    from . import __version__
    p = argparse.ArgumentParser(prog="outagewatch")
    p.add_argument("--version", action="version", version=f"outagewatch {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect", help="poll every target once and update incidents")
    sub.add_parser("sync-targets", help="load targets.yaml into the DB")
    sub.add_parser("init-db", help="create tables")
    lp = sub.add_parser("loop", help="local stand-in for the cron: collect every N minutes until Ctrl+C")
    lp.add_argument("--every", type=float, default=15, help="minutes between runs (default 15)")
    sub.add_parser("x-plan", help="print X queries and worst-case cost; never calls X")
    wd = sub.add_parser("watchdog", help="exit 1 if no collector run finished recently (GitHub then emails the owner)")
    wd.add_argument("--minutes", type=int, default=60)
    xr = sub.add_parser("x-resume", help="un-suspend an X query after tightening it")
    xr.add_argument("key")
    ii = sub.add_parser("institutions-import", help="read the BSP participant-list PDFs with Claude -> institutions.csv")
    ii.add_argument("--dir", default=None, help="folder with the downloaded PDFs (default data/bsp_lists)")
    sub.add_parser("institutions-refresh", help="monthly: conditional download of the BSP lists; re-read with Claude only if changed")
    tr = sub.add_parser("trial-report", help="write the accuracy-trial report for one PHT day (default: yesterday)")
    tr.add_argument("--day", help="YYYY-MM-DD (Philippine time)")
    rp = sub.add_parser("replay", help="re-run the report rule on stored data with other thresholds (offline)")
    rp.add_argument("--days", type=int, default=14)
    rp.add_argument("--thresholds", default="6,8,10", help="reports per hour, comma-separated")
    rp.add_argument("--ratio", type=float, default=None, help="times the usual rate (default: current setting)")
    sub.add_parser("institutions-match", help="suggest official_name values for targets.yaml entities")
    fa = sub.add_parser("false-alarm", help="mark an incident as a false alarm, with a public reason")
    fa.add_argument("incident_id", type=int)
    fa.add_argument("reason")
    sub.add_parser("ai-status", help="AI settings and spend so far; never calls Claude")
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
    elif a.cmd == "institutions-import":
        from . import ai, institutions
        if not config.AI_KEY_SET:
            print("Set ANTHROPIC_API_KEY (in .env) first: Claude reads the PDFs.")
            return 1
        print("Reading the BSP participant lists:")
        res = institutions.import_lists(ai.ClaudeLLM(), a.dir)
        print(f"{res['institutions']} institutions -> {institutions.INSTITUTIONS_CSV.name}")
        if res["missing"]:
            print("Missing (download from the official link, keep the file name):")
            for label, url, where in res["missing"]:
                print(f"  {label}: {url}\n    -> {where}")
        print("Next: python -m outagewatch institutions-match")
    elif a.cmd == "institutions-refresh":
        from . import ai, institutions
        if not config.AI_KEY_SET:
            print("Set ANTHROPIC_API_KEY first: Claude reads the PDFs when they change.")
            return 1
        ok, msg = institutions.refresh(ai.ClaudeLLM())
        print(msg)
        try:  # record the outcome for the admin health view (the workflow sets OW_DATABASE_URL)
            from . import db as dbm
            dbm.init_db()
            with dbm.session() as s:
                s.add(dbm.JobLog(job="bsp_lists", ok=ok, note=msg[:2000]))
        except Exception as e:
            print(f"(could not record the outcome in the database: {type(e).__name__})")
        return 0 if ok else 1
    elif a.cmd == "watchdog":
        from datetime import timedelta
        from sqlalchemy import func, select
        from . import db as dbm
        dbm.init_db()
        with dbm.session() as s:
            last = s.scalar(select(func.max(dbm.Run.finished_at)))
        age = (dbm.utcnow() - last) if last else None
        if age is None or age > timedelta(minutes=a.minutes):
            print(f"ALERT: no collector run finished in the last {a.minutes} min (last: {last} UTC). "
                  "Check cron-job.org and the collect workflow.")
            return 1
        print(f"ok: last run finished {int(age.total_seconds() // 60)} min ago")
        return 0
    elif a.cmd == "trial-report":
        from . import db as dbm, trial
        dbm.init_db()
        with dbm.session() as s:
            row = trial.save_report(s, a.day)
            d = json.loads(row.data)
        print(f"trial report {d['day']}: {len(d['alerts_opened'])} opened, {len(d['alerts_ended'])} ended, "
              f"X ${d['spend']['x_day']:.2f}, AI ${d['spend']['ai_day']:.3f}, {len(d['failing'])} failing, "
              f"{len(d['sample_post_ids'])} posts to review")
    elif a.cmd == "replay":
        from . import db as dbm, trial
        dbm.init_db()
        ths = [int(x) for x in a.thresholds.split(",") if x.strip()]
        with dbm.session() as s:
            r = trial.replay(s, a.days, ths, a.ratio)
        print(f"Replay of the last {r['days']} days ({r['reports_counted']} problem reports, ratio x{r['ratio']:g}); "
              "offline, no X or Claude calls.")
        for th, per in r["by_threshold"].items():
            n = sum(len(v) for v in per.values())
            print(f"  {th:>3} reports/hour -> {n} alerts from reports" + (":" if per else ""))
            for name, when in sorted(per.items(), key=lambda kv: -len(kv[1])):
                print(f"        {name}: {len(when)} ({', '.join(when[:6])}{' ...' if len(when) > 6 else ''})")
        print(f"  Not affected by the threshold: {r['unplanned_notices']} unplanned outage notices, "
              f"{r['problem_news']} problem news stories. Alerts actually opened: {r['actual_alerts']}.")
    elif a.cmd == "institutions-match":
        import yaml
        from . import institutions
        table = institutions.load()
        if not table:
            print("No institutions.csv yet: run institutions-import first.")
            return 1
        for e in (yaml.safe_load(config.TARGETS_FILE.read_text(encoding="utf-8")) or {}).get("entities", []):
            cur = e.get("official_name", "")
            ok = institutions.norm_key(cur) in table if cur else False
            if ok:
                print(f"{e['key']:<14} OK   {cur}")
            elif e.get("kind") in ("operator", "rail"):
                print(f"{e['key']:<14} n/a  (operator / rail: not on participant lists)")
            else:
                sugg = institutions.suggest(cur or e["name"], table) or institutions.suggest(
                    (e.get("aliases") or [e["name"]])[0], table)
                print(f"{e['key']:<14} {'BAD ' if cur else 'none'} suggestions: {sugg or '-'}")
    elif a.cmd == "false-alarm":
        from . import ai, detect
        init_db()
        with session() as s:
            inc = detect.mark_false_alarm(s, a.incident_id, a.reason)
            ai.refresh_public_text(s, None)
            print(f"incident {inc.id} marked as a false alarm")
    elif a.cmd == "ai-status":
        from . import ai
        from .db import utcnow
        from .xsearch import budget_windows
        init_db()
        day0, month0 = budget_windows(utcnow())
        with session() as s:
            print(f"AI: {'ON' if ai.enabled() else 'off'} (mode {config.AI_MODE}, key set: {config.AI_KEY_SET})")
            print(f"models: label {config.AI_LABEL_MODEL}, explain {config.AI_EXPLAIN_MODEL}, import {config.AI_IMPORT_MODEL}")
            print(f"spent today ${ai.spent(s, day0):.3f} of ${config.AI_DAILY_BUDGET_USD:.2f}; "
                  f"this month ${ai.spent(s, month0):.3f} of ${config.AI_MONTHLY_BUDGET_USD:.2f}")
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
