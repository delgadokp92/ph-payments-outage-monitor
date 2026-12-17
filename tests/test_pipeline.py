"""Offline tests: every HTTP call goes to an httpx.MockTransport."""
from __future__ import annotations


import httpx
import pytest
from sqlalchemy import select

from outagewatch import advisories
from outagewatch.collect import run_once
from outagewatch.db import Advisory, Incident, session
from outagewatch.fetch import Fetcher

TARGETS = """
entities:
  - key: alpha
    name: Alpha Bank
    kind: bank
    rails: instapay
    uptime: [{label: website, url: "https://alpha.test/"}]
    advisory: [{label: advisories, url: "https://alpha.test/advisories"}]
  - key: beta
    name: Beta Bank
    kind: bank
    uptime: [{label: website, url: "https://beta.test/"}]
  - key: gamma
    name: Gamma Pay
    kind: ewallet
    uptime: [{label: website, url: "https://gamma.test/"}]
  - key: delta
    name: Delta Bank
    kind: bank
    uptime: [{label: website, url: "https://delta.test/"}]
  - key: wall
    name: Walled Bank
    kind: bank
    uptime: [{label: website, url: "https://wall.test/"}]
"""

ADV_PAGE = """<html><body><nav><a href="/x">Home page link text</a></nav>
<ul>{items}</ul></body></html>"""


class World:
    """Mutable fake internet."""

    def __init__(self):
        self.down: set[str] = set()
        self.adv_items = ['<li><a href="/a/1">New credit card promo for the holidays</a></li>']
        self.robots_hits = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if path == "/robots.txt":
            self.robots_hits += 1
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n",
                                  headers={"content-type": "text/plain"})
        if host in self.down:
            raise httpx.ConnectTimeout("timed out", request=request)
        if host == "wall.test":
            return httpx.Response(403, text="Access Denied")
        if path == "/advisories":
            return httpx.Response(200, text=ADV_PAGE.format(items="".join(self.adv_items)),
                                  headers={"content-type": "text/html"})
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"})


@pytest.fixture
def env(tmp_path):
    db = f"sqlite:///{tmp_path / 't.db'}"
    tf = tmp_path / "targets.yaml"
    tf.write_text(TARGETS, encoding="utf-8")
    world = World()

    def run():
        f = Fetcher(httpx.Client(transport=httpx.MockTransport(world.handler)), per_host_delay=0)
        return run_once(f, db, tf)

    return world, run, db


def incidents(db):
    with session(db) as s:
        return {i.entity.key: i.status for i in s.scalars(select(Incident))}


def test_down_twice_is_suspected_then_resolves(env):
    world, run, db = env
    run()
    world.down = {"beta.test"}
    run()
    assert incidents(db) == {}  # one failure is not enough
    run()
    assert incidents(db) == {"beta": "suspected"}
    world.down = set()
    run()
    assert incidents(db) == {"beta": "suspected"}  # needs 2 good checks
    run()
    assert incidents(db) == {"beta": "resolved"}


def test_blocked_is_never_an_incident(env):
    world, run, db = env
    for _ in range(3):
        run()
    assert "wall" not in incidents(db)


def test_advisory_baseline_is_history(env):
    world, run, db = env
    world.adv_items.append('<li><a href="/a/0">Old: InstaPay downtime last year</a></li>')
    run()
    with session(db) as s:
        assert all(a.is_baseline for a in s.scalars(select(Advisory)))  # first read is history
    world.adv_items.append('<li><a href="/a/2">Advisory: InstaPay transfers are temporarily unavailable</a></li>')
    world.down = {"alpha.test"}  # site down, but the advisory page is on the same host...
    run()
    run()
    # ...so the advisory page also fails: only "suspected" possible from checks
    assert incidents(db)["alpha"] == "suspected"


def test_advisory_alone_is_reported_and_unplanned_only(env):
    world, run, db = env
    run()
    world.adv_items.append('<li><a href="/a/3">Scheduled system maintenance on Dec 20 from 12AM to 4AM</a></li>')
    run()
    assert "alpha" not in incidents(db)  # planned maintenance is shown, not an incident
    world.adv_items.append('<li><a href="/a/4">We are experiencing intermittent issues with InstaPay</a></li>')
    run()
    assert incidents(db)["alpha"] == "reported"
    with session(db) as s:
        a = s.scalars(select(Advisory).where(Advisory.url.like("%/a/4"))).one()
        assert a.outage_related and not a.planned and "instapay" in a.channels


def test_suspected_upgrades_to_confirmed(env):
    world, run, db = env
    run()
    world.adv_items.append('<li><a href="/a/5">Service interruption: online banking unavailable</a></li>')
    run()  # advisory found while site is up -> reported
    world.down = {"alpha.test"}
    # advisory page is on the same host so it fails too; the earlier advisory still counts
    run()
    run()
    assert incidents(db)["alpha"] == "confirmed"


def test_mass_failure_blames_our_network(env):
    world, run, db = env
    run()
    world.down = {"alpha.test", "beta.test", "gamma.test", "delta.test"}
    run()
    r = run()
    assert r.self_suspect
    assert incidents(db) == {}


def test_robots_disallow_is_skipped():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n", headers={"content-type": "text/plain"})
        raise AssertionError("must not fetch a disallowed URL")
    f = Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), per_host_delay=0)
    assert f.get("https://x.test/page").robots_disallowed


def test_refused_host_left_alone_for_the_run():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(429)
    f = Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), per_host_delay=0)
    assert f.get("https://x.test/a").blocked
    assert f.get("https://x.test/b").blocked
    assert calls == ["/robots.txt", "/a"]  # no second request after a refusal


def test_rss_extraction():
    xml = """<?xml version="1.0"?><rss><channel>
      <item><title>PESONet delayed crediting advisory</title><link>https://b.test/n/1</link></item>
    </channel></rss>"""
    items = advisories.extract(xml, "https://b.test/feed", "application/rss+xml")
    assert len(items) == 1 and items[0].outage_related and items[0].channels == ["pesonet"]


def test_js_challenge_redirect_is_blocked_not_up():
    challenge = ("<html><title>You are being redirected...</title><noscript>Javascript is required. Please enable "
                 "javascript before you are allowed to see this page.</noscript><script>var sucuri_cloudproxy_js=''"
                 "</script></html>")

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(307, text=challenge)  # no Location header, like Sucuri
    from outagewatch import uptime
    f = Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), per_host_delay=0)
    assert uptime.classify(f.get("https://x.test/"))[0] == "blocked"


def test_ph_only_target_is_skipped_in_cloud_never_down(env, monkeypatch, tmp_path):
    world, run, db = env
    from outagewatch import config
    tf = tmp_path / "targets.yaml"
    tf.write_text(tf.read_text(encoding="utf-8").replace(
        'uptime: [{label: website, url: "https://beta.test/"}]',
        'uptime: [{label: website, url: "https://beta.test/", ph_only: true}]'), encoding="utf-8")
    monkeypatch.setattr(config, "IN_CLOUD", True)
    world.down = {"beta.test"}  # would time out from the cloud...
    run(); run(); run()
    assert "beta" not in incidents(db)  # ...but it's never fetched there, so no false alarm
    with session(db) as s:
        from outagewatch.db import Check, Target
        beta = s.scalars(select(Target).where(Target.url == "https://beta.test/")).one()
        states = {c.state for c in s.scalars(select(Check).where(Check.target_id == beta.id))}
    assert states == {"skipped"}


def test_maintenance_page_new_lines_become_one_scheduled_advisory(tmp_path):
    from outagewatch.db import Target
    db = f"sqlite:///{tmp_path / 'm.db'}"
    tf = tmp_path / "targets.yaml"
    tf.write_text("""
entities:
  - key: alpha
    name: Alpha Bank
    kind: bank
    uptime: [{label: website, url: "https://alpha.test/"}]
    advisory: [{label: maintenance, url: "https://alpha.test/maint", mode: maintenance}]
""", encoding="utf-8")
    rows = ["<tr><td>Service Under Maintenance: Online Banking</td><td>Dec 10, 2026 12:00 AM to 4:00 AM</td></tr>"]

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.path == "/maint":
            return httpx.Response(200, text="<html><body><table>" + "".join(rows) + "</table></body></html>",
                                  headers={"content-type": "text/html"})
        return httpx.Response(200, text="ok")

    def run():
        return run_once(Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), per_host_delay=0), db, tf)

    run()
    with session(db) as s:
        assert s.scalars(select(Advisory)).all() == []  # first read = baseline
    run()
    with session(db) as s:
        assert s.scalars(select(Advisory)).all() == []  # nothing new
    rows.append("<tr><td>Service Under Maintenance: InstaPay transfers</td><td>Dec 20, 2026 1:00 AM to 3:00 AM</td></tr>")
    run()
    with session(db) as s:
        adv = s.scalars(select(Advisory)).one()
        assert adv.planned and adv.outage_related and "InstaPay transfers" in adv.title
        assert "Online Banking" not in adv.title  # only the new lines
    assert incidents(db) == {}  # scheduled maintenance is shown, never an incident


def test_redirect_to_maintenance_page_counts_as_failing():
    from outagewatch import uptime
    from outagewatch.fetch import Response
    r = Response("https://bank.test/under-maintenance", 200, 120, "<html>We'll be back</html>")
    assert uptime.classify(r, "https://bank.test/")[0] == "maintenance"
    assert uptime.classify(r, "https://bank.test/under-maintenance")[0] == "up"  # asked for that page


def test_robots_wildcards_and_groups():
    """urllib.robotparser ignores * and $; ours must not (BDO disallows */search-results?q=*)."""
    from outagewatch.fetch import Robots
    bdo = Robots("""User-agent: *
Crawl-delay: 10
Allow: /
Disallow: */admin/
Disallow: */search-results?q=*
Disallow: /*.xlsx$
""")
    assert not bdo.allowed("https://www.bdo.com.ph/search-results?q=test")
    assert not bdo.allowed("https://www.bdo.com.ph/en/admin/x")
    assert not bdo.allowed("https://x/a/file.xlsx") and bdo.allowed("https://x/a/file.xlsx?v=1")
    assert bdo.allowed("https://www.bdo.com.ph/") and bdo.allowed("https://www.bdo.com.ph/personal")
    assert bdo.crawl_delay == 10
    r = Robots("User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nAllow: /\n")
    assert not r.allowed("https://x/")  # we're not Googlebot
    r = Robots("User-agent: PH-payments-outage-monitor\nAllow: /status\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    assert r.allowed("https://x/status") and not r.allowed("https://x/other")
    assert Robots("").allowed("https://x/anything")
    assert Robots("User-agent: *\nDisallow: /p\nAllow: /p\n").allowed("https://x/p")  # tie: allow wins
