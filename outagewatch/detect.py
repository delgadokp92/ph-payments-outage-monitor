"""Turn checks, advisories, news and social-media reports into incidents.

Rules, per entity. Fixed and auditable on purpose: the AI only labels items (ai.py), it never opens or
closes an alert.
- Problem reports: complaint posts on X. When the AI has labelled a post, it counts only if the label is
  "service_problem", and it counts for the institution the AI named (rail-wide posts count for the
  `rails` entity). Posts the AI hasn't labelled yet count for their search's institution, as before.
- spike: >= X_SPIKE_MIN reports in the last hour and >= X_SPIKE_RATIO x the usual hourly rate (7 days).
- suspected: a spike on its own.
- Website checks are supporting evidence only (owner's decision, 2026-12-17): a site "down" DOWN_CONSECUTIVE
  times in a row never opens an alert by itself. It runs from overseas servers that many PH sites refuse, and a
  homepage says little about apps and transfers. With another signal it makes the alert "confirmed".
- reported: an unplanned outage advisory (website or official X account), or a news story the AI labelled
  as a service problem, while our checks see nothing wrong. Expires after ADVISORY_WINDOW_H.
- confirmed: two independent signals: down + (advisory or news or spike), or (advisory or news) + spike.
- resolved: no live signal left (a failing website alone doesn't keep an alert open).

Lifecycle (so the public never sees stale alerts as current):
- An alert stays open only while a signal is live. Notices and news count for ADVISORY_WINDOW_H (6 h)
  after we first saw them; reports while the last hour still has >= X_SPIKE_HOLD of them (lower than
  the opening threshold, so it doesn't flicker); a website while its checks fail.
- A newer "restored / resolved / back to normal" notice from the institution, or a news story the AI
  labels "restored", closes it early (unless the website is still down or reports are still spiking).
- Closed alerts show on the front page as "recently resolved" for RECENT_RESOLVED_H, then only in History.
  Every alert carries `last_signal` (when we last saw evidence) and, once closed, `resolved_reason`.
- false_alarm: set by hand (`python -m outagewatch false-alarm`), with a public reason.
"blocked", "error" and "skipped" checks never open or close anything.
If most targets fail in the same run, the problem is probably our own connection (Run.self_suspect),
and that run is ignored.

Each open incident also gets a public `level` (protocol.LEVELS) and its `evidence` as JSON, which ai.py
turns into the public text.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import timedelta

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from . import config
from .db import AILabel, Advisory, Check, Entity, Incident, NewsItem, NewsSource, Run, XPost, utcnow
from .uptime import FAILING

RESTORED_RE = re.compile(r"\b(restored|resolved|back to normal|fully operational|now (available|accessible)|"
                         r"up and running|balik na|naayos na|maayos na)\b", re.I)
OPEN = ("suspected", "confirmed", "reported")
CLOSED = ("resolved", "false_alarm")
RANK = {"reported": 0, "suspected": 1, "confirmed": 2}
# advisories.CHANNELS names -> ai.CHANNELS names
_ADV_CHANNEL = {"online banking": "online_banking", "bills pay": "bills", "qrph": "qrph"}


def recent_checks(s: Session, target_id: int, n: int) -> list[Check]:
    q = (
        select(Check).join(Run, Run.id == Check.run_id)
        .where(Check.target_id == target_id, Run.self_suspect.is_(False))
        .order_by(Check.ts.desc(), Check.id.desc()).limit(n)
    )
    return list(s.scalars(q))


def mark_self_suspect(run: Run, states: list[str]) -> None:
    judged = [x for x in states if x in ("up", "slow", "down")]
    down = sum(1 for x in judged if x in FAILING)
    if len(judged) >= 4 and down * 100 / len(judged) > config.SELF_FAIL_PCT:
        run.self_suspect = True
        run.note = f"{down}/{len(judged)} targets failed at once: probably the monitor's own network"


def problem_reports(s: Session, now, days: int = 7) -> dict:
    """entity_id -> [(created_at, channels csv, symptoms csv)] for complaint posts that count (see top)."""
    since = now - timedelta(hours=1, days=days)
    rows = s.execute(
        select(XPost.entity_id, XPost.created_at, AILabel.category, AILabel.entity_key, AILabel.channels,
               AILabel.symptoms)
        .outerjoin(AILabel, and_(AILabel.item_kind == "x", AILabel.item_id == XPost.id))
        .where(XPost.kind == "complaint", XPost.created_at >= since)
    ).all()
    keys = {e.key: e.id for e in s.scalars(select(Entity))}
    out: dict = defaultdict(list)
    for ent_id, created, category, ent_key, channels, symptoms in rows:
        if category is not None:
            if category != "service_problem":
                continue
            ent_id = keys.get(ent_key or "", ent_id)
        out[ent_id].append((created, channels or "", symptoms or ""))
    return out


def usual_rate(times: list, now) -> float:
    """Usual problem reports per hour before the last hour (up to 7 days of history)."""
    times = sorted(times)
    if not times:
        return 0.0
    hours = max(1.0, min(24 * 7, ((now - timedelta(hours=1)) - times[0]).total_seconds() / 3600))
    prior = sum(1 for t in times if now - timedelta(hours=1 + hours) <= t < now - timedelta(hours=1))
    return prior / hours


def alert_threshold(times: list, now) -> int:
    """Reports in one hour needed for an alert: X_SPIKE_MIN, or X_SPIKE_RATIO x the usual rate if higher."""
    import math
    return max(config.X_SPIKE_MIN, math.ceil(config.X_SPIKE_RATIO * usual_rate(times, now) - 1e-9))


def complaint_spike(s: Session, entity_id: int | None, now, reports: dict | None = None) -> int:
    """Reports in the last hour if that is a spike, else 0."""
    times = sorted(t for t, _, _ in (reports if reports is not None else problem_reports(s, now)).get(entity_id, []))
    last_hour = sum(1 for t in times if t >= now - timedelta(hours=1))
    if last_hour < config.X_SPIKE_MIN:
        return 0
    return last_hour if last_hour >= config.X_SPIKE_RATIO * usual_rate(times, now) else 0


def _news_for(s: Session, ent: Entity, since, category: str = "service_problem") -> list[dict]:
    rows = s.execute(
        select(NewsItem, NewsSource.name)
        .join(AILabel, and_(AILabel.item_kind == "news", AILabel.item_id == func_str(NewsItem.id)))
        .join(NewsSource, NewsSource.key == NewsItem.source_key)
        .where(AILabel.category == category, AILabel.entity_key == ent.key,
               NewsItem.is_baseline.is_(False), NewsItem.found_at >= since)
        .order_by(NewsItem.found_at.desc())
    ).all()
    return [{"title": n.title, "url": n.url, "source": src, "found_at": n.found_at.isoformat()} for n, src in rows]


def _as_dt(v):
    from datetime import datetime
    try:
        return v if isinstance(v, datetime) else datetime.fromisoformat(str(v))
    except ValueError:
        return None


def func_str(col):
    from sqlalchemy import String, cast
    return cast(col, String)


def _x_search_urls(s: Session) -> dict[str, str]:
    try:
        from . import xsearch
        return {q.entity_key: xsearch.web_search_url(q.text) for q in xsearch.load_queries(s)
                if q.kind == "complaint" and q.entity_key}
    except Exception:  # no x_queries.yaml (tests) or a bad file: links are optional
        return {}


def level_for(down: list, unplanned: list, planned: list, news: list, spike: int) -> str:
    if unplanned:
        return "confirmed_official"
    if news:
        return "in_news"
    if spike:
        return "user_reports"
    if planned and not down:
        return "maintenance"
    if down:
        return "maintenance" if planned else "site_unreachable"
    return "maintenance" if planned else "user_reports"


def update_incidents(s: Session, run: Run) -> None:
    if run.self_suspect:
        return
    now = utcnow()
    window = now - timedelta(hours=config.ADVISORY_WINDOW_H)
    n = max(config.DOWN_CONSECUTIVE, config.UP_CONSECUTIVE)
    reports = problem_reports(s, now)
    searches = _x_search_urls(s)

    for ent in s.scalars(select(Entity).where(Entity.active.is_(True))):
        targets = [t for t in ent.targets if t.active and t.kind == "uptime"]
        down_notes = []
        for t in targets:
            checks = recent_checks(s, t.id, n)
            head = checks[: config.DOWN_CONSECUTIVE]
            if len(head) == config.DOWN_CONSECUTIVE and all(c.state in FAILING for c in head):
                down_notes.append(f"{t.label}: {head[0].detail or head[0].state}")

        advs = list(s.scalars(
            select(Advisory).where(
                Advisory.entity_id == ent.id, Advisory.outage_related.is_(True),
                Advisory.is_baseline.is_(False), Advisory.found_at >= window,
            ).order_by(Advisory.found_at.desc())
        ))
        restored_advs = [a for a in advs if RESTORED_RE.search(a.title)]
        advs = [a for a in advs if a not in restored_advs]
        unplanned = [a for a in advs if not a.planned]
        planned = [a for a in advs if a.planned]
        news = _news_for(s, ent, window)
        restored_times = [a.found_at for a in restored_advs] + [
            pd for pd in (_as_dt(n["found_at"]) for n in _news_for(s, ent, window, "restored")) if pd]
        inc = s.scalars(
            select(Incident).where(Incident.entity_id == ent.id, Incident.status.in_(OPEN))
            .order_by(Incident.opened_at.desc())
        ).first()

        spike = complaint_spike(s, ent.id, now, reports)
        mine = reports.get(ent.id, [])
        last_hour = sum(1 for r in mine if r[0] >= now - timedelta(hours=1))
        if not spike and inc is not None and last_hour >= config.X_SPIKE_HOLD and RANK.get(inc.status) is not None \
                and (inc.level == "user_reports" or json.loads(inc.evidence or "{}").get("spike")):
            spike = last_hour  # hysteresis: an open reports alert stays open while reports are still elevated
        # The institution (or news) says it's fixed, after the latest problem notice: close, unless the
        # website is still down or reports are still spiking.
        problem_times = [a.found_at for a in unplanned] + [t for t in (_as_dt(n["found_at"]) for n in news) if t]
        restored_at = max(restored_times) if restored_times else None
        if restored_at and (not problem_times or restored_at >= max(problem_times)) and not down_notes \
                and not complaint_spike(s, ent.id, now, reports):
            unplanned, news, spike = [], [], 0
        day = [r for r in mine if r[0] >= now - timedelta(hours=24)]
        spike_note = f"{spike} problem reports on X in the last hour (well above usual)"
        news_note = f'News: "{news[0]["title"]}" ({news[0]["source"]})' if news else ""
        if down_notes and (advs or news or spike):
            status = "confirmed"
            summary = "Not reachable from the monitor - " + "; ".join(down_notes)
            if advs:
                summary += f' | Advisory: "{advs[0].title}"'
            if news:
                summary += " | " + news_note
            if spike:
                summary += " | " + spike_note
        elif unplanned or news:
            status = "confirmed" if spike else "reported"
            parts = ([f'Advisory: "{unplanned[0].title}"'] if unplanned else []) + ([news_note] if news else [])
            summary = " | ".join(parts + ([spike_note] if spike else []))
        elif spike:
            status, summary = "suspected", spike_note
        else:
            status = None

        if status and inc is None and not (down_notes or unplanned or news):
            # Reports alone right after a false alarm for this institution: same signal we already judged
            # wrong. Stay quiet for FALSE_ALARM_QUIET_H unless a stronger signal appears.
            fa = s.scalars(select(Incident).where(
                Incident.entity_id == ent.id, Incident.status == "false_alarm",
                Incident.closed_at >= now - timedelta(hours=config.FALSE_ALARM_QUIET_H))).first()
            if fa is not None:
                status = None
        if status:
            level = level_for(down_notes, unplanned, planned, news, spike)
            channels = Counter(c for _, ch, _ in day for c in ch.split(",") if c)
            for a in advs:
                channels.update(_ADV_CHANNEL.get(c, c) for c in (a.channels or "").split(",") if c)
            ev = {
                "down": down_notes,
                "advisories": [{"title": a.title, "url": a.url, "planned": a.planned,
                                "via": "official X account" if a.target_id is None else "official website"}
                               for a in advs[:5]],
                "news": news[:5],
                "reports_1h": sum(1 for r in mine if r[0] >= now - timedelta(hours=1)),
                "reports_24h": len(day),
                "spike": bool(spike),
                "channels": dict(channels.most_common(5)),
                "symptoms": dict(Counter(x for _, _, sy in day for x in sy.split(",") if x).most_common(5)),
                "x_search": searches.get(ent.key, ""),
                "last_signal": max([now] if (down_notes or spike) else
                                   [a.found_at for a in advs] + [t for t in (_as_dt(n["found_at"]) for n in news) if t]
                                   or [now]).isoformat(),
            }
            key = json.dumps({"status": status, "level": level, "down": down_notes,
                              "adv": [a["url"] for a in ev["advisories"]], "news": [x["url"] for x in news[:5]],
                              "reports": ev["reports_1h"] // 5}, sort_keys=True)
            if inc is None:
                inc = Incident(entity_id=ent.id, status=status, opened_at=now, updated_at=now, summary=summary)
                s.add(inc)
            elif RANK[status] >= RANK.get(inc.status, 0):
                inc.status = status
            inc.summary, inc.updated_at, inc.level = summary, now, level
            inc.evidence = json.dumps(ev, default=str)
            inc.evidence_hash = hashlib.sha256(key.encode()).hexdigest()
        elif inc is not None:  # a failing website alone no longer keeps an alert open
            ev = json.loads(inc.evidence or "{}")
            if restored_at:
                ev["resolved_reason"] = "restored_notice"
            elif ev.get("down") and not (ev.get("advisories") or ev.get("news") or ev.get("spike")):
                ev["resolved_reason"] = "website_back"
            elif ev.get("spike") and not (ev.get("advisories") or ev.get("news")):
                ev["resolved_reason"] = "reports_normal"
            else:
                ev["resolved_reason"] = "no_new_signal"
            inc.evidence = json.dumps(ev, default=str)
            inc.status, inc.closed_at, inc.updated_at, inc.level = "resolved", now, now, "resolved"
            inc.evidence_hash = hashlib.sha256(f"resolved:{ev['resolved_reason']}".encode()).hexdigest()
    s.flush()


def mark_false_alarm(s: Session, incident_id: int, reason: str) -> Incident:
    inc = s.get(Incident, incident_id)
    if inc is None:
        raise ValueError(f"no incident {incident_id}")
    now = utcnow()
    inc.status, inc.level, inc.correction = "false_alarm", "false_alarm", reason.strip()
    inc.closed_at = inc.closed_at or now
    inc.updated_at = now
    inc.evidence_hash = hashlib.sha256(f"false_alarm:{reason}".encode()).hexdigest()
    return inc
