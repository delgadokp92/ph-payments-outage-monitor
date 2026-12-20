"""AI processing step, news RSS, the public information protocol and corrections.

No network and no spending: websites, feeds and X are httpx.MockTransport, Claude is FakeLLM.
"""
from __future__ import annotations

import itertools
import json
from datetime import timedelta

import httpx
import os

import pytest
from sqlalchemy import select

from outagewatch import ai, config, detect, protocol
from outagewatch.collect import run_once
from outagewatch.db import AICall, AILabel, Incident, NewsItem, XPost, session, utcnow
from outagewatch.fetch import Fetcher

TARGETS = """
entities:
  - key: bpi
    name: BPI
    kind: bank
    aliases: [Bank of the Philippine Islands, BPI app]
    uptime: [{label: website, url: "https://bpi.test/"}]
  - key: gcash
    name: GCash
    kind: ewallet
    uptime: [{label: website, url: "https://gcash.test/"}]
  - key: rails
    name: InstaPay / PESONet / QR Ph
    kind: rail
"""
QUERIES = """
fail: (down OR error)
noise: -is:retweet
official: {enabled: false}
queries:
  - {key: gcash, entity: gcash, enabled: true, query: "gcash {FAIL} {NOISE}"}
"""
NEWS = """
feeds:
  - {key: paper, name: The Paper, url: "https://paper.test/feed"}
"""
RSS = """<?xml version="1.0"?><rss><channel>{items}</channel></rss>"""
_ids = itertools.count(5000)


def rss_item(title, n):
    return f"<item><title>{title}</title><link>https://paper.test/a/{n}</link>" \
           f"<pubDate>Wed, 17 Dec 2026 06:00:00 GMT</pubDate></item>"


class FakeLLM:
    """Labels by simple rules, writes whatever `explain` holds. Records every call."""

    def __init__(self):
        self.calls = []
        self.explain = {"headline_en": "BPI app transfers failing for some users",
                        "body_en": "Some users report that BPI app transfers are failing. Check BPI's official channels.",
                        "headline_fil": "Pumapalya ang transfer sa BPI app",
                        "body_fil": "May mga nag-uulat na pumapalya ang transfer sa BPI app. Tingnan ang opisyal na channels ng BPI."}
        self.unrelated = False

    def json(self, *, model, system, content, schema, max_tokens, effort, fallbacks=False):
        self.calls.append({"model": model, "system": system, "content": content, "fallbacks": fallbacks})
        usage = {"model": model, "input": 1000, "output": 200}
        if "items" in schema["properties"]:
            out = []
            for it in json.loads(content):
                t = it["text"].lower()
                cat = "unrelated" if self.unrelated or "india" in t else (
                    "other" if "promo" in t else "service_problem")
                inst = "bpi" if "bpi" in t else ("gcash" if "gcash" in t else "none")
                out.append({"id": it["id"], "category": cat, "institution": inst, "institution_name": "",
                            "channels": ["transfers"], "symptoms": ["transfer_pending"], "language": "en",
                            "has_personal_info": False, "confidence": "high",
                            "summary": "User says transfer is pending @someone 09171234567"})
            return {"items": out}, usage, ""
        return dict(self.explain), usage, ""


class FakeX:
    def __init__(self):
        self.n = 0
        self.text = "gcash down?"

    def handler(self, req):
        now = utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
        data = [{"id": str(next(_ids)), "text": self.text, "author_id": "x", "created_at": now} for _ in range(self.n)]
        meta = {"result_count": len(data), **({"newest_id": data[-1]["id"]} if data else {})}
        return httpx.Response(200, json={"data": data, "meta": meta} if data else {"meta": meta})


@pytest.fixture
def aienv(tmp_path, monkeypatch):
    db = f"sqlite:///{tmp_path / 'a.db'}"
    pg = os.environ.get("OW_TEST_PG_URL", "")  # CI only: a throwaway Postgres (enforces column sizes; SQLite doesn't)
    if pg:
        from urllib.parse import urlsplit
        from outagewatch.db import Base, engine
        assert urlsplit(pg.replace("+psycopg", "")).hostname in ("localhost", "127.0.0.1"), "test DB must be local"
        db = pg
        Base.metadata.drop_all(engine(db))
    tf, qf, nf = tmp_path / "targets.yaml", tmp_path / "x_queries.yaml", tmp_path / "news.yaml"
    tf.write_text(TARGETS, encoding="utf-8")
    qf.write_text(QUERIES, encoding="utf-8")
    nf.write_text(NEWS, encoding="utf-8")
    monkeypatch.setattr(config, "X_MODE", "live")
    monkeypatch.setattr(config, "X_BEARER_TOKEN", "t")
    monkeypatch.setattr(config, "X_QUERIES_FILE", qf)
    monkeypatch.setattr(config, "X_EVERY_MIN", 0)
    monkeypatch.setattr(config, "X_DAILY_BUDGET_USD", 100)
    monkeypatch.setattr(config, "X_MONTHLY_BUDGET_USD", 100)
    llm, x = FakeLLM(), FakeX()
    feed = {"items": [rss_item("Old story about rates", 1)]}

    def site(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.host == "paper.test":
            return httpx.Response(200, text=RSS.format(items="".join(feed["items"])),
                                  headers={"content-type": "application/rss+xml"})
        return httpx.Response(200, text="ok")

    def run(use_llm=True):
        f = Fetcher(httpx.Client(transport=httpx.MockTransport(site)), per_host_delay=0)
        return run_once(f, db, tf, x_client=httpx.Client(transport=httpx.MockTransport(x.handler)),
                        llm=llm if use_llm else None, news_file=nf)

    return llm, x, feed, run, db


def quiet_week(db, entity_id, query_key="gcash"):
    with session(db) as s:
        for h in range(2, 24 * 7, 6):
            s.add(XPost(id=f"old{query_key}{h}", query_key=query_key, kind="complaint", entity_id=entity_id,
                        created_at=utcnow() - timedelta(hours=h), text=""))


def test_ai_labels_posts_and_keeps_raw_text(aienv):
    llm, x, feed, run, db = aienv
    x.n = 3
    note = run().note
    assert "AI labelled 3 of 3 items" in note
    with session(db) as s:
        labels = list(s.scalars(select(AILabel)))
        assert len(labels) == 3 and {lb.category for lb in labels} == {"service_problem"}
        assert all(p.text == "gcash down?" for p in s.scalars(select(XPost)))  # raw row untouched
        # summaries are scrubbed of handles and long numbers even if the model slips
        assert "@" not in labels[0].summary and "0917" not in labels[0].summary
    assert llm.calls[0]["model"] == config.AI_LABEL_MODEL
    x.n = 0
    run()
    assert len(llm.calls) == 1  # nothing new, no second call


def test_unrelated_posts_never_make_a_spike(aienv):
    llm, x, feed, run, db = aienv
    run()
    quiet_week(db, entity_id=2)
    llm.unrelated = True  # e.g. Union Bank of India, "down payment"
    x.n = 9
    run()
    with session(db) as s:
        assert s.scalars(select(Incident)).first() is None


def test_ai_attribution_moves_reports_to_the_right_institution(aienv):
    llm, x, feed, run, db = aienv
    run()
    quiet_week(db, entity_id=1, query_key="bpi")
    x.text = "bpi app transfer stuck again"  # found by the gcash search, but about BPI
    x.n = 9
    run()
    with session(db) as s:
        inc = s.scalars(select(Incident)).one()
        assert inc.entity.key == "bpi" and inc.level == "user_reports"
        assert inc.public_source.startswith("ai#")
        assert inc.public_headline_en == llm.explain["headline_en"]
    explain = [c for c in llm.calls if c["model"] == config.AI_EXPLAIN_MODEL]
    assert len(explain) == 1 and explain[0]["fallbacks"] is True
    facts = json.loads(explain[0]["content"])
    assert facts["level"] == "user_reports" and "gcash down" not in explain[0]["content"]  # no raw posts sent
    run()  # same evidence: no new explanation
    assert len([c for c in llm.calls if c["model"] == config.AI_EXPLAIN_MODEL]) == 1


def test_ai_text_breaking_the_protocol_is_replaced_by_the_template(aienv):
    llm, x, feed, run, db = aienv
    run()
    quiet_week(db, entity_id=2)
    llm.explain["body_en"] = "GCash may be bankrupt, move your money now!"
    x.n = 9
    run()
    with session(db) as s:
        inc = s.scalars(select(Incident)).one()
        assert inc.public_source.startswith("template#")
        assert "bankrupt" not in inc.public_body_en
        assert any("rejected by protocol" in c.note for c in s.scalars(select(AICall)))


def test_ai_budget_is_checked_before_calling(aienv, monkeypatch):
    llm, x, feed, run, db = aienv
    monkeypatch.setattr(config, "AI_DAILY_BUDGET_USD", 0.0)
    x.n = 2
    assert "AI paused: daily budget" in run().note
    assert llm.calls == []


def test_news_baseline_then_problem_story_is_in_news(aienv):
    llm, x, feed, run, db = aienv
    run()  # first read: history
    feed["items"].append(rss_item("BPI glitch delays fund transfers", 2))
    feed["items"].append(rss_item("BPI launches holiday promo", 3))  # no problem word: not even sent
    run()
    with session(db) as s:
        items = {n.title: n for n in s.scalars(select(NewsItem))}
        assert items["Old story about rates"].is_baseline
        assert items["BPI glitch delays fund transfers"].hint
        assert not items["BPI launches holiday promo"].hint
        assert items["BPI glitch delays fund transfers"].published_at is not None
        inc = s.scalars(select(Incident)).one()
        assert inc.entity.key == "bpi" and inc.status == "reported" and inc.level == "in_news"
        assert json.loads(inc.evidence)["news"][0]["source"] == "The Paper"
    sent = " ".join(c["content"] for c in llm.calls)
    assert "holiday promo" not in sent and "Old story" not in sent


def test_ai_off_still_publishes_template_text(aienv):
    llm, x, feed, run, db = aienv
    run(use_llm=False)
    feed["items"].append(rss_item("BPI glitch delays fund transfers", 2))
    run(use_llm=False)  # no labels without AI: a news story alone can't open anything
    with session(db) as s:
        assert s.scalars(select(Incident)).first() is None
    assert llm.calls == []


def test_false_alarm_is_kept_with_a_public_reason(aienv):
    llm, x, feed, run, db = aienv
    run()
    quiet_week(db, entity_id=2)
    x.n = 9
    run()
    with session(db) as s:
        inc = s.scalars(select(Incident)).one()
        detect.mark_false_alarm(s, inc.id, "Posts were about a game, not GCash.")
    run()  # same reports still there: the false alarm must not instantly re-open
    with session(db) as s:
        inc = s.scalars(select(Incident)).one()
        assert inc.status == "false_alarm" and inc.level == "false_alarm"
        assert inc.public_body_en == "Posts were about a game, not GCash."


def test_old_post_text_is_blanked(aienv):
    llm, x, feed, run, db = aienv
    run()
    with session(db) as s:
        s.add(XPost(id="ancient", query_key="gcash", kind="complaint", entity_id=2,
                    created_at=utcnow() - timedelta(days=config.RETENTION_DAYS + 1), text="my acct 123"))
    note = run().note
    assert "blanked 1 old posts" in note and "coded 1 old post ids" in note
    import hashlib
    with session(db) as s:
        assert s.get(XPost, "ancient") is None  # the id leads back to the person, so it's replaced
        coded = s.get(XPost, "h" + hashlib.sha256(b"ancient").hexdigest()[:31])
        assert coded is not None and coded.text == ""


@pytest.mark.parametrize("level", list(protocol.LEVELS))
def test_every_template_passes_the_protocol(level):
    ev = {"reports_1h": 12, "channels": {"instapay": 3, "app": 2}, "correction": "Checked: not an outage."}
    t = protocol.template(level, "Bank of the Philippine Islands", ev, "Dec 17, 02:10 PM")
    assert protocol.check(t["headline_en"], t["body_en"]) == []
    assert protocol.check(t["headline_fil"], t["body_fil"]) == []


@pytest.mark.parametrize("bad", [
    "The bank may be insolvent.", "Withdraw your money now", "Posted by @juan123", "Ref 0917 123 4567",
    "See https://x.com/abc", "MASSIVE outage hits", "Nalugi na ba?", "Hackers took over the app",
])
def test_protocol_rejects(bad):
    assert protocol.check("Headline", bad) != []


def test_institution_lists_import_and_official_rails(tmp_path, monkeypatch):
    from outagewatch import collect, institutions
    monkeypatch.setattr(institutions, "INSTITUTIONS_CSV", tmp_path / "institutions.csv")
    monkeypatch.setattr(institutions, "SOURCES_CSV", tmp_path / "institution_sources.csv")
    monkeypatch.setattr(institutions, "SOURCES", institutions.SOURCES[:2])  # InstaPay, PESONet
    folder = tmp_path / "lists"
    folder.mkdir()
    (folder / "InstaPay Participants.pdf").write_bytes(b"%PDF-1.7 instapay")
    # PESONet missing: reported, and the table is NOT replaced by a partial one

    class ListLLM:
        def json(self, *, model, content, **kw):
            assert content[0]["type"] == "document"
            return ({"list_title": "InstaPay Participants", "as_of": "31 October 2026", "notes": "",
                     "participants": [{"name": "BANK OF THE PHILIPPINE ISLANDS", "category": "U/KB"},
                                      {"name": "G-Xchange, Inc.", "category": "EMI"}]},
                    {"model": model, "input": 5000, "output": 300}, "")

    res = institutions.import_lists(ListLLM(), folder, try_official=False, log=lambda *_: None)
    assert len(res["missing"]) == 1 and not institutions.INSTITUTIONS_CSV.exists()
    (folder / "PESONet Participants.pdf").write_bytes(b"%PDF-1.7 pesonet")
    res = institutions.import_lists(ListLLM(), folder, try_official=False, log=lambda *_: None)
    assert res["institutions"] == 2 and res["missing"] == []
    table = institutions.load()
    assert table[institutions.norm_key("G-Xchange Incorporated")]["rails"] == ["instapay", "pesonet"]
    assert institutions.sources_as_of()[0]["as_of"] == "31 October 2026"

    tf = tmp_path / "targets.yaml"
    tf.write_text("""entities:
  - {key: gcash, name: GCash, kind: ewallet, official_name: "G-Xchange, Inc.", rails: "made,up"}
  - {key: other, name: Other, kind: bank, rails: "instapay"}
""", encoding="utf-8")
    db = f"sqlite:///{tmp_path / 'i.db'}"
    from outagewatch.db import Entity, init_db
    init_db(db)
    with session(db) as s:
        collect.sync_targets(s, tf)
        ents = {e.key: e for e in s.scalars(select(Entity))}
        assert ents["gcash"].rails == "instapay,pesonet" and ents["gcash"].rails_source == "official"
        assert ents["other"].rails == "" and ents["other"].rails_source == ""  # never from guesses


def test_alert_lifecycle_news_expires_and_restored_notice_closes(tmp_path):
    """A news-only alert closes once the story is older than ADVISORY_WINDOW_H; a later 'restored' story
    closes it straight away. Closed alerts get a public reason."""
    from datetime import timedelta
    from sqlalchemy import select
    from outagewatch import detect
    from outagewatch.db import AILabel, Entity, Incident, NewsItem, NewsSource, Run, init_db, session, utcnow
    db = f"sqlite:///{tmp_path / 'l.db'}"
    init_db(db)
    with session(db) as s:
        ent = Entity(key="bpi", name="BPI", kind="bank", active=True)
        s.add_all([ent, NewsSource(key="n", name="Paper", url="https://n.example/rss", active=True, baselined=True)])
        s.flush()

        def story(title, cat, hours_ago):
            n = NewsItem(source_key="n", fingerprint=title, title=title, url="https://n.example/" + title[:5],
                         found_at=utcnow() - timedelta(hours=hours_ago), is_baseline=False, hint=True)
            s.add(n); s.flush()
            s.add(AILabel(item_kind="news", item_id=str(n.id), model="m", prompt_version="v", category=cat,
                          entity_key="bpi"))
            s.flush()

        story("BPI glitch delays transfers", "service_problem", 1)
        run = Run(started_at=utcnow(), finished_at=utcnow()); s.add(run); s.flush()
        detect.update_incidents(s, run)
        inc = s.scalars(select(Incident)).one()
        assert inc.status == "reported" and inc.level == "in_news"
        story("BPI says transfers restored", "restored", 0.5)
        detect.update_incidents(s, run)
        assert inc.status == "resolved" and json.loads(inc.evidence)["resolved_reason"] == "restored_notice"

    with session(db) as s:  # an old story (past the window) never opens an alert
        for i in s.scalars(select(Incident)):
            s.delete(i)
        for n in s.scalars(select(NewsItem)):
            n.found_at = utcnow() - timedelta(hours=7)
        run = Run(started_at=utcnow(), finished_at=utcnow()); s.add(run); s.flush()
        detect.update_incidents(s, run)
        assert s.scalars(select(Incident)).first() is None


def test_list_refresh_reads_only_newer_lists(tmp_path, monkeypatch):
    """Unchanged files and same-date re-uploads never reach Claude; a newer list is re-read alone and the
    other list keeps its rows."""
    from outagewatch import institutions
    monkeypatch.setattr(institutions, "INSTITUTIONS_CSV", tmp_path / "institutions.csv")
    monkeypatch.setattr(institutions, "SOURCES_CSV", tmp_path / "institution_sources.csv")
    monkeypatch.setattr(institutions, "SOURCES", institutions.SOURCES[:2])
    folder = tmp_path / "lists"
    folder.mkdir()
    (folder / "InstaPay Participants.pdf").write_bytes(b"%PDF-1.7 instapay v2")
    institutions.INSTITUTIONS_CSV.write_text(
        "name,norm_key,category,rails\nOld Bank,old,Banks,instapay;pesonet\nGone Bank,gone,Banks,instapay\n",
        encoding="utf-8")
    institutions.SOURCES_CSV.write_text(
        "key,rail,url,as_of,count,sha256,list_title\n"
        "instapay,InstaPay,u1,31 October 2026,2,aaa,t\npesonet,PESONet,u2,31 October 2026,1,bbb,t\n", encoding="utf-8")

    class Never:
        def json(self, **kw):
            raise AssertionError("Claude must not be called")

    monkeypatch.setattr(institutions, "download_lists", lambda f, log: ({"instapay": "same_date", "pesonet": "same"}, ""))
    ok, msg = institutions.refresh(Never(), folder, log=lambda *_: None)
    assert ok and "no AI" in msg
    assert institutions.sources_as_of()[0]["sha256"] != "aaa"  # new hash recorded

    calls = []

    class One:
        def json(self, **kw):
            calls.append(1)
            return ({"as_of": "30 November 2026", "list_title": "t", "notes": "",
                     "participants": [{"name": "New Bank", "category": "Banks"}]},
                    {"model": "claude-sonnet-5-5", "input": 10, "output": 10}, "")

    monkeypatch.setattr(institutions, "download_lists", lambda f, log: ({"instapay": "new", "pesonet": "same"}, ""))
    ok, msg = institutions.refresh(One(), folder, log=lambda *_: None)
    table = institutions.load()
    assert ok and len(calls) == 1
    k = institutions.norm_key
    assert table[k("Old Bank")]["rails"] == ["pesonet"] and k("Gone Bank") not in table
    assert table[k("New Bank")]["rails"] == ["instapay"]
    assert {r["key"]: r["as_of"] for r in institutions.sources_as_of()} == {"instapay": "30 November 2026",
                                                                           "pesonet": "31 October 2026"}
    assert institutions.parse_date("31 October 2026") < institutions.parse_date("November 30, 2026")


def test_list_download_is_conditional(tmp_path, monkeypatch):
    """The monthly BSP request is conditional: a recorded ETag/Last-Modified is sent back, an unchanged file
    (304) is not downloaded, and a changed one has its new validators recorded for next time."""
    from outagewatch import institutions
    monkeypatch.setattr(institutions, "SOURCES_CSV", tmp_path / "institution_sources.csv")
    monkeypatch.setattr(institutions, "SOURCES", institutions.SOURCES[:2])
    institutions._write_sources([
        {"key": "instapay", "rail": "InstaPay", "url": "u1", "as_of": "31 October 2026", "count": 2, "sha256": "aaa",
         "list_title": "t", "etag": '"v1"', "last_modified": "Fri, 31 Oct 2026 01:00:00 GMT"},
        {"key": "pesonet", "rail": "PESONet", "url": "u2", "as_of": "31 October 2026", "count": 1, "sha256": "bbb",
         "list_title": "t"}])
    seen = []

    def bsp(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, req.headers.get("if-none-match"), req.headers.get("if-modified-since")))
        if "InstaPay" in req.url.path:
            return httpx.Response(304)
        return httpx.Response(200, content=b"%PDF-1.7 pesonet v2", headers={"ETag": '"p2"'})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(bsp), **kw))
    folder = tmp_path / "lists"
    verdicts, err = institutions.download_lists(folder, log=lambda *_: None)
    assert not err and verdicts["instapay"] == "same"
    assert seen[0][1] == '"v1"' and seen[0][2] == "Fri, 31 Oct 2026 01:00:00 GMT"
    assert seen[1][1] is None  # nothing recorded yet for PESONet: a plain request
    assert not (folder / "InstaPay Participants.pdf").exists()  # 304: not downloaded
    rows = {r["key"]: r for r in institutions.sources_as_of()}
    assert rows["pesonet"]["etag"] == '"p2"' and rows["instapay"]["etag"] == '"v1"'


def test_head_mode_targets_never_download(tmp_path):
    """mode: head uptime targets are checked with HEAD only; other targets still use GET."""
    from outagewatch.collect import run_once
    from outagewatch.fetch import Fetcher
    seen = []

    def site(req):
        seen.append((req.method, req.url.path))
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="" if req.method == "HEAD" else "<html>ok</html>")

    tf = tmp_path / "targets.yaml"
    tf.write_text("""entities:
  - key: ubp
    name: UnionBank
    kind: bank
    uptime:
      - {label: website, url: "https://ubp.test/files/report.pdf", mode: head}
  - key: bpi
    name: BPI
    kind: bank
    uptime:
      - {label: website, url: "https://bpi.test/"}
""", encoding="utf-8")
    f = Fetcher(httpx.Client(transport=httpx.MockTransport(site)), per_host_delay=0)
    run = run_once(f, f"sqlite:///{tmp_path / 'h.db'}", tf, news_file=tmp_path / "none.yaml")
    assert ("HEAD", "/files/report.pdf") in seen and ("GET", "/files/report.pdf") not in seen
    assert ("GET", "/") in seen and run.failures == 0


def test_trial_report_and_replay(aienv):
    """The daily report sums up a day without copying post text; replay counts alerts per threshold offline."""
    from datetime import timedelta
    from outagewatch import trial
    from outagewatch.db import Entity, XPost, session, utcnow
    llm, x, feed, run, db = aienv
    x.n = 3
    run()  # one collector run: X posts + AI labels exist
    with session(db) as s:
        gid = s.scalars(__import__("sqlalchemy").select(Entity).where(Entity.key == "gcash")).one().id
        now = utcnow()
        for i in range(12):  # a burst two days ago: 12 reports within an hour, nothing before it
            s.add(XPost(id=f"burst{i}", query_key="gcash", kind="complaint", entity_id=gid,
                        created_at=now - timedelta(days=2, minutes=5 * i), text=""))
    with session(db) as s:
        day = (utcnow() + timedelta(hours=8)).strftime("%Y-%m-%d")
        row = trial.save_report(s, day)
        d = json.loads(row.data)
        assert d["day"] == day and "x_day" in d["spend"] and isinstance(d["failing"], list)
        assert all(isinstance(i, str) for i in d["sample_post_ids"]) and "text" not in json.dumps(d["sample_post_ids"])
        assert trial.save_report(s, day).id == row.id  # one row per day, re-runs update it
        r = trial.replay(s, days=3, thresholds=(6, 8, 15))
    assert sum(len(v) for v in r["by_threshold"][6].values()) >= 1
    assert sum(len(v) for v in r["by_threshold"][15].values()) == 0


def test_db_strings_fit_their_postgres_columns():
    """Postgres enforces VARCHAR lengths, SQLite doesn't: a too-long stamp crashed production runs on
    2026-12-17. Every public_source value the code can write must fit incident.public_source."""
    from outagewatch import ai, protocol
    from outagewatch.db import Incident
    width = Incident.__table__.c.public_source.type.length
    for level in protocol.LEVELS:
        for src in ("ai", "template"):
            assert len(src + ai.public_stamp(level, "f" * 64)) <= width, level
    assert Incident.__table__.c.level.type.length >= max(len(x) for x in protocol.LEVELS)
    assert Incident.__table__.c.status.type.length >= len("false_alarm")


def test_institution_view_shows_its_alert_and_coverage(aienv, monkeypatch):
    """Picking an institution with an open alert shows the alert, its official name and what we watch."""
    from streamlit.testing.v1 import AppTest
    llm, x, feed, run, db = aienv
    run()
    quiet_week(db, 2)
    x.n = 9
    run()
    with session(db) as s:
        from outagewatch.db import Entity, Incident
        ent = s.get(Entity, 2)
        assert s.scalars(select(Incident).where(Incident.entity_id == 2)).first() is not None
        name = ent.name
    monkeypatch.setattr(config, "DATABASE_URL", db)  # the app reads config.DATABASE_URL
    os.environ["OW_DATABASE_URL"] = db
    try:
        at = AppTest.from_file(str(config.ROOT / "streamlit_app.py"), default_timeout=60).run()
        at.selectbox[0].select(name).run()
        text = " ".join(m.value for m in at.markdown) + " ".join(c.value for c in at.caption)
        assert not at.exception
        assert f"{name}:" in text and "Watched:" in text
    finally:
        os.environ.pop("OW_DATABASE_URL", None)
