"""Live dashboard. Reads only from the DB the collector writes to. It never fetches websites itself.

Run locally:  .venv/Scripts/streamlit run streamlit_app.py
On Streamlit Community Cloud, put OW_DATABASE_URL in the app's Secrets.
"""
from __future__ import annotations

import os
from datetime import timedelta

import altair as alt
import pandas as pd
import streamlit as st

try:  # Streamlit Cloud secrets -> env, before outagewatch.config is imported
    for k in ("OW_DATABASE_URL",):
        if k in st.secrets and not os.environ.get(k):
            os.environ[k] = st.secrets[k]
except Exception:  # no secrets.toml locally
    pass

from sqlalchemy import text  # noqa: E402

from outagewatch import config  # noqa: E402
from outagewatch.db import engine, init_db, utcnow  # noqa: E402

PHT = timedelta(hours=8)
REFRESH_S = 60
# The `rails` in targets.yaml are not yet checked against the official participant lists; never show
# unverified participation claims about named institutions on a public page.
RAILS_VERIFIED = False
EVERY_MIN = 15  # collector schedule (.github/workflows/collect.yml)
STALE_MIN = 30  # warn if the collector hasn't finished a run for this long

# Status palette (dataviz reference instance). Colour never carries meaning alone: icon + label too.
STATUS = {
    "confirmed": ("🔴", "Confirmed", "#dc3c3d"),
    "suspected": ("🟠", "Suspected", "#f18a59"),
    "reported": ("🟡", "Reported by advisory", "#fbb315"),
    "ok": ("🟢", "Normal", "#0aac23"),
    "unknown": ("⚪", "Can't check (site blocks monitors / no data)", "#8a8a8a"),
}
CHECK_COLORS = {"up": "#0aac23", "slow": "#fbb315", "down": "#dc3c3d", "maintenance": "#f18a59", "blocked": "#8a8a8a",
                "error": "#5b5b5b", "skipped": "#c2c2c2"}

st.set_page_config(page_title="PH Payments Outage Monitor", page_icon="📡", layout="wide")


@st.cache_resource
def _engine():
    init_db()
    return engine()


def q(sql: str, **params) -> pd.DataFrame:
    with _engine().connect() as c:
        return pd.read_sql(text(sql), c, params=params)


def pht(ts) -> str:
    return "" if pd.isna(ts) else (pd.Timestamp(ts) + PHT).strftime("%b %d, %H:%M")


st.title("Philippine payments: outage monitor")
st.caption(
    "Unofficial and experimental. Built only from public signals: whether each institution's public "
    "website answers our checks, and the advisories it posts. **Suspected** means our checks could not "
    "reach the site; it does not prove that payments are failing. Times are PHT."
)


@st.fragment(run_every=REFRESH_S)
def live():
    now = utcnow()
    runs = q("SELECT * FROM run WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1")
    if runs.empty:
        st.info("No collector run yet. Run `python -m outagewatch collect`.")
        return
    last = runs.iloc[0]
    age_min = (now - pd.Timestamp(last.finished_at).to_pydatetime()).total_seconds() / 60
    health = f"Last check {pht(last.finished_at)} PHT ({age_min:.0f} min ago) · {last.checks} checks"
    m = st.columns(3)
    m[0].metric("🕒 Last check (PHT)", pht(last.finished_at), f"{age_min:.0f} min ago", delta_color="off")
    m[1].metric("📍 Checked from", (getattr(last, "source", "") or "unknown"))
    m[2].metric("⏭️ Next check due", f"~{pht(pd.Timestamp(last.started_at) + timedelta(minutes=EVERY_MIN))}",
                f"every {EVERY_MIN} min", delta_color="off")
    if age_min > STALE_MIN:
        st.warning(f"⚠️ The monitor itself may be stalled. {health}")
    elif last.self_suspect:
        st.warning(f"⚠️ Most checks failed at once, so the problem is probably the monitor's own connection. Incidents were not updated. {last.note}")
    else:
        st.caption(f"✅ {health} · page refreshes every {REFRESH_S}s")

    ents = q("SELECT id, key, name, kind, rails FROM entity WHERE active ORDER BY name")
    inc = q("SELECT i.*, e.name FROM incident i JOIN entity e ON e.id = i.entity_id "
            "WHERE i.status <> 'resolved' ORDER BY i.opened_at DESC")
    latest = q("""
        SELECT t.entity_id, t.label, c.state, c.latency_ms, c.detail, c.ts
        FROM check_result c JOIN target t ON t.id = c.target_id
        WHERE t.kind = 'uptime' AND t.active AND c.id = (
            SELECT MAX(c2.id) FROM check_result c2 WHERE c2.target_id = t.id)
    """)

    # Headline numbers
    counts = inc.status.value_counts().to_dict() if not inc.empty else {}
    cols = st.columns(4)
    for col, key in zip(cols, ("confirmed", "suspected", "reported")):
        icon, label, _ = STATUS[key]
        col.metric(f"{icon} {label}", counts.get(key, 0))
    cols[3].metric("Institutions monitored", len(ents))
    if len(inc[inc.status.isin(["suspected", "confirmed"])]) >= config.NETWORK_MIN_ENTITIES:
        st.error("🔴 Several institutions are affected at the same time, which may point to a problem "
                 "with a shared rail or switch (InstaPay/PESONet). Check the operators' advisories.")

    # Status board
    st.subheader("Status board")
    open_by_ent = {r.entity_id: r for r in inc.itertuples()}
    rows = []
    for e in ents.itertuples():
        mine = latest[latest.entity_id == e.id]
        if e.id in open_by_ent:
            key, note = open_by_ent[e.id].status, open_by_ent[e.id].summary
        elif mine.state.isin(["up", "slow"]).any():
            key, note = "ok", ""
        else:
            key = "unknown"
            note = "; ".join(f"{r.label}: {r.state}" for r in mine.itertuples()) or "not checked yet"
        icon, label, _ = STATUS[key]
        rows.append({
            "Status": f"{icon} {label}", "Institution": e.name, "Type": e.kind,
            **({"Rails": e.rails.replace(",", ", ")} if RAILS_VERIFIED else {}),
            "Checks": " · ".join(f"{r.label}: {r.state}" + (f" ({r.latency_ms} ms)" if r.latency_ms else "")
                                 for r in mine.itertuples()),
            "Last checked": pht(mine.ts.max()) if not mine.empty else "",
            "Notes": note, "_order": list(STATUS).index(key),
        })
    board = pd.DataFrame(rows).sort_values(["_order", "Institution"]).drop(columns="_order")
    st.dataframe(board, hide_index=True, width="stretch")

    # 24h timeline of every check
    st.subheader("Last 24 hours")
    hist = q("""
        SELECT e.name AS institution, t.label, c.ts, c.state, c.latency_ms, c.http_status, c.detail
        FROM check_result c JOIN target t ON t.id = c.target_id JOIN entity e ON e.id = t.entity_id
        WHERE t.kind = 'uptime' AND t.active AND c.ts >= :since
    """, since=now - timedelta(hours=24))
    if hist.empty:
        st.caption("No checks in the last 24 hours.")
    else:
        hist["time (PHT)"] = pd.to_datetime(hist.ts) + PHT
        hist["target"] = hist.institution + " · " + hist.label
        states = [s for s in CHECK_COLORS if s in set(hist.state)]
        chart = alt.Chart(hist).mark_tick(thickness=3, size=16).encode(
            x=alt.X("time (PHT):T", title=None, axis=alt.Axis(grid=False)),
            y=alt.Y("target:N", title=None, sort="ascending"),
            color=alt.Color("state:N", title="Check result",
                            scale=alt.Scale(domain=states, range=[CHECK_COLORS[s] for s in states]),
                            legend=alt.Legend(orient="top")),
            tooltip=["target", alt.Tooltip("time (PHT):T", format="%b %d %H:%M"), "state",
                     "http_status", "latency_ms", "detail"],
        ).properties(height=max(200, 22 * hist.target.nunique()))
        st.altair_chart(chart, width="stretch")
        with st.expander("Table view"):
            st.dataframe(hist[["time (PHT)", "target", "state", "http_status", "latency_ms", "detail"]]
                         .sort_values("time (PHT)", ascending=False), hide_index=True, width="stretch")

    # Advisories
    st.subheader("Recent advisories about outages and maintenance")
    adv = q("""
        SELECT a.found_at, e.name, a.title, a.url, a.planned, a.channels
        FROM advisory a JOIN entity e ON e.id = a.entity_id
        WHERE a.outage_related AND NOT a.is_baseline AND a.found_at >= :since
        ORDER BY a.found_at DESC
    """, since=now - timedelta(days=7))
    if adv.empty:
        st.caption("None in the last 7 days.")
    else:
        adv["Found (PHT)"] = adv.found_at.map(pht)
        adv["Kind"] = adv.planned.map({True: "🗓️ Scheduled", False: "⚡ Unplanned"})
        st.dataframe(adv[["Found (PHT)", "name", "Kind", "title", "channels", "url"]].rename(
            columns={"name": "Institution", "title": "Advisory", "channels": "Affects", "url": "Link"}),
            hide_index=True, width="stretch",
            column_config={"Link": st.column_config.LinkColumn(display_text="open")})

    # X (complaints): counts only. Individual people's posts are never shown on this public page.
    x_section(now)

    # Incident history
    with st.expander("Incident history (last 30 days)"):
        h = q("""SELECT e.name, i.status, i.opened_at, i.closed_at, i.summary FROM incident i
                 JOIN entity e ON e.id = i.entity_id WHERE i.opened_at >= :since
                 ORDER BY i.opened_at DESC""", since=now - timedelta(days=30))
        if h.empty:
            st.caption("No incidents.")
        else:
            h["opened_at"], h["closed_at"] = h.opened_at.map(pht), h.closed_at.map(pht)
            st.dataframe(h, hide_index=True, width="stretch")


def x_section(now):
    calls = q("SELECT COUNT(*) AS n FROM x_call")
    if calls.n.iloc[0] == 0:
        return  # X never used: keep the page clean
    st.subheader("Complaints on X")
    st.caption("Number of posts per hour that match each complaint search. Only counts are shown, never "
               "individual people's posts. A spike only ever counts as **Suspected** on its own.")
    from outagewatch.xsearch import budget_windows
    day0, month0 = budget_windows(now)
    spend = q("SELECT SUM(CASE WHEN ts >= :d THEN est_cost ELSE 0 END) AS day, SUM(est_cost) AS month "
              "FROM x_call WHERE ts >= :m", d=day0, m=month0).fillna(0).iloc[0]
    c = st.columns(3)
    c[0].metric("X spend today (estimate)", f"${spend.day:.2f}", f"limit ${config.X_DAILY_BUDGET_USD:.2f}", delta_color="off")
    c[1].metric("X spend this month (estimate)", f"${spend.month:.2f}", f"limit ${config.X_MONTHLY_BUDGET_USD:.2f}", delta_color="off")
    paused = q("SELECT note FROM x_call WHERE note LIKE 'skipped:%' AND ts >= :d ORDER BY id DESC LIMIT 1", d=day0)
    # The last pass = calls within a minute of the newest one (one pass makes several calls)
    lastp = q("""SELECT MAX(ts) AS ts, SUM(returned) AS posts, COUNT(*) AS calls FROM x_call
                 WHERE http_status IS NOT NULL AND query_key <> '_users'
                   AND ts >= (SELECT MAX(ts) FROM x_call WHERE http_status IS NOT NULL) - INTERVAL '1 minute'""") \
        if _engine().dialect.name == "postgresql" else \
        q("""SELECT MAX(ts) AS ts, SUM(returned) AS posts, COUNT(*) AS calls FROM x_call
             WHERE http_status IS NOT NULL AND query_key <> '_users'
               AND ts >= datetime((SELECT MAX(ts) FROM x_call WHERE http_status IS NOT NULL), '-1 minute')""")
    lp = lastp.iloc[0]
    if not paused.empty:
        c[2].metric("🐦 Last X check (PHT)", "⏸️ Paused", "daily budget reached", delta_color="off")
    elif pd.notna(lp.ts):
        c[2].metric("🐦 Last X check (PHT)", pht(lp.ts),
                    f"{int(lp.posts or 0)} new posts from {int(lp.calls)} searches", delta_color="off")
    st.caption(f"X is searched at most every {config.X_EVERY_MIN} min, and only for posts newer than the last "
               "search. Usually 0 new posts means all is quiet.")
    susp = q("SELECT key, suspended_reason FROM x_query WHERE suspended")
    for r in susp.itertuples():
        st.warning(f"⚠️ Search **{r.key}** is suspended: {r.suspended_reason}")

    posts = q("""SELECT p.query_key AS search, p.created_at FROM x_post p
                 WHERE p.kind = 'complaint' AND p.created_at >= :since""", since=now - timedelta(hours=24))
    if posts.empty:
        st.caption("No matching complaints in the last 24 hours.")
        return
    posts["hour (PHT)"] = (pd.to_datetime(posts.created_at) + PHT).dt.floor("h")
    hourly = posts.groupby(["hour (PHT)", "search"]).size().reset_index(name="posts")
    chart = alt.Chart(hourly).mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=64)).encode(
        x=alt.X("hour (PHT):T", title=None, axis=alt.Axis(grid=False)),
        y=alt.Y("posts:Q", title="posts per hour", axis=alt.Axis(gridColor="#e7e7e7")),
        color=alt.Color("search:N", title="Search", legend=alt.Legend(orient="top")),
        tooltip=["search", alt.Tooltip("hour (PHT):T", format="%b %d %H:00"), "posts"],
    ).properties(height=260)
    st.altair_chart(chart, width="stretch")
    with st.expander("Table view"):
        st.dataframe(hourly.sort_values("hour (PHT)", ascending=False), hide_index=True, width="stretch")
    x_context(now)


def x_context(now):
    """What the complaints are about: aggregate themes per search + a link to see them on X itself."""
    from sqlalchemy.orm import Session
    from outagewatch import xsearch
    with Session(_engine()) as s:
        queries = {qq.key: qq for qq in xsearch.load_queries(s) if qq.kind == "complaint"}
    posts = q("""SELECT p.query_key, p.created_at, p.text, e.name AS institution FROM x_post p
                 LEFT JOIN entity e ON e.id = p.entity_id
                 WHERE p.kind = 'complaint' AND p.created_at >= :since""", since=now - timedelta(hours=24))
    rows = []
    for key, g in posts.groupby("query_key"):
        last_hour = g[pd.to_datetime(g.created_at) >= now - timedelta(hours=1)]
        rows.append({
            "Search": key,
            "Institution": g.institution.dropna().iloc[0] if g.institution.notna().any() else "all (rail-wide)",
            "Last hour": len(last_hour), "Last 24h": len(g),
            "Mostly about": ", ".join(f"{k} ({n})" for k, n in xsearch.themes(list(g.text))) or "-",
            "See posts": xsearch.web_search_url(queries[key].text) if key in queries else None,
        })
    if rows:
        st.markdown("**What the complaints are about (last 24 hours)**")
        st.dataframe(pd.DataFrame(rows).sort_values("Last hour", ascending=False), hide_index=True, width="stretch",
                     column_config={"See posts": st.column_config.LinkColumn(display_text="open on X")})
        st.caption("Themes are counted across all matching posts. The link opens the same search on X, "
                   "where the posts are shown by X itself.")
    if config.SHOW_POSTS and not posts.empty:  # operator-only (local .env); never on the public app
        with st.expander("🔒 Matching posts (operator view, this computer only)"):
            v = posts.sort_values("created_at", ascending=False).copy()
            v["time (PHT)"] = v.created_at.map(pht)
            st.dataframe(v[["time (PHT)", "query_key", "text"]], hide_index=True, width="stretch")


live()
