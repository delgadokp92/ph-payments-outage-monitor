"""Public dashboard: is my bank or e-wallet down? Reads only the DB the collector writes to; it never fetches
websites, X or news itself, so visitors can't generate traffic or costs.

Run locally:  .venv/Scripts/streamlit run streamlit_app.py
Streamlit Community Cloud Secrets: OW_DATABASE_URL, OW_ADMIN_PASSWORD (admin tab: open the page with ?admin=1).
Public text follows docs/public-information-protocol.md: no usernames, no post text, unofficial.
"""
from __future__ import annotations

import hmac
import json
from html import escape as html_escape
import os
from datetime import timedelta

import altair as alt
import pandas as pd
import streamlit as st

try:  # Streamlit Cloud secrets -> env, before outagewatch.config is imported
    for k in ("OW_DATABASE_URL", "OW_ADMIN_PASSWORD", "OW_VIEWER_PASSWORD"):
        if k in st.secrets and not os.environ.get(k):
            os.environ[k] = st.secrets[k]
except Exception:  # no secrets.toml locally
    pass

from sqlalchemy import text  # noqa: E402

from outagewatch import __version__, config, protocol  # noqa: E402
from outagewatch.db import engine, init_db, utcnow  # noqa: E402

REPO_URL = "https://github.com/delgadokp92/ph-payments-outage-monitor"
APP_URL = "https://ph-payments-outage-monitor.streamlit.app/"
PROTOCOL_URL = REPO_URL + "/blob/main/docs/public-information-protocol.md"
PHT = timedelta(hours=8)
REFRESH_S = 60
EVERY_MIN = 15  # collector schedule (cron-job.org -> GitHub Actions)
STALE_MIN = 35  # warn if the collector hasn't finished a run for this long
ACCENT = "#3b6fd4"  # single hue for counts (dataviz: sequential/magnitude = one hue)
CHECK_COLORS = {"up": "#0aac23", "slow": "#fbb315", "down": "#dc3c3d", "maintenance": "#f18a59", "blocked": "#8a8a8a",
                "error": "#5b5b5b", "skipped": "#c2c2c2"}
SYMPTOM_WORDS = {
    "en": {"cannot_login": "Can't log in", "transfer_pending": "Transfer pending / stuck",
           "debited_not_credited": "Deducted but not received", "otp_not_received": "No OTP",
           "slow": "Slow", "error_message": "Error message", "app_crash": "App crashing",
           "service_unavailable": "Service unavailable", "other": "Other"},
    "fil": {"cannot_login": "Hindi makapag-login", "transfer_pending": "Naka-pending ang transfer",
            "debited_not_credited": "Nabawas pero hindi natanggap", "otp_not_received": "Walang OTP",
            "slow": "Mabagal", "error_message": "May error", "app_crash": "Nagka-crash ang app",
            "service_unavailable": "Hindi magamit", "other": "Iba pa"},
}

T = {  # UI text, English / Filipino
    "title": ("Is my bank or e-wallet down?", "May problema ba ang bangko o e-wallet ko?"),
    "subtitle": ("Live, unofficial monitor of problems with Philippine banks, e-wallets, InstaPay, PESONet and "
                 "QR Ph, built only from public information.",
                 "Live at hindi opisyal na monitor ng mga problema sa mga bangko, e-wallet, InstaPay, PESONet at "
                 "QR Ph sa Pilipinas, mula lamang sa pampublikong impormasyon."),
    "unofficial": ("Not affiliated with the Bangko Sentral ng Pilipinas (BSP) or any institution listed. "
                   "Always confirm with your bank or e-wallet's official channels.",
                   "Hindi kaugnay ng Bangko Sentral ng Pilipinas (BSP) o ng alinmang institusyong nakalista. "
                   "Laging kumpirmahin sa opisyal na channels ng iyong bangko o e-wallet."),
    "updated": ("Updated", "Na-update"), "ago": ("ago", "ang nakalipas"),
    "alerts": ("Active alerts", "Mga aktibong alerto"),
    "summary_ok": ("No signs of problems right now", "Walang senyales ng problema ngayon"),
    "summary_ok_sub": ("in the sources we monitor for {n} banks, e-wallets and payment systems. Some have limited "
                       "coverage: see the list below.",
                       "sa mga pinagmumulang binabantayan namin para sa {n} bangko, e-wallet at payment system. "
                       "Limitado ang saklaw ng ilan: tingnan ang listahan sa ibaba."),
    "limited": ("limited coverage", "limitado ang saklaw"),
    "activity": ("Problem reports on X, last 24 hours", "Mga ulat ng problema sa X, nakaraang 24 oras"),
    "activity_help": ("Problem reports per hour, counted from posts our AI judged to be about a real service "
                      "problem. An alert opens when one hour has at least 8 reports AND at least {r:g} times the "
                      "usual rate for that institution, so busy institutions need more ('alert at'). Below it, "
                      "people are talking, but not enough to say there's a wider problem. We read at most 40 "
                      "posts an hour per institution, so a very busy hour shows as '40+'. Only institutions we "
                      "search on X are shown ({k} of {n}).",
                      "Ulat ng problema kada oras, mula sa mga post na itinuring ng aming AI na tungkol sa totoong "
                      "problema sa serbisyo. Nagbubukas lang ang alerto kapag umabot sa putol-putol na linya at "
                      "hindi bababa sa {r:g} beses ng karaniwan. Sa ilalim nito, may nag-uusap pero hindi sapat "
                      "para sabihing may malawak na problema. Ang mga hinahanap lang namin sa X ang ipinapakita "
                      "({k} sa {n})."),
    "alert_level": ("alert level", "antas ng alerto"),
    "no_activity": ("No problem reports in the last 24 hours from the institutions we search on X.",
                    "Walang ulat ng problema sa nakaraang 24 oras mula sa mga hinahanap namin sa X."),
    "summary_bad": ("{k} of {n} may be having problems now", "{k} sa {n} ang maaaring may problema ngayon"),
    "summary_bad_sub": ("Details below. We see no signs of problems at the others.",
                        "Detalye sa ibaba. Wala kaming nakikitang senyales ng problema sa iba."),
    "live": ("Live", "Live"), "delayed": ("Delayed", "Naantala"),
    "fresh_help": ("How current each source is (the page itself refreshes every minute):",
                   "Gaano kabago ang bawat pinagmulan (kusang nagre-refresh ang pahina kada minuto):"),
    "newest": ("newest evidence", "pinakabagong ebidensya"),
    "closes": ("An alert ends when its signals stop or the institution says service is back; ended alerts move "
               "to the archive below.",
               "Natatapos ang alerto kapag nawala ang mga senyales o sinabi ng institusyon na bumalik na ang "
               "serbisyo; makikita ang mga ito sa archive sa ibaba."),
    "recent": ("Ended alerts (archive, last {h} h)", "Mga natapos na alerto (archive, nakaraang {h} oras)"),
    "recent_note": ("These alerts ended because their signals stopped. That doesn't confirm the problem is fully "
                    "fixed: check with the institution if you still have trouble.",
                    "Natapos ang mga alertong ito dahil nawala ang mga senyales. Hindi nito kinukumpirma na "
                    "ganap nang naayos ang problema: kontakin ang institusyon kung may problema ka pa rin."),
    "closed": ("Closed", "Nagsara"),
    "list_help": ("Grey dot: no signs of problems in what we watch (not a guarantee that everything works) · 🟠 problem "
                  "reports or news · 🔴 confirmed by the institution · 🟡 website not responding to our checks. "
                  "'Limited coverage' = we watch fewer sources for this one, so a problem may show up late. "
                  "Hover over or tap a name to see which sources we watch.",
                  "Kulay-abo: walang senyales ng problema sa binabantayan namin (hindi garantiya na gumagana ang lahat) · "
                  "🟠 may ulat o balita · 🔴 kinumpirma ng institusyon · 🟡 hindi tumutugon ang website. "
                  "'Limitado ang saklaw' = mas kaunti ang binabantayan namin dito, kaya maaaring mahuli ang balita "
                  "ng problema."),
    "n_reports_1h": ("{n} reports in the last hour", "{n} ulat sa nakaraang oras"),
    "n_reports_1h_one": ("1 report in the last hour", "1 ulat sa nakaraang oras"),
    "n_reports_day": ("{n} reports today", "{n} ulat ngayong araw"),
    "n_reports_day_one": ("1 report today", "1 ulat ngayong araw"),
    "n_news": ("in the news", "nasa balita"), "n_notice": ("official notice", "opisyal na abiso"),
    "web_down": ("website not responding", "hindi tumutugon ang website"),
    "none": ("No problems detected right now", "Walang nakitang problema ngayon"),
    "none_body": ("We see no unusual number of problem reports, no outage notices and no outage news for the "
                  "institutions we watch. If something isn't working for you, check the institution's official "
                  "channels: problems can start before we see them.",
                  "Walang kakaibang dami ng ulat ng problema, abiso o balita tungkol sa aberya sa mga "
                  "binabantayan namin. Kung may hindi gumagana sa iyo, tingnan ang opisyal na channels ng "
                  "institusyon: maaaring magsimula ang problema bago namin ito makita."),
    "rail_wide": ("Several institutions have problems at the same time. This may be a problem with a shared "
                  "payment system such as InstaPay or PESONet.",
                  "Sabay-sabay na may problema ang ilang institusyon. Maaaring problema ito sa isang shared na "
                  "payment system gaya ng InstaPay o PESONet."),
    "since": ("Since", "Mula"), "reports_1h": ("problem reports in the last hour", "ulat ng problema sa nakaraang oras"),
    "official": ("Official notice", "Opisyal na abiso"), "website_down": ("Website not responding to our checks",
                                                                         "Hindi tumutugon ang website sa aming pagsusuri"),
    "see_x": ("See posts on X", "Tingnan ang mga post sa X"),
    "find": ("Your bank or e-wallet", "Ang bangko o e-wallet mo"),
    "pick": ("Type or choose a name for details", "I-type o pumili ng pangalan para sa detalye"),
    "pick_ph": ("Type a name: BPI, GCash, Maya, BDO ...", "I-type ang pangalan: BPI, GCash, Maya, BDO ..."),
    "news_btn": ("Read the news story", "Basahin ang balita"),
    "link": ("Link to this alert", "Link sa alertong ito"),
    "card_tag": ("PH Payments Outage Monitor · unofficial, from public information, not affiliated with the BSP or the "
                 "institution", "PH Payments Outage Monitor · hindi opisyal, mula sa pampublikong impormasyon, hindi "
                 "kaugnay ng BSP o ng institusyon"),
    "shared_note": ("You opened a link to one alert. This is an unofficial monitor: unless the level says the "
                    "institution confirmed it, this is not a confirmed outage. Check the institution's official "
                    "channels.", "Binuksan mo ang link sa isang alerto. Hindi opisyal ang monitor na ito: maliban kung "
                    "sinabi ng antas na kinumpirma ng institusyon, hindi ito kumpirmadong aberya. Tingnan ang opisyal "
                    "na channels ng institusyon."),
    "ok_note": ("We see no signs of problems in the sources we watch. That doesn't guarantee everything works for "
                "you: check the official channels if you have trouble.", "Wala kaming nakikitang senyales ng problema "
                "sa mga binabantayan namin. Hindi ito garantiya na gumagana ang lahat: tingnan ang opisyal na channels "
                "kung may problema ka."),
    "x_note": ("Reports are posts by members of the public on X. We don't verify them one by one.",
               "Ang mga ulat ay mga post ng publiko sa X. Hindi namin isa-isang bine-verify ang mga ito."),
    "g_official": ("Official notices and news", "Opisyal na abiso at balita"),
    "g_x": ("Emerging from posts on X (not confirmed)", "Lumalabas sa mga post sa X (hindi kumpirmado)"),
    "g_web": ("Our website checks", "Aming pagsusuri ng website"),
    "rails_seen": ("Payment system named in the reports", "Payment system na binanggit sa mga ulat"),
    "shared": ("Shared alert", "Ibinahaging alerto"),
    "not_found": ("That alert link is no longer valid.", "Hindi na wasto ang link ng alertong iyon."),
    "alert_at": ("alert at", "alerto sa"), "above": ("above alert level", "lampas sa antas ng alerto"),
    "all": ("Everything we watch", "Lahat ng binabantayan namin"),
    "ok": ("No signs of problems", "Walang senyales ng problema"),
    "reports_today": ("reports in 24h", "ulat sa 24 oras"),
    "what": ("What people report (last 24 hours)", "Ano ang inirereklamo (nakaraang 24 oras)"),
    "news": ("In the news", "Sa balita"),
    "no_news": ("No news about payment problems in the last 3 days.",
                "Walang balita tungkol sa problema sa bayaran sa nakaraang 3 araw."),
    "tab_now": ("Now", "Ngayon"), "tab_checks": ("Websites", "Mga website"),
    "tab_history": ("History", "Kasaysayan"), "tab_about": ("About", "Tungkol"),
    "freshness": ("How fresh is this data?", "Gaano kasariwa ang datos?"),
    "rails": ("Takes part in (official BSP lists)", "Kasali sa (opisyal na listahan ng BSP)"),
    "per_hour": ("Problem reports per hour", "Ulat ng problema kada oras"),
    "stale": ("The monitor itself may be delayed: the newest data is older than expected.",
              "Maaaring naantala ang monitor: mas luma kaysa inaasahan ang pinakabagong datos."),
    "self": ("Most checks failed at once, so the problem is probably the monitor's own connection. "
             "Alerts were not updated in that run.",
             "Sabay-sabay na pumalya ang karamihan ng pagsusuri, kaya malamang ang koneksyon ng monitor ang may "
             "problema. Hindi na-update ang mga alerto sa run na iyon."),
}

st.set_page_config(page_title="PH Payments Outage Monitor", page_icon="📡", layout="centered")
st.html("""<style>
.block-container {padding-top: 1.2rem; padding-bottom: 3rem;}
h1 {font-size: 1.75rem !important; line-height: 1.2 !important; padding-bottom: 0 !important;}
.ow-hero {border-radius: 0.8rem; padding: 0.9rem 1rem; margin: 0.4rem 0 0.6rem 0;}
.ow-hero b {font-size: 1.15rem;} .ow-hero div {font-size: 0.9rem; opacity: 0.85;}
.ow-ok {background: #e9f6ec; border: 1px solid #bfe3c8;} .ow-bad {background: #fff4e5; border: 1px solid #f5d3a1;}
.ow-list {border: 1px solid #e3e7ee; border-radius: 0.6rem; overflow: hidden; margin-bottom: 0.4rem;}
.ow-row {display: flex; gap: 0.6rem; align-items: baseline; padding: 0.5rem 0.75rem; border-top: 1px solid #eef1f5;}
.ow-row:first-child {border-top: none;} .ow-row.bad {background: #fffaf2;}
.ow-name {font-weight: 600; flex: 1 1 45%; min-width: 0;}
.ow-why {font-size: 0.85rem; color: #5a6475; text-align: right; flex: 0 1 55%;}
.ow-spark {flex: 0 0 auto; align-self: center;} .ow-peak {flex: 0 0 4.6rem; text-align: right; font-size: 0.85rem;}
.ow-dot {display: inline-block; width: 0.8rem; height: 0.8rem; border-radius: 50%; background: #c9ced8;
  flex: 0 0 0.8rem; margin: 0 0.2rem;}
.ow-peak small, .ow-sub {color: #5a6475; font-size: 0.8rem; font-weight: 400;}
.ow-peak {flex: 0 0 5.6rem;}
.ow-row.bad .ow-why {color: #8a4b00; font-weight: 600;}
</style>""")


@st.cache_resource
def _engine():
    init_db()
    return engine()


def q(sql: str, **params) -> pd.DataFrame:
    with _engine().connect() as c:
        return pd.read_sql(text(sql), c, params=params)


def pht(ts, fmt="%b %d, %I:%M %p") -> str:
    return "" if ts is None or pd.isna(ts) else (pd.Timestamp(ts) + PHT).strftime(fmt).replace(" 0", " ")


def ago(ts, lang) -> str:
    if ts is None or pd.isna(ts):
        return "-"
    m = max(0, int((utcnow() - pd.Timestamp(ts).to_pydatetime()).total_seconds() // 60))
    span = f"{m} min" if m < 90 else (f"{m // 60} h" if m < 48 * 60 else f"{m // 1440} d")
    return f"{span} {t('ago', lang)}"


def tn(key: str, n: int, lang: str) -> str:
    """Count phrase with the right singular/plural."""
    return t(key + "_one", lang) if n == 1 and key + "_one" in T else t(key, lang).format(n=n)


def t(key: str, lang: str) -> str:
    en, fil = T[key]
    return fil if lang == "fil" else en


def level_label(level: str, lang: str) -> tuple[str, str]:
    icon, en, fil, _ = protocol.LEVELS.get(level, protocol.LEVELS["user_reports"])
    return icon, (fil if lang == "fil" else en)


# ----------------------------------------------------------------------------------------- data
def load(now):
    ents = q("SELECT id, key, name, official_name, kind, rails, rails_source, category FROM entity WHERE active "
             "ORDER BY name")
    inc = q("SELECT i.*, e.name, e.key FROM incident i JOIN entity e ON e.id = i.entity_id "
            "WHERE i.status IN ('suspected', 'confirmed', 'reported') ORDER BY i.opened_at DESC")
    runs = q("SELECT * FROM run WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1")
    labels = q("""SELECT l.item_kind, l.item_id, l.category, l.entity_key, l.channels, l.symptoms, l.created_at
                  FROM ai_label l WHERE l.created_at >= :since""", since=now - timedelta(hours=26))
    posts = q("SELECT id, entity_id, created_at, query_key FROM x_post WHERE kind = 'complaint' AND created_at >= :s",
              s=now - timedelta(hours=24))
    return ents, inc, runs, labels, posts


def report_table(ents, labels, posts) -> pd.DataFrame:
    """Problem reports in the last 24h, attributed like detect.problem_reports (AI label wins)."""
    if posts.empty:
        return pd.DataFrame(columns=["entity_id", "created_at", "symptoms", "channels"])
    lx = labels[labels.item_kind == "x"].set_index("item_id") if not labels.empty else pd.DataFrame()
    key_to_id = dict(zip(ents.key, ents.id))
    rows = []
    for p in posts.itertuples():
        if not lx.empty and p.id in lx.index:
            lab = lx.loc[p.id]
            if lab.category != "service_problem":
                continue
            ent_id = key_to_id.get(lab.entity_key, p.entity_id)
            rows.append((ent_id, p.created_at, lab.symptoms or "", lab.channels or ""))
        else:
            rows.append((p.entity_id, p.created_at, "", ""))
    return pd.DataFrame(rows, columns=["entity_id", "created_at", "symptoms", "channels"])


# ----------------------------------------------------------------------------------------- pieces
def source_ages(now, runs, lang) -> list[tuple[str, object, str]]:
    last = runs.iloc[0] if not runs.empty else None
    xlast = q("SELECT MAX(ts) AS ts FROM x_call WHERE http_status IS NOT NULL").ts.iloc[0]
    n = q("SELECT MAX(last_checked) AS ts, SUM(CASE WHEN last_state IN ('up','slow') THEN 1 ELSE 0 END) AS ok, "
          "COUNT(*) AS n FROM news_source WHERE active").iloc[0]
    alast = q("SELECT MAX(ts) AS ts FROM ai_call WHERE ok").ts.iloc[0]
    where = "US cloud" if last is not None and (last.source or "").startswith("github") else (
        last.source if last is not None else "")
    return [("X (Twitter)", xlast, f"every {config.X_EVERY_MIN} min"),
            ("News", n.ts, f"{int(n.ok or 0)}/{int(n.n or 0)} feeds read"),
            ("AI labels", alast, "Claude"),
            ("Websites", last.finished_at if last is not None else None, f"checked from {where}")]


def freshness(now, runs, lang):
    """One line: is the data current? Per-source ages in the tooltip; full detail in the About tab."""
    last = runs.iloc[0] if not runs.empty else None
    age_min = (now - pd.Timestamp(last.finished_at).to_pydatetime()).total_seconds() / 60 if last is not None else 1e9
    stale = age_min > STALE_MIN
    tip = t("fresh_help", lang) + "\n\n" + "\n".join(
        f"- **{name}**: {ago(ts, lang)} ({note})" for name, ts, note in source_ages(now, runs, lang))
    dot = "🟠" if stale else "🟢"
    st.caption(f"{dot} **{t('delayed' if stale else 'live', lang)}** · {t('updated', lang)} "
               f"{ago(last.finished_at, lang) if last is not None else '-'}"
               + (f" ({pht(last.finished_at, '%I:%M %p')} PHT)" if last is not None else ""), help=tip)
    if stale:
        st.warning("⚠️ " + t("stale", lang))
    elif last is not None and last.self_suspect:
        st.warning("⚠️ " + t("self", lang))


LEVEL_BADGE = {"confirmed_official": "red", "in_news": "orange", "user_reports": "orange", "site_unreachable": "yellow",
               "maintenance": "blue", "resolved": "gray", "false_alarm": "gray"}


def last_signal(r):
    ev = json.loads(r.evidence or "{}")
    return pd.Timestamp(ev["last_signal"]) if ev.get("last_signal") else r.updated_at


def alert_card(r, lang, admin=False, closed=False):
    level = "resolved" if closed else (r.level or "user_reports")
    icon, label = level_label(level, lang)
    ev = json.loads(r.evidence or "{}")
    head = (r.public_headline_fil if lang == "fil" else r.public_headline_en) or r.name
    body = (r.public_body_fil if lang == "fil" else r.public_body_en) or r.summary
    with st.container(border=True):
        st.badge(f"{icon} {label}", color=LEVEL_BADGE.get(level, "gray"))
        st.markdown(f"**{head}**")
        st.write(body)
        if closed:
            st.caption(f"{t('since', lang)} {pht(r.opened_at)} · {t('closed', lang).lower()} {pht(r.closed_at)} PHT"
                       f"  \n📡 {t('card_tag', lang)}")
            return
        st.caption(f"{t('since', lang)} {pht(r.opened_at)} PHT · {t('newest', lang)} {ago(last_signal(r), lang)}")
        facts = []
        if ev.get("reports_1h"):
            facts.append(f"👥 {tn('n_reports_1h', ev['reports_1h'], lang)}")
        if ev.get("down"):
            facts.append(f"🌐 {t('website_down', lang)}")
        if facts:
            st.caption(" · ".join(facts))
        links = st.container(horizontal=True, gap="small")
        with links:
            for a in ev.get("advisories", [])[:2]:
                st.link_button(f"📢 {t('official', lang)}", a["url"])
            for n in ev.get("news", [])[:2]:
                st.link_button(f"📰 {t('news_btn', lang)} ({n['source']})", n["url"])
            if admin and ev.get("x_search"):  # operator only: the public page never leads to people's posts
                st.link_button(f"🔎 {t('see_x', lang)}", ev["x_search"])
        st.caption(f"[🔗 {t('link', lang)}]({APP_URL}?alert={int(r.id)}{'&lang=fil' if lang == 'fil' else ''})  \n"
                   f"📡 {t('card_tag', lang)}")
        if admin:
            st.caption(f"Operator: status {r.status} · {r.summary} · text: {r.public_source}")


def overview(lang, admin=False):
    now = utcnow()
    ents, inc, runs, labels, posts = load(now)
    if runs.empty:
        st.info("No collector run yet. Run `python -m outagewatch collect`.")
        return
    freshness(now, runs, lang)
    reports = report_table(ents, labels, posts)

    k, n = inc.entity_id.nunique(), len(ents)
    if inc.empty:
        st.html(f'<div class="ow-hero ow-ok"><b>🟢 {t("summary_ok", lang)}</b>'
                f'<div>{t("summary_ok_sub", lang).format(n=n)}</div></div>')
    else:
        st.html(f'<div class="ow-hero ow-bad"><b>🟠 {t("summary_bad", lang).format(k=k, n=n)}</b>'
                f'<div>{t("summary_bad_sub", lang)}</div></div>')
    if len(inc[inc.key != "rails"]) >= config.NETWORK_MIN_ENTITIES:
        st.error("🔴 " + t("rail_wide", lang))

    shared_alert(lang, admin)
    cov = coverage(ents)
    picker(lang, ents, inc, reports, now)
    if not inc.empty:
        inc = inc.assign(rank=inc.level.map(lambda lv: -protocol.LEVELS.get(lv, protocol.LEVELS["user_reports"])[3]))
        groups = [("official", "📢 " + t("g_official", lang), ("confirmed_official", "in_news", "maintenance")),
                  ("x", "💬 " + t("g_x", lang), ("user_reports",)),
                  ("web", "🌐 " + t("g_web", lang), ("site_unreachable",))]
        placed = set()
        for _, title, levels in groups:
            part = inc[inc.level.isin(levels)]
            if part.empty:
                continue
            st.markdown(f"**{title}**")
            for r in part.sort_values(["rank", "opened_at"]).itertuples():
                alert_card(r, lang, admin)
                placed.add(r.id)
        for r in inc[~inc.id.isin(placed)].sort_values(["rank", "opened_at"]).itertuples():
            alert_card(r, lang, admin)
        st.info("🔐 " + protocol.SAFETY_LINE[lang])

    recent = q("""SELECT i.*, e.name, e.key FROM incident i JOIN entity e ON e.id = i.entity_id
                  WHERE i.status = 'resolved' AND i.closed_at >= :since ORDER BY i.closed_at DESC""",
               since=now - timedelta(hours=config.RECENT_RESOLVED_H))
    if not recent.empty:
        with st.expander(f"🗂️ {t('recent', lang).format(h=config.RECENT_RESOLVED_H)} · {len(recent)}"):
            st.caption(t("closes", lang) + " " + t("recent_note", lang))
            for r in recent.itertuples():
                alert_card(r, lang, admin, closed=True)

    activity_chart(lang, ents, reports, now, cov)
    institutions_section(lang, ents, inc, reports, now, cov)
    what_people_report(lang, reports)
    news_section(lang, now)


def why(e, open_by, per_1h, per_day, lang, cov=None) -> tuple[str, str, bool]:
    """(dot, reason in words, has problem) for one institution's row."""
    n_day, n_1h = per_day.get(e.id, 0), per_1h.get(e.id, 0)
    if e.id not in open_by:
        c = (cov or {}).get(e.id, {})
        # Operators (PCHC, BancNet) are judged through the rails the public knows, so no "limited" label there.
        thin = cov is not None and e.kind != "operator" and not (c.get("x") and (c.get("web") or c.get("notices")))
        extra = f" · {tn('n_reports_day', n_day, lang)}" if n_day else ""
        extra += f" · {t('limited', lang)}" if thin else ""
        return "⚪", ("No signals" if lang == "en" else "Walang senyales") + extra, False
    r = open_by[e.id]
    ev = json.loads(r.evidence or "{}")
    icon, _ = level_label(r.level, lang)
    parts = []
    if ev.get("advisories"):
        parts.append(t("n_notice", lang))
    if ev.get("news"):
        parts.append(t("n_news", lang))
    if n_1h or ev.get("reports_1h"):
        parts.append(tn("n_reports_1h", max(n_1h, ev.get("reports_1h", 0)), lang))
    if ev.get("down"):
        parts.append(t("web_down", lang))
    return icon, (" · ".join(parts) or level_label(r.level, lang)[1]).capitalize(), True


def coverage(ents) -> dict[int, dict]:
    """Which sources we actually have per institution (from the cloud's point of view)."""
    from sqlalchemy.orm import Session
    from outagewatch.xsearch import load_queries
    with Session(_engine()) as s:
        on = {q.entity_key for q in load_queries(s) if q.kind == "complaint" and q.enabled}
    web = q("""SELECT t.entity_id, MAX(CASE WHEN c.state IN ('up','slow') THEN 1 ELSE 0 END) AS ok FROM target t
               JOIN check_result c ON c.id = (SELECT MAX(c2.id) FROM check_result c2 WHERE c2.target_id = t.id)
               WHERE t.active AND t.kind = 'uptime' GROUP BY t.entity_id""")
    web_ok = set(web[web.ok == 1].entity_id)
    adv = set(q("SELECT DISTINCT entity_id FROM target WHERE active AND kind = 'advisory'").entity_id)
    handles = dict(zip(*q("SELECT id, x_handle FROM entity").values.T)) if len(ents) else {}
    out = {}
    for e in ents.itertuples():
        out[e.id] = {"x": e.key in on, "web": e.id in web_ok, "notices": e.id in adv or bool(handles.get(e.id)),
                     "news": True}
    return out


def coverage_note(c: dict, lang: str) -> str:
    words = {"x": ("problem reports on X", "ulat sa X"), "notices": ("official notices", "opisyal na abiso"),
             "web": ("website check", "pagsusuri ng website"), "news": ("news", "balita")}
    i = 1 if lang == "fil" else 0
    have = [words[k][i] for k in ("x", "notices", "web", "news") if c.get(k)]
    miss = [words[k][i] for k in ("x", "notices", "web") if not c.get(k)]
    return (("Watched: " if lang == "en" else "Binabantayan: ") + ", ".join(have)
            + ((". Missing: " if lang == "en" else ". Wala: ") + ", ".join(miss) if miss else ""))


def activity_chart(lang, ents, reports, now, cov):
    """Compact table: one row per institution with reports in the last 24 h, a trend line on a shared scale
    (the top of the scale is the alert level), and the busiest hour against the alert level."""
    k, n = sum(1 for c in cov.values() if c["x"]), len(ents)
    st.markdown(f"**{t('activity', lang)}**", help=t("activity_help", lang).format(r=config.X_SPIKE_RATIO, k=k, n=n))
    if reports.empty:
        st.caption(t("no_activity", lang))
        return
    names = dict(zip(ents.id, ents.name))
    hours = pd.date_range((pd.Timestamp(now) + PHT).floor("h") - pd.Timedelta(hours=23), periods=24, freq="h")
    rows = []
    for ent_id, r in reports.groupby("entity_id"):
        counts = (pd.to_datetime(r.created_at) + PHT).dt.floor("h").value_counts()
        series = [int(counts.get(h, 0)) for h in hours]
        rows.append({"id": ent_id, "who": names.get(ent_id, "?"), "trend": series, "peak": max(series),
                     "today": len(r)})
    rows.sort(key=lambda x: (-x["peak"], -x["today"]))
    thr = thresholds(now)
    for x in rows:
        x["thr"] = thr.get(x["id"], config.X_SPIKE_MIN)
    top = max([config.X_SPIKE_MIN] + [x["peak"] for x in rows])
    today_w = "today" if lang == "en" else "ngayon"
    cap = 4 * config.X_MAX_RESULTS  # 4 searches an hour, at most X_MAX_RESULTS posts each

    def spark(series: list[int], thr: int) -> str:
        w, h = 84, 22
        y_thr = h - 1 - min(thr, top) * (h - 2) / top
        pts = " ".join(f"{i * w / 23:.1f},{h - 1 - v * (h - 2) / top:.1f}" for i, v in enumerate(series))
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
               f'<line x1="0" y1="{y_thr:.1f}" x2="{w}" y2="{y_thr:.1f}" stroke="#c3c9d4" stroke-dasharray="3 3" '
               f'stroke-width="1"/><polyline points="{pts}" fill="none" stroke="{ACCENT}" stroke-width="1.6" '
               f'stroke-linejoin="round"/></svg>')
        import base64  # st.html strips inline <svg>; as an image it's kept
        return (f'<img alt="hourly reports" width="{w}" height="{h}" '
                f'src="data:image/svg+xml;base64,{base64.b64encode(svg.encode()).decode()}">')

    def peak(x) -> str:
        n = f"{x['peak']}+" if x["peak"] >= cap else str(x["peak"])
        if x["peak"] >= x["thr"]:
            return f'<b>{n}</b> 🟠<br><small>{t("above", lang)}</small>'
        return f'<b>{n}</b><br><small>{t("alert_at", lang)} {x["thr"]}</small>'

    body = "".join(
        f'<div class="ow-row"><span class="ow-name">{html_escape(x["who"])}<br>'
        f'<small class="ow-sub">{x["today"]} {today_w}</small></span>'
        f'<span class="ow-spark">{spark(x["trend"], x["thr"])}</span>'
        f'<span class="ow-peak">{peak(x)}</span></div>' for x in rows)
    st.html(f'<div class="ow-list">{body}</div>')
    st.caption(("Line: reports per hour, last 24 hours; dotted line: the alert level. Big number: reports in the "
                "busiest hour." if lang == "en" else
                "Linya: ulat kada oras, nakaraang 24 oras; tuldok-tuldok: antas ng alerto. Malaking numero: ulat "
                "sa pinakamaraming oras.") + " " + t("x_note", lang))


@st.cache_data(ttl=60)
def thresholds(_now) -> dict[int, int]:
    """Reports in one hour each institution needs for an alert, from the same rule the collector uses."""
    from sqlalchemy.orm import Session
    from outagewatch import detect
    with Session(_engine()) as s:
        reps = detect.problem_reports(s, _now)
    return {ent: detect.alert_threshold([t_ for t_, _, _ in v], _now) for ent, v in reps.items()}


def picker(lang, ents, inc, reports, now):
    st.subheader(t("find", lang))
    names = sorted(n for n in ents.name if not n.startswith("InstaPay /")) + \
        [n for n in ents.name if n.startswith("InstaPay /")]
    pick = st.selectbox(t("pick", lang), names, index=None, placeholder=t("pick_ph", lang),
                        label_visibility="collapsed")
    if pick:
        institution_detail(lang, ents[ents.name == pick].iloc[0], inc, reports, now)


def shared_alert(lang, admin=False):
    """?alert=<id>: a stable link to one alert (any status), for sharing and citing."""
    aid = st.query_params.get("alert", "")
    if not aid.isdigit():
        return
    r = q("SELECT i.*, e.name, e.key FROM incident i JOIN entity e ON e.id = i.entity_id WHERE i.id = :i", i=int(aid))
    if r.empty:
        st.caption(t("not_found", lang))
        return
    st.markdown(f"**🔗 {t('shared', lang)}**")
    st.caption(t("shared_note", lang))
    row = next(r.itertuples())
    alert_card(row, lang, admin, closed=row.status in ("resolved", "false_alarm"))


def institutions_section(lang, ents, inc, reports, now, cov=None):
    open_by = {r.entity_id: r for r in inc.itertuples()}
    per_day = reports.groupby("entity_id").size().to_dict() if not reports.empty else {}
    hour_ago = pd.Timestamp(now - timedelta(hours=1))
    recent = reports[pd.to_datetime(reports.created_at) >= hour_ago] if not reports.empty else reports
    per_1h = recent.groupby("entity_id").size().to_dict() if not recent.empty else {}
    rows = []
    for e in ents.itertuples():
        dot, reason, bad = why(e, open_by, per_1h, per_day, lang, cov)
        tip = html_escape(coverage_note(cov[e.id], lang)) if cov and e.id in cov else ""
        if getattr(e, "official_name", "") and e.official_name != e.name:
            tip = html_escape(e.official_name) + (" · " + tip if tip else "")
        rows.append((not bad, e.name.startswith("InstaPay /"), e.name.lower(), dot, e.name, reason, bad, tip))
    html = "".join(f'<div class="ow-row{" bad" if bad else ""}" title="{tip}">'
                   f'{'<span class="ow-dot"></span>' if dot == "⚪" else f"<span>{dot}</span>"}'
                   f'<span class="ow-name">{name}</span><span class="ow-why">{reason}</span></div>'
                   for *_, dot, name, reason, bad, tip in sorted(rows))
    st.markdown(f"**{t('all', lang)}**", help=t("list_help", lang))
    st.html(f'<div class="ow-list">{html}</div>')


def institution_detail(lang, e, inc, reports, now):
    mine = inc[inc.entity_id == e.id]
    with st.container(border=True):
        if e.get("official_name") and e["official_name"] != e["name"]:
            st.caption(e["official_name"])
        if mine.empty:
            st.markdown(f"**⚪ {e['name']}: {t('ok', lang)}**")
            st.caption(t("ok_note", lang))
        else:
            icon, label = level_label(mine.iloc[0].level, lang)
            st.markdown(f"**{icon} {e['name']}: {label}**")
            st.write(mine.iloc[0].public_body_fil if lang == "fil" else mine.iloc[0].public_body_en)
        if e.rails_source == "official" and e.rails:
            from outagewatch.institutions import RAIL_LABELS
            st.caption(f"{t('rails', lang)}: " + ", ".join(RAIL_LABELS.get(x, x) for x in e.rails.split(",")))
        r = reports[reports.entity_id == e.id]
        hours = pd.date_range((pd.Timestamp(now) + PHT).floor("h") - pd.Timedelta(hours=23), periods=24, freq="h")
        counts = (pd.to_datetime(r.created_at) + PHT).dt.floor("h").value_counts() if not r.empty else pd.Series(dtype=int)
        df = pd.DataFrame({"hour": hours, "reports": [int(counts.get(h, 0)) for h in hours]})
        st.caption(f"{t('per_hour', lang)} · {int(df.reports.sum())} {t('reports_today', lang)}")
        top = max(config.X_SPIKE_MIN + 2, int(df.reports.max()) + 1)
        bars = alt.Chart(df).mark_bar(color=ACCENT, cornerRadiusTopLeft=4, cornerRadiusTopRight=4).encode(
            x=alt.X("hour:T", title=None, axis=alt.Axis(format="%I %p", grid=False, labelAngle=0)),
            y=alt.Y("reports:Q", title=None, scale=alt.Scale(domain=[0, top]),
                    axis=alt.Axis(tickMinStep=1, gridColor="#ececec")),
            tooltip=[alt.Tooltip("hour:T", title="Hour (PHT)", format="%b %d, %I %p"), alt.Tooltip("reports:Q")],
        )
        rule = alt.Chart(pd.DataFrame({"y": [config.X_SPIKE_MIN]})).mark_rule(
            color="#9aa3b2", strokeDash=[4, 4], strokeWidth=1).encode(y="y:Q")
        label = alt.Chart(pd.DataFrame({"y": [config.X_SPIKE_MIN], "t": [t("alert_level", lang)]})).mark_text(
            align="left", dx=4, dy=-6, color="#6b7385", fontSize=11).encode(y="y:Q", x=alt.value(0), text="t:N")
        st.altair_chart((bars + rule + label).properties(height=150), width="stretch")
        adv = q("""SELECT found_at, title, url, planned FROM advisory WHERE entity_id = :e AND outage_related
                   AND NOT is_baseline ORDER BY found_at DESC LIMIT 3""", e=int(e.id))
        for a in adv.itertuples():
            st.markdown(f"📢 {'🗓️ ' if a.planned else ''}[{a.title[:120]}]({a.url}) · {pht(a.found_at)}")


def what_people_report(lang, reports):
    s = reports.symptoms[reports.symptoms != ""] if not reports.empty else pd.Series(dtype=str)
    if s.empty:
        return
    counts = s.str.split(",").explode().value_counts().reset_index()
    counts.columns = ["symptom", "reports"]
    counts["label"] = counts.symptom.map(lambda x: SYMPTOM_WORDS[lang].get(x, x))
    st.subheader(t("what", lang))
    st.html('<div class="ow-list">' + "".join(
        f'<div class="ow-row"><span class="ow-name" style="font-weight:400">{html_escape(r.label)}</span>'
        f'<span class="ow-peak"><b>{r.reports}</b></span></div>' for r in counts.itertuples()) + "</div>")
    rail_words = {"instapay": "InstaPay", "pesonet": "PESONet", "qrph": "QR Ph"}
    ch = reports.channels[reports.channels != ""].str.split(",").explode() if not reports.empty else pd.Series(dtype=str)
    rails = ch[ch.isin(list(rail_words))].value_counts()
    if not rails.empty:
        st.markdown(f"**{t('rails_seen', lang)}:** " + " · ".join(f"{rail_words[k]} {v}" for k, v in rails.items()))
    st.caption("Number of problem reports in the last 24 hours, by what people say is wrong. A payment system is "
               "counted only when the post names it. We show counts only, "
               "never anyone's posts or usernames." if lang == "en" else
               "Bilang mula sa mga post na itinuring ng aming AI na problema sa serbisyo. Bilang lang ang "
               "ipinapakita, hindi ang post o username ng sinuman.")


def news_section(lang, now):
    st.subheader(t("news", lang))
    news = q("""SELECT n.title, n.url, n.found_at, s.name AS source, l.category, l.summary FROM news_item n
                JOIN news_source s ON s.key = n.source_key
                JOIN ai_label l ON l.item_kind = 'news' AND l.item_id = CAST(n.id AS VARCHAR(32))
                WHERE l.category IN ('service_problem', 'restored', 'planned_maintenance') AND n.found_at >= :since
                ORDER BY n.found_at DESC LIMIT 10""", since=now - timedelta(days=3))
    if news.empty:
        st.caption(t("no_news", lang))
        return
    tag = {"service_problem": "⚡", "restored": "✅", "planned_maintenance": "🗓️"}
    for n in news.itertuples():
        st.markdown(f"{tag.get(n.category, '')} [{n.title}]({n.url})  \n"
                    f"<small>{n.source} · {pht(n.found_at)}</small>", unsafe_allow_html=True)


def website_checks(lang):
    now = utcnow()
    st.caption("Secondary signal: whether each institution's public website answers our checks. A site that "
               "blocks monitors shows as 'blocked', which is not an outage." if lang == "en" else
               "Pangalawang senyales: kung sumasagot ang website ng bawat institusyon sa aming pagsusuri. Ang "
               "'blocked' ay hindi aberya: hinaharang lang ng site ang mga monitor.")
    latest = q("""SELECT e.name AS institution, t.label, c.state, c.latency_ms, c.ts FROM check_result c
                  JOIN target t ON t.id = c.target_id JOIN entity e ON e.id = t.entity_id
                  WHERE t.kind = 'uptime' AND t.active AND c.id = (SELECT MAX(c2.id) FROM check_result c2
                  WHERE c2.target_id = t.id) ORDER BY e.name""")
    if not latest.empty:
        words = {"up": "✅ answers", "slow": "🐢 slow", "down": "❌ not responding", "maintenance": "🛠️ maintenance",
                 "blocked": "🚫 refuses monitors", "error": "⚠️ error page", "skipped": "⏭️ not checked from abroad"}
        st.dataframe(pd.DataFrame({
            "Institution": latest.institution + latest.label.map(lambda x: "" if x == "website" else f" ({x})"),
            "Result": latest.state.map(lambda x: words.get(x, x)),
            "Checked (PHT)": latest.ts.map(lambda x: pht(x, "%I:%M %p")),
        }), hide_index=True, width="stretch")
    hist = q("""SELECT e.name AS institution, t.label, c.ts, c.state, c.latency_ms, c.http_status FROM check_result c
                JOIN target t ON t.id = c.target_id JOIN entity e ON e.id = t.entity_id
                WHERE t.kind = 'uptime' AND t.active AND c.ts >= :since""", since=now - timedelta(hours=24))
    if hist.empty:
        return
    hist["time (PHT)"] = pd.to_datetime(hist.ts) + PHT
    hist["target"] = hist.institution + " · " + hist.label
    states = [s for s in CHECK_COLORS if s in set(hist.state)]
    chart = alt.Chart(hist).mark_tick(thickness=3, size=14).encode(
        x=alt.X("time (PHT):T", title=None, axis=alt.Axis(grid=False, format="%I %p", labelAngle=0)),
        y=alt.Y("target:N", title=None),
        color=alt.Color("state:N", title=None, scale=alt.Scale(domain=states, range=[CHECK_COLORS[s] for s in states]),
                        legend=alt.Legend(orient="top")),
        tooltip=["target", alt.Tooltip("time (PHT):T", format="%b %d %I:%M %p"), "state", "http_status", "latency_ms"],
    ).properties(height=max(200, 20 * hist.target.nunique()))
    st.altair_chart(chart, width="stretch")


def history(lang):
    now = utcnow()
    h = q("""SELECT i.id, e.name, i.status, i.level, i.opened_at, i.closed_at, i.public_headline_en, i.public_headline_fil,
             i.correction FROM incident i JOIN entity e ON e.id = i.entity_id
             WHERE i.opened_at >= :since ORDER BY i.opened_at DESC""", since=now - timedelta(days=30))
    if h.empty:
        st.caption("No alerts in the last 30 days." if lang == "en" else "Walang alerto sa nakaraang 30 araw.")
        return
    rows = []
    for r in h.itertuples():
        icon, label = level_label(r.level or ("resolved" if r.status == "resolved" else "user_reports"), lang)
        if r.status == "false_alarm":
            icon, label = level_label("false_alarm", lang)
        end = r.closed_at if pd.notna(r.closed_at) else None
        mins = int((pd.Timestamp(end or now) - pd.Timestamp(r.opened_at)).total_seconds() // 60)
        dur = f"{mins // 60} h {mins % 60} min" if mins >= 60 else f"{mins} min"
        rows.append({"id": r.id, "icon": icon, "institution": r.name, "status": label,
                     "opened_pht": pht(r.opened_at), "ended_pht": pht(end) if end else "",
                     "duration": dur + ("" if end else (" so far" if lang == "en" else " hanggang ngayon")),
                     "summary": r.correction or ((r.public_headline_fil if lang == "fil" else r.public_headline_en) or "")})
    st.html('<div class="ow-list">' + "".join(
        f'<div class="ow-row" style="display:block"><b>{x["icon"]} {html_escape(x["institution"])}</b> · {x["status"]}'
        f'<br><small class="ow-sub">{x["opened_pht"]} → {x["ended_pht"] or ("now" if lang == "en" else "ngayon")}'
        f' · {x["duration"]}</small>'
        + (f'<br><small>{html_escape(x["summary"])}</small>' if x["summary"] else "")
        + f'<br><small><a href="{APP_URL}?alert={x["id"]}" target="_blank">🔗 {t("link", lang)}</a></small></div>'
        for x in rows) + "</div>")
    st.download_button("⬇️ Download (CSV)" if lang == "en" else "⬇️ I-download (CSV)",
                       pd.DataFrame(rows).drop(columns="icon").assign(
                           note="Unofficial monitor from public information; not affiliated with the BSP or any "
                                "institution. Not a confirmed outage unless status says the institution confirmed it."
                       ).to_csv(index=False).encode(),
                       file_name="ph-payments-alerts-30d.csv", mime="text/csv")
    st.caption("Last 30 days. Times are Philippine time. False alarms stay listed with the reason, per our "
               "information protocol." if lang == "en" else
               "Nakaraang 30 araw, oras sa Pilipinas. Nananatiling nakalista ang mga maling alerto kasama ang "
               "dahilan.")


def about(lang):
    now = utcnow()
    runs = q("SELECT * FROM run WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1")
    st.markdown("**" + t("freshness", lang) + "**")
    st.markdown("\n".join(f"- **{name}**: {ago(ts, lang)} ({note})" for name, ts, note in source_ages(now, runs, lang)))
    st.caption(f"The monitor runs about every {EVERY_MIN} minutes and the page refreshes every minute. Website "
               "checks run from cloud servers in the US, so a site that limits overseas traffic can look different "
               "from inside the Philippines. Alert texts are written by AI from the evidence and checked against our "
               "rules before they're shown.")
    ents = q("SELECT id, key, name FROM entity WHERE active ORDER BY name")
    if not ents.empty:
        cov = coverage(ents)
        yes = lambda b: "✅" if b else "—"  # noqa: E731
        st.markdown("**What we can see for each institution**" if lang == "en" else
                    "**Ano ang nakikita namin sa bawat institusyon**")
        st.dataframe(pd.DataFrame([{"Institution": e.name, "X": yes(cov[e.id]["x"]),
                                    "Notices": yes(cov[e.id]["notices"]), "Web": yes(cov[e.id]["web"]),
                                    "News": "✅"} for e in ents.itertuples()]), hide_index=True, width="stretch")
        st.caption("X = problem reports on X · Notices = the institution's own advisories or X account · Web = its "
                   "website answers our checks (from the US). Each X search costs money, so they're added one at a "
                   "time.")
    issues = REPO_URL + "/issues"
    st.markdown(f"""**Who runs this?** An independent volunteer project, not a company or a government office. The
code and the rules are public: [{REPO_URL.split('//')[-1]}]({REPO_URL}).

**Spotted a wrong alert?** You can [open an issue on GitHub]({issues}). A corrected alert stays visible in History
with the reason.

**Citing this page:** each alert has its own link (🔗). Please describe it as *"users on X reported…, according to
an unofficial monitor"*, not as a confirmed outage, unless the level says the institution confirmed it.

**How we decide:** [our public information protocol]({PROTOCOL_URL}).""")
    st.divider()
    st.markdown(f"""
**{t('unofficial', lang)}**

**What we watch**
- **Social media (X):** we search for posts that mention problems with each bank or e-wallet, InstaPay,
  PESONet and QR Ph. An AI (Claude, by Anthropic) labels each post: is it a real service problem, which
  institution, what kind of problem. We show **counts only**, never the posts or who wrote them.
- **News:** headlines from Philippine news sites' public RSS feeds.
- **Official notices:** the advisory pages and official X accounts of the institutions.
- **Websites:** whether each institution's public website answers. This is a secondary signal.

**How alerts work**

Fixed rules decide when an alert opens, for example when problem reports are well above normal, or when an
institution or a news outlet reports a problem. The AI only labels posts and writes the explanation, following
our public information protocol: no claims about any institution's financial health, no usernames, and the
level of certainty is always stated.

| Level | Meaning |
|---|---|
| {protocol.LEVELS['confirmed_official'][0]} {protocol.LEVELS['confirmed_official'][1]} | The institution posted a notice |
| {protocol.LEVELS['in_news'][0]} {protocol.LEVELS['in_news'][1]} | A news outlet reported it |
| {protocol.LEVELS['user_reports'][0]} {protocol.LEVELS['user_reports'][1]} | Many more problem reports than usual, not confirmed |
| {protocol.LEVELS['site_unreachable'][0]} {protocol.LEVELS['site_unreachable'][1]} | Our checks couldn't reach the website |
| {protocol.LEVELS['false_alarm'][0]} {protocol.LEVELS['false_alarm'][1]} | We checked, and the alert was wrong |

**Privacy notice**
- *What we collect:* public posts on X that match our problem searches (text, time, post id; no usernames or
  profiles), public news headlines and official notices.
- *Why:* to count reports of payment problems, a public-interest purpose. We never show anyone's post or
  username, and we never try to identify anyone.
- *Who processes it:* the posts are sent to Anthropic (Claude, in the US) to be labelled; it doesn't use them to
  train its models. The data is stored in a database hosted by Neon.
- *How long:* post text is deleted after {config.RETENTION_DAYS} days, and the post id is replaced with a one-way
  code, so only counts remain.
- *Your rights:* if you think a post of yours is in our data and want it removed sooner, open an issue on GitHub
  (link above) without posting the post itself.

**Safety:** {protocol.SAFETY_LINE['en']}

**What this page is not:** it is not an official source, and it says nothing about any institution's financial
health or the safety of your deposits. A service problem is not a sign that a bank is in trouble. Don't make
financial decisions based on this page, and check the institution's official channels before acting. It is not
financial, legal or professional advice, and it is provided as is, without any guarantee that it is complete,
correct or up to date.

**Names:** institution and payment-system names are used only to identify them. All trademarks belong to their
owners; we don't use any logos.

**Rail participation** comes only from the BSP's published participant lists (InstaPay, PESONet, QR Ph,
Bills Pay PH, eGovPay).
""")


# ----------------------------------------------------------------------------------------- admin
def admin_ok() -> bool:
    pw = os.environ.get("OW_ADMIN_PASSWORD", "")
    if not pw:
        st.info("Admin is disabled: set OW_ADMIN_PASSWORD in the app's Secrets.")
        return False
    if st.session_state.get("admin_ok"):
        return True
    entered = st.text_input("Admin password", type="password")
    if entered and hmac.compare_digest(entered.encode(), pw.encode()):
        st.session_state.admin_ok = True
        st.rerun()
    elif entered:
        st.error("Wrong password.")
    return False


def _streak(states: list, bad) -> int:
    n = 0
    for x in states:  # newest first
        if not bad(x):
            break
        n += 1
    return n


def health(now) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Every moving part, with failures in a row (newest first). Returns (health, websites we can't read)."""
    rows = []

    def add(part, name, streak, last_ok, note, warn_at=1, alarm_at=3):
        dot = "🔴" if streak >= alarm_at else ("🟠" if streak >= warn_at else "🟢")
        rows.append({"": dot, "part": part, "name": name, "fails in a row": int(streak),
                     "last OK (PHT)": pht(last_ok) if last_ok is not None else "never", "note": note})

    runs = q("SELECT finished_at FROM run WHERE finished_at >= :s ORDER BY finished_at DESC", s=now - timedelta(hours=24))
    last = runs.finished_at.iloc[0] if not runs.empty else None
    missed = 0 if last is None else max(0, int((now - pd.Timestamp(last).to_pydatetime()).total_seconds() // 60
                                                // EVERY_MIN) - 1)
    add("collector", "15-min runs", missed, last, f"{len(runs)} runs in 24 h (expected about {24 * 60 // EVERY_MIN})")

    for f in q("SELECT name, last_state, fail_streak, last_ok FROM news_source WHERE active").itertuples():
        add("news feed", f.name, f.fail_streak or 0, f.last_ok, f.last_state)

    xc = q("SELECT ts, http_status, note FROM x_call WHERE http_status IS NOT NULL ORDER BY id DESC LIMIT 50")
    if not xc.empty:
        ok = xc[xc.http_status == 200]
        add("X API", "search", _streak(list(xc.http_status), lambda v: v != 200),
            ok.ts.iloc[0] if not ok.empty else None, "" if xc.http_status.iloc[0] == 200 else str(xc.note.iloc[0])[:120])
    for qq in q("SELECT key, suspended_reason FROM x_query WHERE suspended").itertuples():
        add("X API", f"query {qq.key}", 99, None, f"suspended: {qq.suspended_reason}", alarm_at=1)

    ac = q("SELECT ts, ok, note FROM ai_call WHERE purpose IN ('label', 'explain') ORDER BY id DESC LIMIT 50")
    if not ac.empty:
        good = ac[ac.ok.astype(bool)]
        add("AI", "Claude", _streak(list(ac.ok.astype(bool)), lambda v: not v),
            good.ts.iloc[0] if not good.empty else None, "" if bool(ac.ok.iloc[0]) else str(ac.note.iloc[0])[:120])

    jobs = q("SELECT ts, ok, note FROM job_log WHERE job = 'bsp_lists' ORDER BY id DESC LIMIT 20")
    if jobs.empty:
        add("BSP lists", "weekly refresh", 0, None, "no refresh logged yet (runs Mondays 06:17 PHT)", warn_at=99)
    else:
        good = jobs[jobs.ok.astype(bool)]
        stale = (now - pd.Timestamp(jobs.ts.iloc[0]).to_pydatetime()).days > 8
        add("BSP lists", "weekly refresh", _streak(list(jobs.ok.astype(bool)), lambda v: not v) + (1 if stale else 0),
            good.ts.iloc[0] if not good.empty else None,
            ("NOT RUN for over 8 days. " if stale else "") + str(jobs.note.iloc[0])[:160])

    ch = q("""SELECT e.name AS institution, t.label, t.kind, t.url, c.ts, c.state, c.http_status, c.detail
              FROM check_result c JOIN target t ON t.id = c.target_id JOIN entity e ON e.id = t.entity_id
              WHERE t.active AND c.ts >= :s ORDER BY c.id DESC""", s=now - timedelta(days=3))
    unreadable = []
    for (inst, label, kind, url), g in ch.groupby(["institution", "label", "kind", "url"], sort=False):
        states = list(g.state)
        good = g[g.state.isin(["up", "slow"])]
        n = _streak(states, lambda v: v not in ("up", "slow"))
        add(f"website ({kind})", f"{inst} · {label}", n, good.ts.iloc[0] if not good.empty else None,
            f"{states[0]}" + (f": {str(g.detail.iloc[0])[:80]}" if g.detail.iloc[0] else
                              (f" HTTP {int(g.http_status.iloc[0])}" if pd.notna(g.http_status.iloc[0]) else "")),
            warn_at=2, alarm_at=4)
        if n >= 2 and states[0] in ("blocked", "error", "skipped"):
            unreadable.append({"institution": inst, "page": label, "kind": kind, "state": states[0],
                               "HTTP": g.http_status.iloc[0], "why": str(g.detail.iloc[0] or "")[:120],
                               "since (PHT)": pht(g.ts.iloc[n - 1]), "last OK": pht(good.ts.iloc[0]) if not good.empty
                               else "never (3 days)", "url": url})
    h = pd.DataFrame(rows).sort_values(["fails in a row", "part"], ascending=[False, True])
    return h, pd.DataFrame(unreadable)


def trial_section():
    """Accuracy trial: one report per PHT day, written at 08:00 PHT by .github/workflows/trial.yml."""
    st.markdown("#### Trial")
    reps = q("SELECT day, created_at, data FROM trial_report ORDER BY day DESC LIMIT 21")
    if reps.empty:
        st.caption("No trial report yet. The `trial-report` workflow writes one each morning (08:00 PHT), or run "
                   "`python -m outagewatch trial-report`.")
        return
    rows = []
    for r in reps.itertuples():
        d = json.loads(r.data)
        rows.append({"day": r.day, "opened": len(d["alerts_opened"]), "ended": len(d["alerts_ended"]),
                     "X $": d["spend"]["x_day"], "AI $": d["spend"]["ai_day"], "X month $": d["spend"]["x_month"],
                     "posts": d["x_posts"], "failing": len(d["failing"]),
                     "service problems": d["labels"].get("service_problem", 0),
                     "noise": sum(v for k, v in d["labels"].items() if k != "service_problem")})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    pick = st.selectbox("Day", list(reps.day), key="trial_day")
    d = json.loads(reps[reps.day == pick].data.iloc[0])
    sp = d["spend"]
    st.caption(f"X ${sp['x_day']:.2f} of ${sp['x_limits'][0]:.2f}/day (month ${sp['x_month']:.2f} of "
               f"${sp['x_limits'][1]:.2f}) · AI ${sp['ai_day']:.3f} of ${sp['ai_limits'][0]:.2f}/day (month "
               f"${sp['ai_month']:.3f} of ${sp['ai_limits'][1]:.2f}) · report written {pht(d['generated_at'])}")
    for title, key in (("Alerts opened", "alerts_opened"), ("Alerts ended", "alerts_ended"), ("Failing", "failing")):
        if d[key]:
            st.markdown(f"**{title}**")
            st.dataframe(pd.DataFrame(d[key]), hide_index=True, width="stretch")
    if d["x_posts_per_search"]:
        st.markdown("**Posts per X search**")
        st.dataframe(pd.DataFrame(sorted(d["x_posts_per_search"].items(), key=lambda kv: -kv[1]),
                                  columns=["search", "posts"]), hide_index=True, width="stretch")
    if d["news_alerting"]:
        st.markdown("**News the AI labelled as a service problem**")
        for n in d["news_alerting"]:
            st.markdown(f"- [{n['title']}]({n['url']})")
    ids = d["sample_post_ids"]
    if ids:
        st.markdown(f"**{len(ids)} labelled posts to review** (text is blanked after {config.RETENTION_DAYS} days)")
        marks = ",".join(f":p{i}" for i in range(len(ids)))
        sample = q(f"""SELECT p.created_at, p.query_key, p.text, l.category, l.entity_key, l.confidence, l.summary
                       FROM x_post p JOIN ai_label l ON l.item_kind = 'x' AND l.item_id = p.id
                       WHERE p.id IN ({marks})""", **{f"p{i}": v for i, v in enumerate(ids)})
        sample["created_at"] = sample.created_at.map(pht)
        sample["text"] = sample.text.map(mask)
        st.dataframe(sample, hide_index=True, width="stretch")


def mask(text: str) -> str:
    """Admin views: hide account/phone/reference numbers, emails and @handles people put in their own posts."""
    import re
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]", text or "")
    text = re.sub(r"@\w{2,}", "@[user]", text)
    return re.sub(r"\d(?:[\s-]?\d){5,}", "[number]", text)


def admin():
    if not admin_ok():
        return
    st.caption(f"Dashboard version {__version__} (collector version: see the 'note' column in Runs).")
    st.markdown("#### Health")
    h, unreadable = health(utcnow())
    bad = h[h["fails in a row"] > 0]
    if bad.empty:
        st.success("Everything worked on its latest try.")
    else:
        st.warning(f"{len(bad)} part(s) failed on their latest try; {int((h[''] == '🔴').sum())} of them repeatedly.")
    st.dataframe(h, hide_index=True, width="stretch")
    st.caption("🔴 failing repeatedly · 🟠 failed recently · 🟢 OK on the latest try. Websites: 'down' can be a real "
               "outage at the institution; 'blocked', 'error' and 'skipped' mean we couldn't read the page.")
    trial_section()
    st.markdown("#### Websites we can't read")
    if unreadable.empty:
        st.caption("None: every page answered at least once in its last two checks.")
    else:
        st.dataframe(unreadable, hide_index=True, width="stretch",
                     column_config={"url": st.column_config.LinkColumn("url")})
        st.caption("Blocked = the site refused (403/429/bot page); error = 4xx or a TLS problem on their side; "
                   "skipped = robots.txt or a Philippines-only page in a cloud run. We never get around a refusal; "
                   "change or remove the page in targets.yaml instead.")

    from outagewatch import ai as ai_mod, institutions
    from outagewatch.xsearch import budget_windows, load_queries
    now = utcnow()
    day0, month0 = budget_windows(now)
    x = q("SELECT SUM(CASE WHEN ts >= :d THEN est_cost ELSE 0 END) AS day, SUM(est_cost) AS month FROM x_call "
          "WHERE ts >= :m", d=day0, m=month0).fillna(0).iloc[0]
    a = q("SELECT SUM(CASE WHEN ts >= :d THEN est_cost ELSE 0 END) AS day, SUM(est_cost) AS month FROM ai_call "
          "WHERE ts >= :m", d=day0, m=month0).fillna(0).iloc[0]
    lim = {"x": [config.X_DAILY_BUDGET_USD, config.X_MONTHLY_BUDGET_USD],
           "ai": [config.AI_DAILY_BUDGET_USD, config.AI_MONTHLY_BUDGET_USD]}
    last_rep = q("SELECT data FROM trial_report ORDER BY day DESC LIMIT 1")
    if not last_rep.empty:  # the limits GitHub actually runs with (repository variables), not this app's defaults
        sp = json.loads(last_rep.data.iloc[0])["spend"]
        lim = {"x": sp["x_limits"], "ai": sp["ai_limits"]}
    c = st.columns(4)
    c[0].metric("X today", f"${x.day:.2f}", f"limit ${lim['x'][0]:.2f}", delta_color="off")
    c[1].metric("X month", f"${x.month:.2f}", f"limit ${lim['x'][1]:.2f}", delta_color="off")
    c[2].metric("AI today", f"${a.day:.3f}", f"limit ${lim['ai'][0]:.2f}", delta_color="off")
    c[3].metric("AI month", f"${a.month:.3f}", f"limit ${lim['ai'][1]:.2f}", delta_color="off")
    st.caption("Estimates from our own ledgers (x_call, ai_call). Budgets are enforced by the collector; change them "
               "with the OW_*_BUDGET_USD repository variables. Limits shown are those in the latest trial report (the GitHub variables).")

    st.markdown("#### Runs")
    runs = q("SELECT id, started_at, finished_at, source, checks, failures, self_suspect, note FROM run "
             "ORDER BY id DESC LIMIT 30")
    runs["started (PHT)"] = runs.started_at.map(pht)
    runs["took (s)"] = (pd.to_datetime(runs.finished_at) - pd.to_datetime(runs.started_at)).dt.total_seconds().round()
    st.dataframe(runs[["id", "started (PHT)", "took (s)", "source", "checks", "failures", "self_suspect", "note"]],
                 hide_index=True, width="stretch")

    st.markdown("#### X searches")
    calls = q("SELECT query_key, returned, capped FROM x_call WHERE ts >= :s AND http_status = 200",
              s=now - timedelta(hours=24))
    state = q("SELECT key, suspended, suspended_reason, last_run FROM x_query")
    from sqlalchemy.orm import Session
    with Session(_engine()) as s:
        qs = load_queries(s)
    rows = []
    for qq in qs:
        cc = calls[calls.query_key == qq.key]
        stt = state[state.key == qq.key]
        rows.append({"search": qq.key, "on": qq.enabled, "posts 24h": int(cc.returned.sum()),
                     "capped 24h": int(cc.capped.sum()), "last run (PHT)": pht(stt.last_run.iloc[0]) if len(stt) else "",
                     "suspended": stt.suspended_reason.iloc[0] if len(stt) and stt.suspended.iloc[0] else "",
                     "chars": len(qq.text)})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

    st.markdown("#### AI calls (last 50)")
    ac = q("SELECT ts, purpose, model, items, input_tokens, output_tokens, est_cost, ok, note FROM ai_call "
           "ORDER BY id DESC LIMIT 50")
    ac["ts"] = ac.ts.map(pht)
    st.dataframe(ac, hide_index=True, width="stretch")
    st.caption(f"AI: {'on' if ai_mod.enabled() else 'off on this app (the collector decides)'} · label "
               f"{config.AI_LABEL_MODEL}, explain {config.AI_EXPLAIN_MODEL}")

    st.markdown("#### Raw items and AI labels (last 24 h, operator only)")
    lab = q("""SELECT p.created_at, p.query_key, p.kind, p.text, l.category, l.entity_key, l.channels, l.symptoms,
               l.confidence, l.has_personal_info, l.summary FROM x_post p
               LEFT JOIN ai_label l ON l.item_kind = 'x' AND l.item_id = p.id
               WHERE p.created_at >= :s ORDER BY p.created_at DESC""", s=now - timedelta(hours=24))
    lab["created_at"] = lab.created_at.map(pht)
    lab["text"] = lab.text.map(mask)
    st.caption("Numbers, emails and @handles in post text are masked.")
    st.dataframe(lab, hide_index=True, width="stretch")
    nl = q("""SELECT n.found_at, s.name AS source, n.title, n.hint, l.category, l.entity_key, l.summary
              FROM news_item n JOIN news_source s ON s.key = n.source_key
              LEFT JOIN ai_label l ON l.item_kind = 'news' AND l.item_id = CAST(n.id AS VARCHAR(32))
              WHERE n.found_at >= :s AND NOT n.is_baseline ORDER BY n.found_at DESC""", s=now - timedelta(hours=48))
    nl["found_at"] = nl.found_at.map(pht)
    st.markdown("News headlines (48 h; only `hint` ones go to the AI)")
    st.dataframe(nl, hide_index=True, width="stretch")
    src = q("SELECT key, name, url, last_state, last_checked FROM news_source WHERE active ORDER BY key")
    src["last_checked"] = src.last_checked.map(pht)
    st.dataframe(src, hide_index=True, width="stretch")

    st.markdown("#### Alerts (technical)")
    inc = q("""SELECT i.id, e.name, i.status, i.level, i.opened_at, i.summary, i.public_source, i.evidence
               FROM incident i JOIN entity e ON e.id = i.entity_id ORDER BY i.id DESC LIMIT 30""")
    inc["opened_at"] = inc.opened_at.map(pht)
    st.dataframe(inc, hide_index=True, width="stretch")
    st.caption('Wrong alert? `python -m outagewatch false-alarm <id> "<public reason>"` (keeps it visible, marked).')

    st.markdown("#### Official participant lists")
    srcs = institutions.sources_as_of()
    if srcs:
        st.dataframe(pd.DataFrame(srcs)[["rail", "as_of", "count", "url"]], hide_index=True, width="stretch")
    else:
        st.caption("Not imported yet: `python -m outagewatch institutions-import` (see institutions.py).")


# ----------------------------------------------------------------------------------------- page
def viewer_gate() -> None:
    """Trial period: with OW_VIEWER_PASSWORD set (Streamlit Secrets), only people with the password can see the
    page. Remove the secret to make the app public. A link with ?k=<password> opens it directly (bookmarkable)."""
    pw = os.environ.get("OW_VIEWER_PASSWORD", "")
    if not pw or st.session_state.get("viewer_ok"):
        return
    ok = [pw.encode()] + ([os.environ["OW_ADMIN_PASSWORD"].encode()] if os.environ.get("OW_ADMIN_PASSWORD") else [])
    given = st.query_params.get("k", "")
    if given and any(hmac.compare_digest(given.encode(), p) for p in ok):
        st.session_state.viewer_ok = True
        return
    st.markdown("📡 **PH Payments Outage Monitor**")
    st.info("This monitor is in a private trial. Enter the password you were given.")
    entered = st.text_input("Password", type="password")
    if entered and any(hmac.compare_digest(entered.encode(), p) for p in ok):
        st.session_state.viewer_ok = True
        st.rerun()
    elif entered:
        st.error("Wrong password.")
    st.stop()


viewer_gate()
if os.environ.get("OW_VIEWER_PASSWORD"):
    st.warning("🧪 Trial version, shared privately for testing. Alerts may be wrong or late; don't share it "
               "publicly yet.", icon=None)

head = st.container(horizontal=True, vertical_alignment="center")
with head:
    st.markdown("📡 **PH Payments Outage Monitor**", width="stretch")
    # English by default. Filipino only when picked here or linked with ?lang=fil. Clicking the selected
    # option again (which clears it) stays English.
    lang_choice = st.segmented_control("Language", ["EN", "FIL"], key="lang_choice",
                                       default="FIL" if st.query_params.get("lang") == "fil" else "EN",
                                       label_visibility="collapsed", width="content")
lang = "fil" if lang_choice == "FIL" else "en"
st.title(t("title", lang))
if lang == "fil":
    st.caption("🚧 Ginagawa pa ang bersyong Filipino. AI ang nagsalin ng lahat ng teksto at hindi pa ito nasusuri ng tao, "
               "linya kada linya. *(Filipino version under construction: AI-translated, not yet checked "
               "line by line.)*")
st.caption(t("subtitle", lang) + " **" + t("unofficial", lang) + "**")

show_admin = st.query_params.get("admin") == "1"
names = [t("tab_now", lang), t("tab_checks", lang), t("tab_history", lang), t("tab_about", lang)] + \
    (["Admin"] if show_admin else [])
tabs = st.tabs(names)


@st.fragment(run_every=REFRESH_S)
def live(lang: str, admin_view: bool):
    overview(lang, admin_view)


with tabs[0]:
    live(lang, bool(st.session_state.get("admin_ok")))
with tabs[1]:
    website_checks(lang)
with tabs[2]:
    history(lang)
with tabs[3]:
    about(lang)
if show_admin:
    with tabs[4]:
        admin()
st.caption(f"v{__version__} · [{'Changes' if lang == 'en' else 'Mga pagbabago'}]({REPO_URL}/blob/main/CHANGELOG.md)")
