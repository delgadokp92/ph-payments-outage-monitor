"""X connector and its cost guards. No network: api.x.com is an httpx.MockTransport."""
from __future__ import annotations

import itertools
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from outagewatch import config, xsearch
from outagewatch.collect import run_once, sync_targets
from outagewatch.db import Advisory, Incident, XCall, XPost, XQuery, init_db, session, utcnow
from outagewatch.fetch import Fetcher

TARGETS = """
entities:
  - key: gcash
    name: GCash
    kind: ewallet
    x: gcashofficial
    uptime: [{label: website, url: "https://gcash.test/"}]
  - key: bpi
    name: BPI
    kind: bank
    x: talktobpi
    uptime: [{label: website, url: "https://bpi.test/"}]
"""
QUERIES = """
fail: (down OR error)
noise: -is:retweet
official: {enabled: true}
queries:
  - {key: gcash, entity: gcash, enabled: true, query: "gcash {FAIL} {NOISE}"}
  - {key: bpi, entity: bpi, enabled: false, query: "bpi {FAIL} {NOISE}"}
"""
_ids = itertools.count(1000)


class FakeX:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.per_query: dict[str, int] = {}  # query prefix -> posts to return
        self.status = 200
        self.official_text = "Hello! Check out our new promo"

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if self.status != 200:
            return httpx.Response(self.status, json={"title": "Too Many Requests"})
        if req.url.path == "/2/users/by":
            names = req.url.params["usernames"].split(",")
            return httpx.Response(200, json={"data": [{"id": f"u_{n.lower()}", "username": n} for n in names]})
        q = req.url.params["query"]
        now = utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
        if q.startswith("(from:"):
            data = [{"id": str(next(_ids)), "text": self.official_text, "author_id": "u_gcashofficial",
                     "created_at": now}]
        else:
            n = self.per_query.get(q.split()[0], 0)
            data = [{"id": str(next(_ids)), "text": "gcash down?", "author_id": "x", "created_at": now}
                    for _ in range(n)]
        meta = {"result_count": len(data)}
        if data:
            meta["newest_id"] = data[-1]["id"]
        return httpx.Response(200, json={"data": data, "meta": meta} if data else {"meta": meta})

    def search_requests(self, prefix=""):
        return [r for r in self.requests if r.url.path.endswith("/recent")
                and r.url.params["query"].startswith(prefix)]


@pytest.fixture
def xenv(tmp_path, monkeypatch):
    db = f"sqlite:///{tmp_path / 'x.db'}"
    tf, qf = tmp_path / "targets.yaml", tmp_path / "x_queries.yaml"
    tf.write_text(TARGETS, encoding="utf-8")
    qf.write_text(QUERIES, encoding="utf-8")
    monkeypatch.setattr(config, "X_MODE", "live")
    monkeypatch.setattr(config, "X_BEARER_TOKEN", "test-token")
    monkeypatch.setattr(config, "X_QUERIES_FILE", qf)
    monkeypatch.setattr(config, "X_EVERY_MIN", 0)
    fake = FakeX()

    def site(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="ok")

    def run():
        f = Fetcher(httpx.Client(transport=httpx.MockTransport(site)), per_host_delay=0)
        return run_once(f, db, tf, x_client=httpx.Client(transport=httpx.MockTransport(fake.handler)))

    return fake, run, db, tf


def test_off_unless_live_and_token(xenv, monkeypatch):
    fake, run, db, _ = xenv
    monkeypatch.setattr(config, "X_MODE", "off")
    assert "X off" in run().note
    monkeypatch.setattr(config, "X_MODE", "live")
    monkeypatch.setattr(config, "X_BEARER_TOKEN", "")
    run()
    assert fake.requests == []


def test_requests_are_minimal_and_incremental(xenv):
    fake, run, db, _ = xenv
    fake.per_query["gcash"] = 2
    run()
    first = fake.search_requests("gcash")[0].url.params
    assert first["max_results"] == "10"
    assert "start_time" in first and "since_id" not in first  # no backfill
    assert "expansions" not in first and "user.fields" not in first  # no billed user objects
    assert fake.search_requests("bpi") == []  # disabled query never runs
    run()
    second = fake.search_requests("gcash")[1].url.params
    assert "since_id" in second and "start_time" not in second
    users = [r for r in fake.requests if r.url.path == "/2/users/by"]
    assert len(users) == 1  # handle -> ID lookup happens once, ever


def test_daily_budget_pauses_before_overspending(xenv, monkeypatch):
    fake, run, db, _ = xenv
    # users lookup 2 x 0.01 = 0.02; each search worst case 10 x 0.005 = 0.05
    monkeypatch.setattr(config, "X_DAILY_BUDGET_USD", 0.10)
    fake.per_query["gcash"] = 10
    assert "paused" not in run().note  # 0.02 + 0.005 + 0.05 = 0.075 spent; each step fitted
    assert "paused" in run().note  # next search's worst case (0.05) would exceed 0.10
    with session(db) as s:
        total = sum(c.est_cost for c in s.scalars(select(XCall)))
    assert total <= 0.10


def test_http_error_stops_without_retry(xenv):
    fake, run, db, _ = xenv
    fake.status = 429
    note = run().note
    assert "HTTP 429" in note
    assert len(fake.requests) == 1


def test_broad_query_gets_suspended(xenv, monkeypatch):
    fake, run, db, _ = xenv
    monkeypatch.setattr(config, "X_DAILY_BUDGET_USD", 100)
    monkeypatch.setattr(config, "X_MONTHLY_BUDGET_USD", 100)
    fake.per_query["gcash"] = 10  # always full = too broad
    for _ in range(8):
        run()
    with session(db) as s:
        st = s.get(XQuery, "gcash")
        assert st.suspended and "too broad" in st.suspended_reason
    n = len(fake.search_requests("gcash"))
    run()
    assert len(fake.search_requests("gcash")) == n  # suspended: not called again


def test_official_outage_post_becomes_advisory(xenv):
    fake, run, db, _ = xenv
    fake.official_text = "ADVISORY: We are experiencing intermittent issues with Send Money via InstaPay."
    run()
    with session(db) as s:
        adv = s.scalars(select(Advisory)).one()
        assert adv.target_id is None and adv.url.startswith("https://x.com/i/status/")
        assert "instapay" in adv.channels and not adv.is_baseline


def test_complaint_spike_is_suspected_only(xenv, monkeypatch):
    fake, run, db, _ = xenv
    monkeypatch.setattr(config, "X_DAILY_BUDGET_USD", 100)
    monkeypatch.setattr(config, "X_MONTHLY_BUDGET_USD", 100)
    run()
    with session(db) as s:  # a quiet week of history: 1 complaint every 6 hours
        for h in range(2, 24 * 7, 6):
            s.add(XPost(id=f"old{h}", query_key="gcash", kind="complaint", entity_id=1,
                        created_at=utcnow() - timedelta(hours=h), text="x"))
    fake.per_query["gcash"] = 9
    run()
    with session(db) as s:
        inc = s.scalars(select(Incident)).one()
        assert inc.status == "suspected" and "problem reports on X" in inc.summary
        assert inc.level == "user_reports"
        import json
        assert json.loads(inc.evidence)["reports_1h"] == 9
        # AI is off in tests: the public text is the protocol template, and it passes the protocol check
        from outagewatch import protocol
        assert inc.public_source.startswith("template#ur#")
        assert protocol.check(inc.public_headline_en, inc.public_body_en) == []
        assert protocol.check(inc.public_headline_fil, inc.public_body_fil) == []


def test_plan_never_calls_x(xenv):
    fake, run, db, tf = xenv
    init_db(db)
    with session(db) as s:
        sync_targets(s, tf)
        text = xsearch.plan(xsearch.load_queries(s))
    assert "(from:gcashofficial OR from:talktobpi) -is:retweet -is:reply" in text
    assert "[off] bpi" in text and "Worst case" in text
    assert fake.requests == []


def test_query_that_never_matched_looks_back_to_its_last_run(xenv, monkeypatch):
    """Regression: a query with no since_id kept searching only the last 15 min, so with runs hours
    apart it covered ~5% of the time (2026-12-17)."""
    fake, run, db, _ = xenv
    monkeypatch.setattr(config, "X_EVERY_MIN", 15)
    run()  # first ever request: one interval back, nothing found -> no since_id
    first = fake.search_requests("gcash")[0].url.params["start_time"]
    with session(db) as s:  # pretend the next run happens 5 hours later (every query last ran then)
        for st in s.scalars(select(XQuery)):
            st.last_run = utcnow() - timedelta(hours=5)
    run()
    second = fake.search_requests("gcash")[1].url.params
    assert "since_id" not in second
    from datetime import datetime
    started = datetime.strptime(second["start_time"], "%Y-%m-%dT%H:%M:%SZ")
    assert utcnow() - started > timedelta(hours=4, minutes=50)  # covers the whole gap
    assert second["start_time"] < first

    with session(db) as s:  # gaps longer than MAX_LOOKBACK are capped
        for st in s.scalars(select(XQuery)):
            st.last_run = utcnow() - timedelta(days=3)
    run()
    started = datetime.strptime(fake.search_requests("gcash")[2].url.params["start_time"], "%Y-%m-%dT%H:%M:%SZ")
    assert utcnow() - started <= xsearch.MAX_LOOKBACK + timedelta(minutes=1)


def test_every_shipped_query_fits_the_x_limit():
    """X rejects queries over 512 characters; the collector then suspends them. The real x_queries.yaml and
    targets.yaml must never ship one (Maya v2 did, on 2026-12-17)."""
    from pathlib import Path
    from outagewatch import xsearch
    from outagewatch.collect import sync_targets
    from outagewatch.db import init_db, session
    root = Path(__file__).resolve().parent.parent
    db = "sqlite:///:memory:"
    init_db(db)
    with session(db) as s:
        sync_targets(s, root / "targets.yaml")
        qs = xsearch.load_queries(s, root / "x_queries.yaml")
    too_long = {q.key: len(q.text) for q in qs if q.enabled and len(q.text) > xsearch.MAX_QUERY_LEN}
    assert not too_long


def test_capped_search_stays_on_during_a_real_outage(tmp_path):
    """A search that keeps hitting the cap is normally suspended as too broad, but not when most of its posts
    are service problems: that's an outage, exactly when the search matters most."""
    from datetime import timedelta
    from outagewatch import config
    from outagewatch.db import XPost, init_db, session, utcnow
    db = f"sqlite:///{tmp_path / 't.db'}"
    init_db(db)
    now = utcnow()
    with session(db) as s:
        _outage_case(s, now)


def _outage_case(s, now):
    from datetime import timedelta
    from outagewatch import config, xsearch
    from outagewatch.db import AILabel, XCall, XPost, XQuery
    s.add(XQuery(key="gcash"))
    for i in range(config.X_SUSPEND_WINDOW):
        s.add(XCall(query_key="gcash", http_status=200, returned=10, capped=True, ts=now - timedelta(minutes=15 * i)))
    for i in range(8):
        s.add(XPost(id=f"o{i}", query_key="gcash", kind="complaint", entity_id=None, created_at=now, text=""))
        s.add(AILabel(item_kind="x", item_id=f"o{i}", model="test", prompt_version="t", category="service_problem" if i < 6 else "other"))
    s.flush()
    st = s.get(XQuery, "gcash")
    xsearch._maybe_suspend(s, st)
    assert not st.suspended
    for i in range(8):  # now mostly unrelated: too broad -> suspended
        s.get(AILabel, i + 1).category = "unrelated"
    s.flush()
    xsearch._maybe_suspend(s, st)
    assert st.suspended

