"""All settings come from OW_* environment variables, so nothing is tied to one host."""
from __future__ import annotations

import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """KEY=VALUE lines from a local .env (git-ignored) for secrets like the X token. Real env vars win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


if not os.environ.get("OW_NO_DOTENV"):
    _load_dotenv(ROOT / ".env")

# Postgres in production (e.g. postgresql+psycopg://user:pass@host/db). A local SQLite file is
# the default so development and tests need no server.
# OW_DATABASE_URL wins; otherwise the variables `neon init` writes to .env (direct connection preferred:
# psycopg 3 prepares repeated statements, which a transaction-mode pooler can break).
DATABASE_URL = (os.environ.get("OW_DATABASE_URL") or os.environ.get("DATABASE_URL_UNPOOLED")
                or os.environ.get("DATABASE_URL") or f"sqlite:///{ROOT / 'data' / 'outagewatch.db'}")
for _prefix in ("postgresql://", "postgres://"):  # providers hand out these; we ship psycopg 3
    if DATABASE_URL.startswith(_prefix):
        DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL.removeprefix(_prefix)

TARGETS_FILE = Path(os.environ.get("OW_TARGETS_FILE", ROOT / "targets.yaml"))

# Identify ourselves honestly. Set OW_CONTACT_URL to the public repo or dashboard URL, never a
# personal email.
CONTACT_URL = os.environ.get("OW_CONTACT_URL", "")
USER_AGENT = os.environ.get(
    "OW_USER_AGENT",
    "Mozilla/5.0 (compatible; PH-payments-outage-monitor/0.1"
    + (f"; +{CONTACT_URL}" if CONTACT_URL else "")
    + ")",
)

# True on GitHub Actions (US datacenter): targets marked ph_only are skipped there.
IN_CLOUD = os.environ.get("OW_IN_CLOUD") == "1" or os.environ.get("GITHUB_ACTIONS") == "true"

# Shown on the dashboard so viewers know where checks come from (results differ by network/country).
SOURCE = os.environ.get("OW_SOURCE") or (
    "GitHub Actions (US cloud servers)" if os.environ.get("GITHUB_ACTIONS") == "true"
    else "Local computer (Philippines)")

TIMEOUT_S = _float("OW_TIMEOUT_S", 20)
SLOW_MS = _int("OW_SLOW_MS", 8000)  # a response slower than this counts as "slow", not "up"
PER_HOST_DELAY_S = _float("OW_PER_HOST_DELAY", 10)

# Detection thresholds (see detect.py)
DOWN_CONSECUTIVE = _int("OW_DOWN_CONSECUTIVE", 2)  # failed checks in a row before "suspected"
UP_CONSECUTIVE = _int("OW_UP_CONSECUTIVE", 2)  # good checks in a row before "resolved"
# Evidence lifetime: an outage notice or news story keeps an alert open (and can confirm one) for at most this
# long after we first saw it, unless a newer "restored" notice ends it earlier. See detect.py "Lifecycle".
ADVISORY_WINDOW_H = _int("OW_ADVISORY_WINDOW_H", 6)
# Once open, a reports-only alert stays open while the last hour still has at least this many reports
# (hysteresis: it opens at X_SPIKE_MIN, so it doesn't flicker on and off around the threshold).
X_SPIKE_HOLD = _int("OW_X_SPIKE_HOLD", 4)
RECENT_RESOLVED_H = _int("OW_RECENT_RESOLVED_H", 6)  # resolved alerts stay on the front page this long
SELF_FAIL_PCT = _int("OW_SELF_FAIL_PCT", 50)  # if more targets than this % fail at once, blame our network
FALSE_ALARM_QUIET_H = _int("OW_FALSE_ALARM_QUIET_H", 6)  # after a false alarm, reports alone don't re-open
NETWORK_MIN_ENTITIES = _int("OW_NETWORK_MIN_ENTITIES", 3)  # simultaneous suspects => possible rail-wide issue

# --- X (Twitter) API. Off unless OW_X_MODE=live AND a token is set. Cost guards are deliberately tight
# for the pilot; raise them only after looking at the x_call ledger. Prices are estimates: copy the real
# ones from the X developer console.
X_MODE = (os.environ.get("OW_X_MODE") or "off").strip().strip("\"'").lower()  # off | live (case/space tolerant)
X_BEARER_TOKEN = os.environ.get("OW_X_BEARER_TOKEN", "")
X_QUERIES_FILE = Path(os.environ.get("OW_X_QUERIES_FILE", ROOT / "x_queries.yaml"))
X_MAX_RESULTS = max(10, min(100, _int("OW_X_MAX_RESULTS", 10)))  # per request; X's minimum is 10
X_EVERY_MIN = _int("OW_X_EVERY_MIN", 15)  # skip X if the last X pass was more recent than this
X_DAILY_BUDGET_USD = _float("OW_X_DAILY_BUDGET_USD", 1.00)  # PH calendar day
X_MONTHLY_BUDGET_USD = _float("OW_X_MONTHLY_BUDGET_USD", 10.00)  # PH calendar month
X_COST_PER_POST = _float("OW_X_COST_PER_POST", 0.005)
X_COST_PER_REQUEST = _float("OW_X_COST_PER_REQUEST", 0.0)  # set if the console shows a per-call charge
X_COST_PER_USER = _float("OW_X_COST_PER_USER", 0.010)  # user lookups (one-time handle -> ID)
X_SUSPEND_CAPPED = _int("OW_X_SUSPEND_CAPPED", 6)  # suspend a query that hit the cap in 6 ...
X_SUSPEND_WINDOW = _int("OW_X_SUSPEND_WINDOW", 8)  # ... of its last 8 calls: it's too broad
X_SPIKE_MIN = _int("OW_X_SPIKE_MIN", 8)  # complaints in the last hour before it can be a spike
X_SPIKE_RATIO = _float("OW_X_SPIKE_RATIO", 3.0)  # ... and at least this many times the usual hourly rate
# --- News RSS (news.yaml): polled every collector run, politely, like everything else.
NEWS_FILE = Path(os.environ.get("OW_NEWS_FILE", ROOT / "news.yaml"))

# --- AI processing (ai.py). Runs when ANTHROPIC_API_KEY is set, unless OW_AI_MODE=off. It labels new posts
# and news (raw rows stay untouched; labels go to ai_label) and writes public alert text that must pass
# protocol.check. Budgets work like X's: checked before each call against our own ai_call ledger.
AI_MODE = (os.environ.get("OW_AI_MODE") or "live").strip().strip("\"'").lower()  # live | off
AI_KEY_SET = bool(os.environ.get("ANTHROPIC_API_KEY"))
AI_LABEL_MODEL = os.environ.get("OW_AI_LABEL_MODEL", "claude-haiku-5-5")  # many short items: cheap model
AI_EXPLAIN_MODEL = os.environ.get("OW_AI_EXPLAIN_MODEL", "claude-sonnet-5-5")  # few, public-facing texts
AI_IMPORT_MODEL = os.environ.get("OW_AI_IMPORT_MODEL", "claude-sonnet-5-5")  # reading the BSP list PDFs
AI_DAILY_BUDGET_USD = _float("OW_AI_DAILY_BUDGET_USD", 0.50)  # PH calendar day
AI_MONTHLY_BUDGET_USD = _float("OW_AI_MONTHLY_BUDGET_USD", 10.00)
AI_MAX_ITEMS_PER_RUN = _int("OW_AI_MAX_ITEMS_PER_RUN", 60)
AI_BATCH = _int("OW_AI_BATCH", 25)
AI_EXPLAIN_GAP_MIN = _int("OW_AI_EXPLAIN_GAP_MIN", 20)  # rewrite an alert's text at most this often
# USD per million tokens (input, output), from Anthropic's price list (2026-11). Update if prices change.
AI_PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}

# Raw post text older than this is blanked (labels and counts stay). Data-minimisation; see the protocol.
RETENTION_DAYS = _int("OW_RETENTION_DAYS", 30)

# Operator-only: show matching posts' text on the dashboard. Set it only in your local .env, never on the
# public deployment (posts by individual users are not shown publicly; see the X use-case description).
SHOW_POSTS = os.environ.get("OW_SHOW_POSTS") == "1"
