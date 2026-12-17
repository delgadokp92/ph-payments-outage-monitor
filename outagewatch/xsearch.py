"""X (Twitter) recent search, wrapped in cost guards.

Guards, in the order they apply:
- off unless OW_X_MODE=live and a bearer token is set; only queries with `enabled: true` run
- at most one X pass per OW_X_EVERY_MIN
- before each request, its worst case (max_results x price + per-request price) must fit in what is left
  of the daily and monthly budget (PH calendar day and month), using our own ledger (x_call)
- one page per query per pass (no pagination), max_results 10 by default
- no backfill: a query's first request starts from "now minus one interval"; after that since_id, or
  (if it has never matched a post) the time it last ran, at most MAX_LOOKBACK ago
- no expansions or user fields (user objects are billed separately)
- a query that hits the cap in most of its recent calls is suspended as too broad, unless the AI labelled most
  of its recent posts as real service problems: then it's an outage, the moment the search matters most
- any HTTP error (401/402/403/429/5xx) stops X for this pass; never retried
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import yaml
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from . import advisories, config
from .db import Advisory, Entity, XCall, XPost, XQuery, utcnow

log = logging.getLogger(__name__)
SEARCH_URL = "https://api.x.com/2/tweets/search/recent"
USERS_URL = "https://api.x.com/2/users/by"
MAX_QUERY_LEN = 512  # X's limit for recent search on self-serve access; check the console if it changes
PHT = timedelta(hours=8)
MAX_LOOKBACK = timedelta(hours=24)  # X recent search allows 7 days; we never look back further than this

# What complaints are about, counted across posts (aggregate context, never individual posts).
THEMES = {
    "login / access": re.compile(r"log ?in|sign ?in|makapasok|ma-?access|otp|locked", re.I),
    "money pending / deducted": re.compile(r"pending|deduct|nawala|refund|revers|hindi (pumasok|dumating)|not (received|credited)", re.I),
    "slow / loading": re.compile(r"slow|bagal|tagal|lag\b|loading|stuck|hang", re.I),
    "down / error": re.compile(r"\bdown\b|error|offline|not working|ayaw gumana|maintenance", re.I),
    "InstaPay": re.compile(r"insta\s?pay", re.I),
    "PESONet": re.compile(r"peso\s?net", re.I),
    "QR Ph / QR": re.compile(r"\bqr\b", re.I),
    "transfers / send money": re.compile(r"transfer|send money|padala", re.I),
    "app": re.compile(r"\bapp\b", re.I),
    "cards / ATM": re.compile(r"\bcard|\batm\b", re.I),
}


def themes(texts: list[str], top: int = 3) -> list[tuple[str, int]]:
    counts = {k: sum(1 for t in texts if rx.search(t)) for k, rx in THEMES.items()}
    return sorted(((k, n) for k, n in counts.items() if n), key=lambda kv: -kv[1])[:top]


def web_search_url(query: str) -> str:
    """Link to the same search on x.com (Latest tab). x.com spells some operators differently."""
    from urllib.parse import quote
    q = (query.replace("-is:retweet", "-filter:retweets").replace("-is:reply", "-filter:replies")
         .replace("-has:links", "-filter:links"))
    return f"https://x.com/search?q={quote(q)}&f=live"


@dataclass
class Query:
    key: str
    kind: str  # official | complaint
    text: str
    enabled: bool
    entity_key: str | None = None
    handles: dict[str, str] | None = None  # official: lower(handle) -> entity key


def load_queries(s: Session, path: Path | None = None) -> list[Query]:
    data = yaml.safe_load(Path(path or config.X_QUERIES_FILE).read_text(encoding="utf-8")) or {}
    fail, noise = " ".join(data.get("fail", "").split()), data.get("noise", "")
    out = []
    handles = {e.x_handle.lower(): e.key for e in s.scalars(select(Entity).where(Entity.active.is_(True)))
               if e.x_handle}
    if handles:
        names = sorted(handles)
        chunk: list[str] = []
        chunks = []
        for h in names:  # split into several from: queries if one would be too long
            trial = chunk + [h]
            if len(_official(trial)) > MAX_QUERY_LEN and chunk:
                chunks.append(chunk)
                trial = [h]
            chunk = trial
        chunks.append(chunk)
        for i, c in enumerate(chunks):
            out.append(Query(f"official{i + 1 if len(chunks) > 1 else ''}", "official", _official(c),
                             bool((data.get("official") or {}).get("enabled")), handles=handles))
    for q in data.get("queries") or []:
        text = " ".join(q["query"].replace("{FAIL}", fail).replace("{NOISE}", noise).split())
        out.append(Query(q["key"], "complaint", text, bool(q.get("enabled")), q.get("entity")))
    return out


def _official(handles: list[str]) -> str:
    return "(" + " OR ".join(f"from:{h}" for h in handles) + ") -is:retweet -is:reply"


def _worst(n: int = 1) -> float:
    return n * (config.X_MAX_RESULTS * config.X_COST_PER_POST + config.X_COST_PER_REQUEST)


def plan(queries: list[Query]) -> str:
    """Human-readable cost plan. Never calls X."""
    runs_per_day = 24 * 60 / max(config.X_EVERY_MIN, 1)
    on = [q for q in queries if q.enabled]
    lines = [f"X mode: {config.X_MODE} | token set: {bool(config.X_BEARER_TOKEN)} | every {config.X_EVERY_MIN} min "
             f"| max_results {config.X_MAX_RESULTS} | ${config.X_COST_PER_POST}/post + ${config.X_COST_PER_REQUEST}/request",
             ""]
    for q in queries:
        flag = "ON " if q.enabled else "off"
        warn = "  <-- TOO LONG" if len(q.text) > MAX_QUERY_LEN else ""
        lines.append(f"[{flag}] {q.key} ({q.kind}, {len(q.text)} chars){warn}\n      {q.text}")
    worst_day = _worst(len(on)) * runs_per_day
    lines += ["",
              f"Enabled queries: {len(on)}. Worst case if every request came back full: "
              f"${worst_day:.2f}/day, ${worst_day * 30:.2f}/month.",
              f"Hard limits actually applied: ${config.X_DAILY_BUDGET_USD:.2f}/day, "
              f"${config.X_MONTHLY_BUDGET_USD:.2f}/month (X pauses when reached)."]
    return "\n".join(lines)


def spent(s: Session, since_utc: datetime) -> float:
    return float(s.scalar(select(func.coalesce(func.sum(XCall.est_cost), 0.0)).where(XCall.ts >= since_utc)))


def budget_windows(now_utc: datetime) -> tuple[datetime, datetime]:
    local = now_utc + PHT
    day = local.replace(hour=0, minute=0, second=0, microsecond=0) - PHT
    month = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0) - PHT
    return day, month


def _parse_time(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00")).replace(tzinfo=None)


def run(s: Session, client: httpx.Client | None = None, path: Path | None = None) -> str:
    """One X pass. Returns a one-line summary for the collector log."""
    if config.X_MODE != "live":
        return "X off"
    if not config.X_BEARER_TOKEN:
        return "X off: OW_X_BEARER_TOKEN not set"
    now = utcnow()
    last = s.scalar(select(func.max(XQuery.last_run)))
    # Runs arrive every 13-16 min (cron-job.org + GitHub queueing), so allow 3 min of jitter: still at most one
    # pass per scheduled run, but a run 14 min after the last one no longer skips X (that halved coverage).
    gap = max(config.X_EVERY_MIN - 3, config.X_EVERY_MIN / 2)  # 15 -> 12 min; 0 -> no limit (tests)
    if gap > 0 and last and now - last < timedelta(minutes=gap):
        return "X skipped: ran recently"

    queries = [q for q in load_queries(s, path) if q.enabled]
    entities = {e.key: e.id for e in s.scalars(select(Entity))}
    own = client is None
    client = client or httpx.Client(timeout=20, headers={"User-Agent": config.USER_AGENT})
    day0, month0 = budget_windows(now)
    calls = posts = 0
    try:
        if any(q.kind == "official" for q in queries):
            note = _resolve_user_ids(s, client, day0, month0)
            if note:
                return note
        by_user_id = {e.x_user_id: e.id for e in s.scalars(select(Entity)) if e.x_user_id}
        for q in queries:
            st = s.get(XQuery, q.key) or XQuery(key=q.key)
            s.add(st)
            if st.suspended:
                continue
            if len(q.text) > MAX_QUERY_LEN:
                st.suspended, st.suspended_reason = True, f"query is {len(q.text)} chars (limit {MAX_QUERY_LEN})"
                continue
            if spent(s, day0) + _worst() > config.X_DAILY_BUDGET_USD:
                s.add(XCall(query_key=q.key, note="skipped: daily budget reached"))
                return f"X paused: daily budget ${config.X_DAILY_BUDGET_USD:.2f} reached"
            if spent(s, month0) + _worst() > config.X_MONTHLY_BUDGET_USD:
                s.add(XCall(query_key=q.key, note="skipped: monthly budget reached"))
                return f"X paused: monthly budget ${config.X_MONTHLY_BUDGET_USD:.2f} reached"

            params = {"query": q.text, "max_results": config.X_MAX_RESULTS,
                      "tweet.fields": "created_at,author_id,lang"}
            if st.since_id:
                params["since_id"] = st.since_id
            else:
                # No post seen yet, so no since_id. Cover the time since THIS query last ran (runs can be
                # hours apart); only a query's very first request is limited to one interval (no backfill).
                # Capped at MAX_LOOKBACK; cost stays bounded by max_results and the budgets.
                since = st.last_run or (now - timedelta(minutes=max(config.X_EVERY_MIN, 1)))
                since = max(since, now - MAX_LOOKBACK)
                params["start_time"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
            try:
                r = client.get(SEARCH_URL, params=params,
                               headers={"Authorization": f"Bearer {config.X_BEARER_TOKEN}"})
            except httpx.HTTPError as e:
                s.add(XCall(query_key=q.key, note=f"network error: {e}"[:300]))
                return "X stopped: network error"
            st.last_run = now
            calls += 1
            if r.status_code != 200:
                # A failed request may still be billed per request; record it, stop, never retry.
                s.add(XCall(query_key=q.key, http_status=r.status_code, est_cost=config.X_COST_PER_REQUEST,
                            note=r.text[:300]))
                return f"X stopped: HTTP {r.status_code} on {q.key}"
            body = r.json()
            data = body.get("data") or []
            capped = len(data) >= config.X_MAX_RESULTS
            s.add(XCall(query_key=q.key, http_status=200, returned=len(data), capped=capped,
                        est_cost=len(data) * config.X_COST_PER_POST + config.X_COST_PER_REQUEST))
            newest = (body.get("meta") or {}).get("newest_id")
            if newest:
                st.since_id = newest
            for p in data:
                posts += _store(s, q, p, entities, by_user_id)
            s.flush()
            _maybe_suspend(s, st)
    finally:
        if own:
            client.close()
    return f"X: {calls} requests, {posts} new posts"


def _store(s: Session, q: Query, p: dict, entities: dict[str, int], by_user_id: dict[str, int]) -> int:
    if s.get(XPost, p["id"]):
        return 0
    if q.kind == "official":
        ent_id = by_user_id.get(p.get("author_id", ""))
    else:
        ent_id = entities.get(q.entity_key) if q.entity_key else None
    created = _parse_time(p["created_at"]) if p.get("created_at") else utcnow()
    s.add(XPost(id=p["id"], query_key=q.key, kind=q.kind, entity_id=ent_id, created_at=created, text=p["text"]))
    if q.kind == "official" and ent_id is not None:
        item = advisories.Item(" ".join(p["text"].split())[:500], f"https://x.com/i/status/{p['id']}")
        if item.outage_related and not s.scalars(select(Advisory.id).where(Advisory.fingerprint == item.fingerprint)).first():
            s.add(Advisory(entity_id=ent_id, target_id=None, fingerprint=item.fingerprint, title=item.title,
                           url=item.url[:1000], outage_related=True, planned=item.planned,
                           channels=",".join(item.channels), is_baseline=False))
    return 1


def _resolve_user_ids(s: Session, client: httpx.Client, day0: datetime, month0: datetime) -> str:
    """Look up the numeric ID of each official handle once (one request, billed per user returned),
    so official posts can be attributed via author_id without buying user objects on every search."""
    todo = [e for e in s.scalars(select(Entity).where(Entity.active.is_(True))) if e.x_handle and not e.x_user_id]
    if not todo:
        return ""
    cost = len(todo) * config.X_COST_PER_USER + config.X_COST_PER_REQUEST
    if spent(s, day0) + cost > config.X_DAILY_BUDGET_USD or spent(s, month0) + cost > config.X_MONTHLY_BUDGET_USD:
        return "X paused: budget too low for the one-time handle lookup"
    try:
        r = client.get(USERS_URL, params={"usernames": ",".join(e.x_handle for e in todo[:100])},
                       headers={"Authorization": f"Bearer {config.X_BEARER_TOKEN}"})
    except httpx.HTTPError as e:
        s.add(XCall(query_key="_users", note=f"network error: {e}"[:300]))
        return "X stopped: network error"
    found = (r.json().get("data") or []) if r.status_code == 200 else []
    s.add(XCall(query_key="_users", http_status=r.status_code, returned=len(found),
                est_cost=len(found) * config.X_COST_PER_USER + config.X_COST_PER_REQUEST,
                note="" if r.status_code == 200 else r.text[:300]))
    if r.status_code != 200:
        return f"X stopped: HTTP {r.status_code} on handle lookup"
    ids = {u["username"].lower(): u["id"] for u in found}
    for e in todo:
        e.x_user_id = ids.get(e.x_handle.lower(), "")
    missing = [e.x_handle for e in todo if not e.x_user_id]
    if missing:
        log.warning("X handles not found (check targets.yaml): %s", ", ".join(missing))
    return ""


def _maybe_suspend(s: Session, st: XQuery) -> None:
    recent = list(s.scalars(select(XCall).where(XCall.query_key == st.key, XCall.http_status == 200)
                            .order_by(XCall.id.desc()).limit(config.X_SUSPEND_WINDOW)))
    if len(recent) >= config.X_SUSPEND_WINDOW and sum(c.capped for c in recent) >= config.X_SUSPEND_CAPPED:
        if _looks_like_outage(s, st.key, recent[-1].ts):
            log.warning("X query %s keeps hitting the cap, but most posts are service problems: kept on", st.key)
            return
        st.suspended = True
        st.suspended_reason = (f"hit the {config.X_MAX_RESULTS}-post cap in {sum(c.capped for c in recent)} of its "
                               f"last {len(recent)} calls: too broad. Tighten it, then `python -m outagewatch x-resume {st.key}`")
        log.warning("X query %s suspended: %s", st.key, st.suspended_reason)


def _looks_like_outage(s: Session, key: str, since) -> bool:
    """Most of the query's AI-labelled posts since `since` are service problems: a real outage, not a broad query."""
    from .db import AILabel
    cats = [c for c, in s.execute(select(AILabel.category).join(XPost, and_(AILabel.item_kind == "x",
                                                                            AILabel.item_id == XPost.id))
                                  .where(XPost.query_key == key, XPost.created_at >= since))]
    return len(cats) >= 5 and sum(c == "service_problem" for c in cats) / len(cats) >= 0.5
