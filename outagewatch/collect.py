"""One collector run: sync targets, poll everything once, update incidents.

Designed to be started by an external scheduler (GitHub Actions cron, Windows Task Scheduler)
rather than staying resident, so it fits free hosting.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import advisories, config, detect, uptime, xsearch
from .db import Advisory, Check, Entity, Run, Target, init_db, session, utcnow
from .fetch import Fetcher

log = logging.getLogger(__name__)


def sync_targets(s: Session, path: Path | None = None) -> None:
    """Make the DB match targets.yaml. Removed entries are deactivated, never deleted (history)."""
    data = yaml.safe_load(Path(path or config.TARGETS_FILE).read_text(encoding="utf-8")) or {}
    seen_entities, seen_targets = set(), set()
    for e in data.get("entities", []):
        ent = s.scalars(select(Entity).where(Entity.key == e["key"])).first()
        if ent is None:
            ent = Entity(key=e["key"])
            s.add(ent)
        ent.name, ent.kind, ent.rails, ent.active = e["name"], e["kind"], e.get("rails", ""), True
        handle = (e.get("x") or "").lstrip("@")
        if handle.lower() != (ent.x_handle or "").lower():
            ent.x_handle, ent.x_user_id = handle, ""  # handle changed: look the ID up again
        s.flush()
        seen_entities.add(ent.id)
        for kind in ("uptime", "advisory"):
            for t in e.get(kind) or []:
                tgt = s.scalars(select(Target).where(
                    Target.entity_id == ent.id, Target.kind == kind, Target.url == t["url"])).first()
                if tgt is None:
                    tgt = Target(entity_id=ent.id, kind=kind, url=t["url"], label=t["label"])
                    s.add(tgt)
                tgt.label, tgt.active = t["label"], True
                tgt.ph_only = bool(t.get("ph_only", False))
                tgt.mode = t.get("mode", "links") if kind == "advisory" else "links"
                s.flush()
                seen_targets.add(tgt.id)
    for ent in s.scalars(select(Entity)):
        ent.active = ent.id in seen_entities
    for tgt in s.scalars(select(Target)):
        tgt.active = tgt.id in seen_targets


def _poll_maintenance_page(s: Session, tgt: Target, resp) -> int:
    """New text lines on a maintenance-schedule page become ONE scheduled-maintenance advisory per run.
    The first read only records what's there (baseline)."""
    lines = advisories.text_lines(resp.text)
    known = set(filter(None, (tgt.snapshot or "").split(",")))
    hashes = [advisories.line_hash(l) for l in lines]
    new_lines = [l for l, h in zip(lines, hashes) if h not in known]
    tgt.snapshot = ",".join(hashes)  # what the page says now
    if not tgt.baselined:
        tgt.baselined = True
        return 0
    if not new_lines:
        return 0
    title = "Maintenance schedule updated: " + " | ".join(new_lines)[:460]
    item = advisories.Item(title, resp.url)
    s.add(Advisory(
        entity_id=tgt.entity_id, target_id=tgt.id, fingerprint=item.fingerprint, title=title, url=resp.url,
        outage_related=True, planned=True, channels=",".join(item.channels), is_baseline=False,
    ))
    return 1


def _poll_advisory(s: Session, tgt: Target, resp) -> int:
    if tgt.mode == "maintenance":
        return _poll_maintenance_page(s, tgt, resp)
    new = 0
    for item in advisories.extract(resp.text, resp.url, resp.content_type):
        if s.scalars(select(Advisory.id).where(Advisory.fingerprint == item.fingerprint)).first():
            continue
        s.add(Advisory(
            entity_id=tgt.entity_id, target_id=tgt.id, fingerprint=item.fingerprint, title=item.title,
            url=item.url, outage_related=item.outage_related, planned=item.planned,
            channels=",".join(item.channels), is_baseline=not tgt.baselined,
        ))
        new += 1
    tgt.baselined = True
    return new


def _fetch_all(fetcher: Fetcher, urls: list[str], workers: int = 16) -> list:
    """Different hosts in parallel; each host's URLs in order on one thread, so the Fetcher's
    per-host spacing still holds. DB work stays on the calling thread."""
    by_host: dict[str, list[int]] = defaultdict(list)
    for i, u in enumerate(urls):
        by_host[urlsplit(u).netloc].append(i)
    out: list = [None] * len(urls)

    def work(idxs: list[int]) -> None:
        for i in idxs:
            out[i] = fetcher.get(urls[i])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(work, by_host.values()))
    return out


def run_once(fetcher: Fetcher | None = None, db_url: str | None = None, targets_file: Path | None = None,
             x_client=None) -> Run:
    init_db(db_url)
    own = fetcher is None
    fetcher = fetcher or Fetcher()
    try:
        with session(db_url) as s:
            sync_targets(s, targets_file)
            run = Run(started_at=utcnow(), source=config.SOURCE)
            s.add(run)
            s.flush()
            uptime_states = []
            targets = list(s.scalars(select(Target).where(Target.active.is_(True), Target.kind.in_(("uptime", "advisory"))).order_by(Target.kind.desc(), Target.id)))
            skip = {t.id for t in targets if t.ph_only and config.IN_CLOUD}  # not even fetched
            fetched = iter(_fetch_all(fetcher, [t.url for t in targets if t.id not in skip]))
            for tgt in targets:
                if tgt.id in skip:
                    s.add(Check(target_id=tgt.id, run_id=run.id, ts=utcnow(), state="skipped",
                                detail="checked from the Philippines only (drops overseas server traffic)"))
                    run.checks += 1
                    continue
                resp = next(fetched)
                state, detail = uptime.classify(resp, tgt.url if tgt.kind == "uptime" else "")
                if tgt.kind == "uptime":
                    uptime_states.append(state)
                elif state in ("up", "slow"):
                    detail = f"{_poll_advisory(s, tgt, resp)} new items"
                s.add(Check(target_id=tgt.id, run_id=run.id, ts=utcnow(), state=state,
                            http_status=resp.status, latency_ms=resp.latency_ms, detail=detail))
                run.checks += 1
                run.failures += state not in ("up", "slow")
            s.flush()
            detect.mark_self_suspect(run, uptime_states)
            try:
                x_note = xsearch.run(s, x_client)
            except Exception as e:  # X trouble must never stop uptime monitoring
                log.exception("X pass failed")
                x_note = f"X error: {type(e).__name__}"
            run.note = "; ".join(n for n in (run.note, x_note) if n)
            detect.update_incidents(s, run)
            run.finished_at = utcnow()
            return run
    finally:
        if own:
            fetcher.close()
