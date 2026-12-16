"""Turn checks and advisories into incidents.

Rules, per entity:
- suspected: one of its uptime targets has been "down" for DOWN_CONSECUTIVE checks in a row.
- confirmed: suspected AND a new outage-related advisory from the same entity within ADVISORY_WINDOW_H.
- reported: an unplanned outage advisory, but our checks see nothing wrong (the problem may be in the
  app or a payment rail, which a website check cannot see). It expires after ADVISORY_WINDOW_H.
- suspected also: a spike in X complaints (>= X_SPIKE_MIN in the last hour and >= X_SPIKE_RATIO x the
  usual hourly rate over the past 7 days). Complaints alone never make "confirmed".
- confirmed also: a complaint spike plus either the website down or an unplanned advisory
  (two independent signals).
- resolved: no uptime target has been "down" in its last UP_CONSECUTIVE checks.
"blocked", "error" and "skipped" checks never open or close anything.
If most targets fail in the same run, the problem is probably our own connection (Run.self_suspect),
and that run is ignored.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import config
from .db import Advisory, Check, Entity, Incident, Run, Target, XPost, utcnow
from .uptime import FAILING

OPEN = ("suspected", "confirmed", "reported")
RANK = {"reported": 0, "suspected": 1, "confirmed": 2}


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


def complaint_spike(s: Session, entity_id: int | None, now) -> int:
    """Complaints in the last hour if that is a spike, else 0. entity_id None = rail-wide query."""
    cond = XPost.entity_id.is_(None) if entity_id is None else XPost.entity_id == entity_id
    base = select(func.count()).select_from(XPost).where(cond, XPost.kind == "complaint")
    last_hour = s.scalar(base.where(XPost.created_at >= now - timedelta(hours=1)))
    if last_hour < config.X_SPIKE_MIN:
        return 0
    first = s.scalar(select(func.min(XPost.created_at)).where(cond, XPost.kind == "complaint"))
    hours = max(1.0, min(24 * 7, ((now - timedelta(hours=1)) - first).total_seconds() / 3600))
    prior = s.scalar(base.where(XPost.created_at >= now - timedelta(hours=1 + hours),
                                XPost.created_at < now - timedelta(hours=1)))
    usual = prior / hours
    return last_hour if last_hour >= config.X_SPIKE_RATIO * usual else 0


def update_incidents(s: Session, run: Run) -> None:
    if run.self_suspect:
        return
    now = utcnow()
    window = now - timedelta(hours=config.ADVISORY_WINDOW_H)
    n = max(config.DOWN_CONSECUTIVE, config.UP_CONSECUTIVE)

    for ent in s.scalars(select(Entity).where(Entity.active.is_(True))):
        targets = [t for t in ent.targets if t.active and t.kind == "uptime"]
        down_notes, any_recent_down = [], False
        for t in targets:
            checks = recent_checks(s, t.id, n)
            head = checks[: config.DOWN_CONSECUTIVE]
            if len(head) == config.DOWN_CONSECUTIVE and all(c.state in FAILING for c in head):
                down_notes.append(f"{t.label}: {head[0].detail or head[0].state}")
            if any(c.state in FAILING for c in checks[: config.UP_CONSECUTIVE]):
                any_recent_down = True

        advs = list(s.scalars(
            select(Advisory).where(
                Advisory.entity_id == ent.id, Advisory.outage_related.is_(True),
                Advisory.is_baseline.is_(False), Advisory.found_at >= window,
            ).order_by(Advisory.found_at.desc())
        ))
        unplanned = [a for a in advs if not a.planned]
        inc = s.scalars(
            select(Incident).where(Incident.entity_id == ent.id, Incident.status.in_(OPEN))
            .order_by(Incident.opened_at.desc())
        ).first()

        spike = complaint_spike(s, ent.id, now)
        spike_note = f"{spike} complaints on X in the last hour (well above usual)"
        if spike:
            from .xsearch import themes
            texts = list(s.scalars(select(XPost.text).where(
                XPost.entity_id == ent.id, XPost.kind == "complaint",
                XPost.created_at >= now - timedelta(hours=1))))
            about = themes(texts)
            if about:
                spike_note += ", mostly about: " + ", ".join(f"{k} ({n})" for k, n in about)
        if down_notes:
            status = "confirmed" if (advs or spike) else "suspected"
            summary = "Not reachable from the monitor - " + "; ".join(down_notes)
            if advs:
                summary += f' | Advisory: "{advs[0].title}"'
            if spike:
                summary += " | " + spike_note
        elif unplanned and not any_recent_down:
            status = "confirmed" if spike else "reported"  # their advisory + customers' complaints
            summary = f'Advisory: "{unplanned[0].title}"' + (f" | {spike_note}" if spike else "")
        elif spike and not any_recent_down:
            status, summary = "suspected", spike_note
        else:
            status = None

        if status:
            if inc is None:
                s.add(Incident(entity_id=ent.id, status=status, opened_at=now, updated_at=now, summary=summary))
            else:
                if RANK[status] >= RANK.get(inc.status, 0):
                    inc.status = status
                inc.summary, inc.updated_at = summary, now
        elif inc is not None and not any_recent_down:
            inc.status, inc.closed_at, inc.updated_at = "resolved", now, now
