"""One collector run: sync targets, poll websites and news feeds, search X, label new items with AI,
update incidents, write the public alert text.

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

from datetime import timedelta

from sqlalchemy import update

from . import advisories, ai, config, detect, news, uptime, xsearch
from .db import Advisory, Check, Entity, Run, Target, XPost, init_db, session, utcnow
from .fetch import Fetcher

log = logging.getLogger(__name__)


def sync_targets(s: Session, path: Path | None = None) -> None:
    """Make the DB match targets.yaml. Removed entries are deactivated, never deleted (history)."""
    data = yaml.safe_load(Path(path or config.TARGETS_FILE).read_text(encoding="utf-8")) or {}
    seen_entities, seen_targets = set(), set()
    from . import institutions
    official = institutions.load()  # BSP participant lists (institutions.csv); empty until imported
    for e in data.get("entities", []):
        ent = s.scalars(select(Entity).where(Entity.key == e["key"])).first()
        if ent is None:
            ent = Entity(key=e["key"])
            s.add(ent)
        ent.name, ent.kind, ent.active = e["name"], e["kind"], True
        ent.aliases = ", ".join(e.get("aliases") or [])
        ent.official_name = e.get("official_name", "")
        # Rail participation is shown only from the official lists, never from targets.yaml guesses.
        row = official.get(institutions.norm_key(ent.official_name)) if ent.official_name else None
        ent.rails = ",".join(row["rails"]) if row else ""
        ent.rails_source = "official" if row else ""
        ent.category = row["category"] if row else ""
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
                tgt.mode = t.get("mode", "links") if kind == "advisory" else t.get("mode", "get")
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
        entity_id=tgt.entity_id, target_id=tgt.id, fingerprint=item.fingerprint, title=title, url=resp.url[:1000],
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
            url=item.url[:1000], outage_related=item.outage_related, planned=item.planned,
            channels=",".join(item.channels), is_baseline=not tgt.baselined,
        ))
        new += 1
    tgt.baselined = True
    return new


def _fetch_all(fetcher: Fetcher, urls: list[str], workers: int = 16, methods: list[str] | None = None) -> list:
    """Different hosts in parallel; each host's URLs in order on one thread, so the Fetcher's
    per-host spacing still holds. DB work stays on the calling thread."""
    by_host: dict[str, list[int]] = defaultdict(list)
    for i, u in enumerate(urls):
        by_host[urlsplit(u).netloc].append(i)
    out: list = [None] * len(urls)

    def work(idxs: list[int]) -> None:
        for i in idxs:
            out[i] = fetcher.get(urls[i], methods[i]) if methods and methods[i] != "GET" else fetcher.get(urls[i])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(work, by_host.values()))
    return out


def run_once(fetcher: Fetcher | None = None, db_url: str | None = None, targets_file: Path | None = None,
             x_client=None, llm=None, news_file: Path | None = None) -> Run:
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
            feeds = news.sync_feeds(s, news_file)
            urls = [t.url for t in targets if t.id not in skip]
            methods = ["HEAD" if t.kind == "uptime" and t.mode == "head" else "GET" for t in targets if t.id not in skip]
            got = _fetch_all(fetcher, urls + [f.url for f in feeds], methods=methods + ["GET"] * len(feeds))  # one polite pass over every host
            fetched, feed_resps = iter(got[: len(urls)]), got[len(urls):]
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
            news_note = _poll_news(s, feeds, feed_resps)
            try:
                x_note = xsearch.run(s, x_client)
            except Exception as e:  # X trouble must never stop uptime monitoring
                log.exception("X pass failed")
                x_note = f"X error: {type(e).__name__}"
            if llm is None and ai.enabled():
                llm = ai.ClaudeLLM()
            ai_note = _guarded("AI labels", lambda: ai.run(s, llm))
            detect.update_incidents(s, run)
            text_note = _guarded("public text", lambda: ai.refresh_public_text(s, llm))
            purged = _purge_old_text(s)
            from . import __version__
            run.note = "; ".join(n for n in (f"v{__version__}", run.note, news_note, x_note, ai_note, text_note, purged) if n)
            run.finished_at = utcnow()
            return run
    finally:
        if own:
            fetcher.close()


def _guarded(what: str, fn) -> str:
    """Optional steps (AI) must never stop uptime monitoring or detection."""
    try:
        return fn() or ""
    except Exception as e:
        log.exception("%s failed", what)
        return f"{what} error: {type(e).__name__}"


def _poll_news(s: Session, feeds: list, resps: list) -> str:
    if not feeds:
        return ""
    rx = news.hint_regex(s)
    new = ok = 0
    for src, resp in zip(feeds, resps):
        state, _ = uptime.classify(resp, "")
        src.last_state, src.last_checked = state, utcnow()
        src.fail_streak = 0 if state in ("up", "slow") else (src.fail_streak or 0) + 1
        if state in ("up", "slow"):
            src.last_ok = src.last_checked
            ok += 1
            new += news.store(s, src, resp, rx)
    return f"news: {ok}/{len(feeds)} feeds, {new} new headlines"


def _purge_old_text(s: Session) -> str:
    """Data minimisation (protocol section 7). After RETENTION_DAYS: blank raw post text, replace the post id with a
    one-way code (an id leads straight back to the person), and drop post ids from old trial reports. Counts stay."""
    import hashlib
    import json
    from sqlalchemy import update as _update
    from .db import AILabel, TrialReport
    cutoff = utcnow() - timedelta(days=config.RETENTION_DAYS)
    n = s.execute(_update(XPost).where(XPost.created_at < cutoff, XPost.text != "").values(text="")).rowcount
    old = [pid for pid, in s.execute(select(XPost.id).where(XPost.created_at < cutoff, XPost.id.not_like("h%")))]
    for pid in old:
        code = "h" + hashlib.sha256(pid.encode()).hexdigest()[:31]
        s.execute(_update(AILabel).where(AILabel.item_kind == "x", AILabel.item_id == pid).values(item_id=code))
        s.execute(_update(XPost).where(XPost.id == pid).values(id=code))
    day_cut = (cutoff + timedelta(hours=8)).strftime("%Y-%m-%d")
    for rep in s.scalars(select(TrialReport).where(TrialReport.day < day_cut)):
        data = json.loads(rep.data or "{}")
        if data.pop("sample_post_ids", None) is not None:
            rep.data = json.dumps(data)
    done = [f"blanked {n} old posts" if n else "", f"coded {len(old)} old post ids" if old else ""]
    return "; ".join(x for x in done if x)
