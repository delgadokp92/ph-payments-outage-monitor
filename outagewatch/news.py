"""Philippine news RSS (news.yaml): store new headlines and flag the ones worth an AI look.

The keyword pre-filter (`hint`) keeps AI costs down: a headline needs a payments/institution term AND a
problem term. Only hinted, non-baseline items are sent to the AI (ai.py), which makes the real call.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import advisories, config
from .db import Entity, NewsItem, NewsSource, utcnow

_PAY = (r"insta\s?pay|peso\s?net|qr\s?ph|e-?wallet|online banking|mobile banking|bank(ing)? app|"
        r"fund transfer|\batms?\b|bancnet|pchc|payment system|digital bank|credit card|debit card")
PROBLEM_RE = re.compile(
    r"outage|glitch|\bdown\b|downtime|offline|disrupt|interrupt|\berrors?\b|issue|problem|delay|maintenance|"
    r"restor|unauthori[sz]ed|breach|technical|aberya|sira|unavailable|inaccessible|double debit|"
    r"deduct|refund|complain", re.I)


def load_feeds(path: Path | None = None) -> list[dict]:
    data = yaml.safe_load(Path(path or config.NEWS_FILE).read_text(encoding="utf-8")) or {}
    return data.get("feeds") or []


def sync_feeds(s: Session, path: Path | None = None) -> list[NewsSource]:
    p = Path(path or config.NEWS_FILE)
    feeds = load_feeds(p) if p.is_file() else []
    seen = set()
    for f in feeds:
        src = s.get(NewsSource, f["key"]) or NewsSource(key=f["key"])
        s.add(src)
        src.name, src.url, src.active = f["name"], f["url"], True
        seen.add(f["key"])
    for src in s.scalars(select(NewsSource)):
        src.active = src.key in seen
    s.flush()
    return [x for x in s.scalars(select(NewsSource).where(NewsSource.active.is_(True)).order_by(NewsSource.key))]


def hint_regex(s: Session) -> re.Pattern:
    """Payments terms plus every tracked institution's name, key and aliases."""
    terms = [_PAY]
    for e in s.scalars(select(Entity).where(Entity.active.is_(True))):
        for t in [e.name, e.key, *(e.aliases or "").split(",")]:
            t = t.strip()
            if len(t) >= 3:
                terms.append(r"\b" + re.escape(t) + r"\b")
    return re.compile("|".join(terms), re.I)


def _date(v: str) -> datetime | None:
    if not v:
        return None
    try:
        d = parsedate_to_datetime(v)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def store(s: Session, src: NewsSource, resp, pay_rx: re.Pattern) -> int:
    """Save new headlines from one fetched feed. Returns how many were new (0 on the first read)."""
    new = 0
    first = not src.baselined
    for item in advisories.extract(resp.text, resp.url, resp.content_type):
        if s.scalars(select(NewsItem.id).where(NewsItem.fingerprint == item.fingerprint)).first():
            continue
        s.add(NewsItem(
            source_key=src.key, fingerprint=item.fingerprint, title=item.title[:500], url=item.url[:1000],
            found_at=utcnow(), published_at=_date(item.published), is_baseline=first,
            hint=bool(pay_rx.search(item.title) and PROBLEM_RE.search(item.title)),
        ))
        new += 0 if first else 1
    src.baselined = True
    s.flush()
    return new
