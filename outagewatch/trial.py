"""Accuracy trial: a daily report of what the monitor did, and an offline replay of the alert rules.

- `build_report(s, day)` sums up one Philippine-time day:
  - alerts opened and ended;
  - X and AI spend;
  - the parts that are failing;
  - a sample of labelled posts to review.
  The posts are stored as ids only, so the 30-day text blanking still applies to them. The admin tab looks the text up.
- `replay(s, days, thresholds)` re-runs the problem-report rule (the only rule with a tunable threshold) on
  stored posts, and counts the alerts each threshold would have opened. It runs entirely on stored data
  and never calls X or Claude. Notices and news don't depend on these thresholds, so they're counted once.

Nothing here changes alert rules or cost limits.
"""
from __future__ import annotations

import bisect
import json
import random
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import config
from .db import (AICall, AILabel, Advisory, Check, Entity, Incident, JobLog, NewsItem, NewsSource, Run, Target,
                 TrialReport, XCall, XPost, utcnow)
from .detect import func_str, problem_reports

PHT = timedelta(hours=8)
SAMPLE = 30


def day_bounds(day: str) -> tuple[datetime, datetime]:
    """UTC start/end of a PHT calendar day 'YYYY-MM-DD'."""
    start = datetime.strptime(day, "%Y-%m-%d") - PHT
    return start, start + timedelta(days=1)


def yesterday_pht(now: datetime | None = None) -> str:
    return ((now or utcnow()) + PHT - timedelta(days=1)).strftime("%Y-%m-%d")


def _failures(s: Session, start: datetime, end: datetime) -> list[dict]:
    out = []
    runs = s.scalar(select(func.count()).select_from(Run).where(Run.finished_at >= start, Run.finished_at < end)) or 0
    expected = 24 * 60 // 15
    if runs < expected * 0.8:
        out.append({"part": "collector", "name": "15-min runs", "detail": f"{runs} of about {expected} runs"})
    for f in s.scalars(select(NewsSource).where(NewsSource.active.is_(True), NewsSource.fail_streak > 0)):
        out.append({"part": "news feed", "name": f.name, "detail": f"{f.fail_streak} failed reads in a row ({f.last_state})"})
    x_err = s.scalar(select(func.count()).select_from(XCall).where(
        XCall.ts >= start, XCall.ts < end, XCall.http_status.is_not(None), XCall.http_status != 200)) or 0
    if x_err:
        out.append({"part": "X API", "name": "search", "detail": f"{x_err} failed requests"})
    ai_err = s.scalar(select(func.count()).select_from(AICall).where(
        AICall.ts >= start, AICall.ts < end, AICall.ok.is_(False))) or 0
    if ai_err:
        out.append({"part": "AI", "name": "Claude", "detail": f"{ai_err} failed or rejected calls"})
    job = s.scalars(select(JobLog).where(JobLog.job == "bsp_lists").order_by(JobLog.id.desc())).first()
    if job is not None and not job.ok:
        out.append({"part": "BSP lists", "name": "monthly refresh", "detail": job.note[:200]})
    for t in s.scalars(select(Target).where(Target.active.is_(True), Target.kind == "uptime")):
        states = [c.state for c in s.scalars(select(Check).where(Check.target_id == t.id, Check.ts < end)
                                             .order_by(Check.id.desc()).limit(8))]
        bad = 0
        for st in states:
            if st in ("up", "slow"):
                break
            bad += 1
        if bad >= 2:
            out.append({"part": "website", "name": f"{t.entity.name} · {t.label}",
                        "detail": f"{states[0]} {bad}+ times in a row"})
    return out


def build_report(s: Session, day: str) -> dict:
    start, end = day_bounds(day)
    names = {e.id: e.name for e in s.scalars(select(Entity))}

    def inc_row(i: Incident) -> dict:
        return {"id": i.id, "institution": names.get(i.entity_id, "?"), "status": i.status, "level": i.level,
                "opened": i.opened_at.isoformat() if i.opened_at else "", "ended": i.closed_at.isoformat() if i.closed_at else "",
                "headline": i.public_headline_en or "", "summary": (i.summary or "")[:300]}

    opened = [inc_row(i) for i in s.scalars(select(Incident).where(Incident.opened_at >= start, Incident.opened_at < end))]
    ended = [inc_row(i) for i in s.scalars(select(Incident).where(Incident.closed_at >= start, Incident.closed_at < end))]
    x_cost = s.scalar(select(func.sum(XCall.est_cost)).where(XCall.ts >= start, XCall.ts < end)) or 0.0
    x_posts = s.scalar(select(func.sum(XCall.returned)).where(XCall.ts >= start, XCall.ts < end)) or 0
    ai_cost = s.scalar(select(func.sum(AICall.est_cost)).where(AICall.ts >= start, AICall.ts < end)) or 0.0
    month0 = (start + PHT).replace(day=1) - PHT
    x_month = s.scalar(select(func.sum(XCall.est_cost)).where(XCall.ts >= month0, XCall.ts < end)) or 0.0
    ai_month = s.scalar(select(func.sum(AICall.est_cost)).where(AICall.ts >= month0, AICall.ts < end)) or 0.0

    labelled = list(s.execute(
        select(AILabel.item_id, AILabel.category, AILabel.entity_key)
        .join(XPost, XPost.id == AILabel.item_id)
        .where(AILabel.item_kind == "x", XPost.kind == "complaint", AILabel.created_at >= start, AILabel.created_at < end)
    ).all())
    cats: dict[str, int] = {}
    for _, c, _ in labelled:
        cats[c] = cats.get(c, 0) + 1
    rng = random.Random(day)  # same day -> same sample, so a re-run doesn't change what was reviewed
    sample = [row[0] for row in rng.sample(labelled, min(SAMPLE, len(labelled)))]

    per_query = {k: int(v or 0) for k, v in s.execute(
        select(XCall.query_key, func.sum(XCall.returned)).where(XCall.ts >= start, XCall.ts < end)
        .group_by(XCall.query_key)).all()}
    return {
        "day": day,
        "alerts_opened": opened,
        "alerts_ended": ended,
        "spend": {"x_day": round(x_cost, 4), "ai_day": round(ai_cost, 4), "x_month": round(x_month, 4),
                  "ai_month": round(ai_month, 4),
                  "x_limits": [config.X_DAILY_BUDGET_USD, config.X_MONTHLY_BUDGET_USD],
                  "ai_limits": [config.AI_DAILY_BUDGET_USD, config.AI_MONTHLY_BUDGET_USD]},
        "x_posts": int(x_posts), "x_posts_per_search": per_query,
        "labels": cats,
        "failing": _failures(s, start, end),
        "sample_post_ids": sample,
        "news_alerting": [{"title": n.title, "url": n.url} for n, in s.execute(
            select(NewsItem).join(AILabel, AILabel.item_id == func_str(NewsItem.id))
            .where(AILabel.item_kind == "news", AILabel.category == "service_problem",
                   NewsItem.found_at >= start, NewsItem.found_at < end, NewsItem.is_baseline.is_(False))).all()],
        "generated_at": utcnow().isoformat(),
    }


def save_report(s: Session, day: str | None = None) -> TrialReport:
    day = day or yesterday_pht()
    data = build_report(s, day)
    row = s.scalars(select(TrialReport).where(TrialReport.day == day)).first()
    if row is None:
        row = TrialReport(day=day)
        s.add(row)
    row.created_at, row.data = utcnow(), json.dumps(data, default=str)
    s.flush()
    return row


def _spike(times: list, now: datetime, minimum: int, ratio: float) -> int:
    """complaint_spike's rule on a sorted list of report times, with a chosen minimum."""
    hi = bisect.bisect_right(times, now)
    past = times[:hi]
    last_hour = hi - bisect.bisect_left(past, now - timedelta(hours=1))
    if last_hour < minimum or not past:
        return 0
    hours = max(1.0, min(24 * 7, ((now - timedelta(hours=1)) - past[0]).total_seconds() / 3600))
    prior = bisect.bisect_left(past, now - timedelta(hours=1)) - bisect.bisect_left(past, now - timedelta(hours=1 + hours))
    return last_hour if last_hour >= ratio * (prior / hours) else 0


def replay(s: Session, days: int = 14, thresholds=(6, 8, 10), ratio: float | None = None,
           step_min: int = 15, end: datetime | None = None) -> dict:
    """Alerts the problem-report rule would have opened per threshold over the last `days` days."""
    end = end or utcnow()
    start = end - timedelta(days=days)
    ratio = config.X_SPIKE_RATIO if ratio is None else ratio
    reports = problem_reports(s, end, days=days + 7)
    names = {e.id: e.name for e in s.scalars(select(Entity))}
    times = {eid: sorted(t for t, _, _ in rows) for eid, rows in reports.items()}
    steps = int((end - start).total_seconds() // (step_min * 60))
    result = {}
    for th in thresholds:
        hold = min(config.X_SPIKE_HOLD, th)
        per: dict[str, list[str]] = {}
        for eid, ts in times.items():
            open_, opened_at = False, []
            for k in range(steps + 1):
                now = start + timedelta(minutes=step_min * k)
                spike = _spike(ts, now, th, ratio)
                if not open_ and spike:
                    open_ = True
                    opened_at.append((now + PHT).strftime("%b %d %I:%M %p"))
                elif open_ and not spike:
                    last_hour = bisect.bisect_right(ts, now) - bisect.bisect_left(ts, now - timedelta(hours=1))
                    if last_hour < hold:
                        open_ = False
            if opened_at:
                per[names.get(eid, str(eid))] = opened_at
        result[th] = per
    advisories = s.scalar(select(func.count()).select_from(Advisory).where(
        Advisory.found_at >= start, Advisory.outage_related.is_(True), Advisory.is_baseline.is_(False),
        Advisory.planned.is_(False))) or 0
    news = s.scalar(select(func.count()).select_from(NewsItem).join(
        AILabel, AILabel.item_id == func_str(NewsItem.id)).where(
        AILabel.item_kind == "news", AILabel.category == "service_problem", NewsItem.found_at >= start,
        NewsItem.is_baseline.is_(False))) or 0
    actual = s.scalar(select(func.count()).select_from(Incident).where(Incident.opened_at >= start)) or 0
    return {"days": days, "ratio": ratio, "by_threshold": result, "unplanned_notices": advisories,
            "problem_news": news, "actual_alerts": actual,
            "reports_counted": sum(len(v) for v in times.values())}
