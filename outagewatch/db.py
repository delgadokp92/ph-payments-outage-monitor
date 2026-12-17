"""Schema and session helpers. Timestamps are naive UTC everywhere (SQLite and Postgres alike)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, create_engine, select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from . import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Entity(Base):
    __tablename__ = "entity"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(32))  # bank | ewallet | operator
    rails: Mapped[str] = mapped_column(String(200), default="")  # e.g. "instapay,pesonet"
    x_handle: Mapped[str] = mapped_column(String(32), default="")  # official X account, verified
    x_user_id: Mapped[str] = mapped_column(String(32), default="")  # looked up once (users are billed)
    aliases: Mapped[str] = mapped_column(Text, default="")  # other names people use (AI attribution)
    official_name: Mapped[str] = mapped_column(String(300), default="")  # name on the BSP lists
    rails_source: Mapped[str] = mapped_column(String(200), default="")  # "official" when rails came from them
    category: Mapped[str] = mapped_column(String(200), default="")  # as listed by the BSP
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    targets: Mapped[list["Target"]] = relationship(back_populates="entity")


class Target(Base):
    """Something we poll: an uptime endpoint or an advisory/news page."""
    __tablename__ = "target"
    __table_args__ = (UniqueConstraint("entity_id", "kind", "url"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entity.id"))
    kind: Mapped[str] = mapped_column(String(16))  # uptime | advisory
    label: Mapped[str] = mapped_column(String(100))  # e.g. "website", "online banking"
    url: Mapped[str] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    baselined: Mapped[bool] = mapped_column(Boolean, default=False)  # advisory pages: first read done
    # Only meaningful from a Philippine connection (the site drops overseas/datacenter traffic): cloud
    # runs record "skipped" instead of a false "down".
    ph_only: Mapped[bool] = mapped_column(Boolean, default=False)
    # advisory targets: "links" (new links on the page are items) or "maintenance" (new lines of page
    # text are scheduled-maintenance notices, for pages that list schedules as text/tables)
    mode: Mapped[str] = mapped_column(String(16), default="links")
    snapshot: Mapped[str] = mapped_column(Text, default="")  # maintenance mode: hashes of known lines
    entity: Mapped[Entity] = relationship(back_populates="targets")


class Check(Base):
    __tablename__ = "check_result"
    id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("target.id"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    # up | slow | down | blocked (refused us: not an outage) | error (our config, e.g. 404) | skipped (robots)
    state: Mapped[str] = mapped_column(String(16))
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str] = mapped_column(Text, default="")


class Advisory(Base):
    __tablename__ = "advisory"
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entity.id"), index=True)
    target_id: Mapped[int | None] = mapped_column(ForeignKey("target.id"), nullable=True)  # None: from X
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    found_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(String(1000))
    outage_related: Mapped[bool] = mapped_column(Boolean, default=False)
    planned: Mapped[bool] = mapped_column(Boolean, default=False)  # scheduled maintenance wording
    channels: Mapped[str] = mapped_column(String(200), default="")
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)  # existed at first read: history


class Incident(Base):
    __tablename__ = "incident"
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entity.id"), index=True)
    # suspected (our checks only) | confirmed (checks + advisory) | resolved
    status: Mapped[str] = mapped_column(String(16))
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")  # technical summary (operator view)
    # Public text, per docs/public-information-protocol.md. level is one of protocol.LEVELS.
    level: Mapped[str] = mapped_column(String(32), default="")
    evidence: Mapped[str] = mapped_column(Text, default="")  # JSON: what the alert is based on
    evidence_hash: Mapped[str] = mapped_column(String(64), default="")
    public_headline_en: Mapped[str] = mapped_column(Text, default="")
    public_body_en: Mapped[str] = mapped_column(Text, default="")
    public_headline_fil: Mapped[str] = mapped_column(Text, default="")
    public_body_fil: Mapped[str] = mapped_column(Text, default="")
    public_source: Mapped[str] = mapped_column(String(32), default="")  # ai:<model> | template
    public_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    correction: Mapped[str] = mapped_column(Text, default="")  # false alarm: why (shown publicly)
    entity: Mapped[Entity] = relationship()


class Run(Base):
    """One collector run. Doubles as the monitor's own health log."""
    __tablename__ = "run"
    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    checks: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    self_suspect: Mapped[bool] = mapped_column(Boolean, default=False)  # most targets failed: our network?
    note: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(100), default="")  # where the checks ran from


class XQuery(Base):
    """State of one X search (see xsearch.py). Definitions live in x_queries.yaml / targets.yaml."""
    __tablename__ = "x_query"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    since_id: Mapped[str] = mapped_column(String(32), default="")
    suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    suspended_reason: Mapped[str] = mapped_column(Text, default="")
    last_run: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class XCall(Base):
    """One X API request (or one we decided not to make). The ledger for budgets."""
    __tablename__ = "x_call"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    query_key: Mapped[str] = mapped_column(String(64), index=True)
    returned: Mapped[int] = mapped_column(Integer, default=0)
    capped: Mapped[bool] = mapped_column(Boolean, default=False)  # returned == max_results: more existed
    est_cost: Mapped[float] = mapped_column(default=0.0)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")


class XPost(Base):
    __tablename__ = "x_post"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # post id
    query_key: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # official | complaint
    entity_id: Mapped[int | None] = mapped_column(ForeignKey("entity.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    text: Mapped[str] = mapped_column(Text)


class NewsSource(Base):
    """One RSS feed from news.yaml."""
    __tablename__ = "news_source"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    baselined: Mapped[bool] = mapped_column(Boolean, default=False)
    last_state: Mapped[str] = mapped_column(String(32), default="")
    last_checked: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fail_streak: Mapped[int] = mapped_column(Integer, default=0)  # failed reads in a row (admin health)
    last_ok: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NewsItem(Base):
    __tablename__ = "news_item"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_key: Mapped[str] = mapped_column(String(64), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(String(1000))
    found_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)  # in the feed at first read: history
    hint: Mapped[bool] = mapped_column(Boolean, default=False)  # keyword pre-filter: worth an AI look


class AILabel(Base):
    """What the AI made of one raw item (an X post or a news item). The raw row is never changed."""
    __tablename__ = "ai_label"
    __table_args__ = (UniqueConstraint("item_kind", "item_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    item_kind: Mapped[str] = mapped_column(String(8))  # x | news
    item_id: Mapped[str] = mapped_column(String(32), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    model: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(String(32))  # see ai.CATEGORIES
    entity_key: Mapped[str] = mapped_column(String(64), default="")  # tracked entity, "rails", or ""
    institution_name: Mapped[str] = mapped_column(String(200), default="")  # as mentioned
    channels: Mapped[str] = mapped_column(String(200), default="")
    symptoms: Mapped[str] = mapped_column(String(200), default="")
    language: Mapped[str] = mapped_column(String(16), default="")
    has_personal_info: Mapped[bool] = mapped_column(Boolean, default=False)
    confidence: Mapped[str] = mapped_column(String(8), default="")  # high | medium | low
    summary: Mapped[str] = mapped_column(Text, default="")  # neutral paraphrase, no names/handles/numbers


class AICall(Base):
    """One Claude API request (or one we decided not to make). The ledger for AI budgets."""
    __tablename__ = "ai_call"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    purpose: Mapped[str] = mapped_column(String(16))  # label | explain | import
    model: Mapped[str] = mapped_column(String(64), default="")
    items: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    est_cost: Mapped[float] = mapped_column(default=0.0)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")


class JobLog(Base):
    """Outcome of a job that isn't a collector run (e.g. the weekly BSP list refresh), for the admin health view."""
    __tablename__ = "job_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    job: Mapped[str] = mapped_column(String(64))
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")


class TrialReport(Base):
    """One day's accuracy-trial report (outagewatch.trial), one row per PHT day; shown in the admin tab."""
    __tablename__ = "trial_report"
    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[str] = mapped_column(String(10), unique=True)  # YYYY-MM-DD, Philippine time
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    data: Mapped[str] = mapped_column(Text, default="{}")  # JSON; posts by id only (text stays subject to blanking)


_engines: dict[str, object] = {}


def engine(url: str | None = None):
    url = url or config.DATABASE_URL
    if url not in _engines:
        if url.startswith("sqlite:///"):
            from pathlib import Path
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        _engines[url] = create_engine(url, pool_pre_ping=True)
    return _engines[url]


# Columns added after a table first existed. create_all() never alters tables, so add them here.
# Postgres and SQLite both accept this form. Append, never edit, entries.
_ADDED_COLUMNS = [
    ("run", "source", "VARCHAR(100) DEFAULT ''"),
    ("target", "ph_only", "BOOLEAN DEFAULT FALSE"),
    ("target", "mode", "VARCHAR(16) DEFAULT 'links'"),
    ("target", "snapshot", "TEXT DEFAULT ''"),
    ("entity", "aliases", "TEXT DEFAULT ''"),
    ("entity", "official_name", "VARCHAR(300) DEFAULT ''"),
    ("entity", "rails_source", "VARCHAR(200) DEFAULT ''"),
    ("entity", "category", "VARCHAR(200) DEFAULT ''"),
    ("incident", "level", "VARCHAR(32) DEFAULT ''"),
    ("incident", "evidence", "TEXT DEFAULT ''"),
    ("incident", "evidence_hash", "VARCHAR(64) DEFAULT ''"),
    ("incident", "public_headline_en", "TEXT DEFAULT ''"),
    ("incident", "public_body_en", "TEXT DEFAULT ''"),
    ("incident", "public_headline_fil", "TEXT DEFAULT ''"),
    ("incident", "public_body_fil", "TEXT DEFAULT ''"),
    ("incident", "public_source", "VARCHAR(32) DEFAULT ''"),
    ("incident", "public_updated_at", "TIMESTAMP"),
    ("incident", "correction", "TEXT DEFAULT ''"),
    ("news_source", "fail_streak", "INTEGER DEFAULT 0"),
    ("news_source", "last_ok", "TIMESTAMP"),
]


def init_db(url: str | None = None) -> None:
    eng = engine(url)
    Base.metadata.create_all(eng)
    from sqlalchemy import inspect, text
    insp = inspect(eng)
    with eng.begin() as c:
        for table, col, ddl in _ADDED_COLUMNS:
            if col not in {x["name"] for x in insp.get_columns(table)}:
                c.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


@contextmanager
def session(url: str | None = None):
    s: Session = sessionmaker(engine(url), expire_on_commit=False)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


__all__ = ["AICall", "AILabel", "Advisory", "Base", "Check", "Entity", "Incident", "NewsItem", "NewsSource", "Run",
           "Target", "XCall", "XPost", "XQuery",
           "engine", "init_db",
           "select", "session", "utcnow"]
