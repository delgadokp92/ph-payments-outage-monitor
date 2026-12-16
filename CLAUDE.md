# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Purpose

This is a public, unofficial monitor of outages in the Philippine retail payment system (InstaPay, PESONet, QR Ph, bank and e-wallet transfers, online banking). It uses **public signals only**: uptime checks of institutions' public websites, plus the advisories they post. It is a personal, non-commercial project; no non-public data of any kind is used, and everything here must be safe to show publicly. Internal transaction data was ruled out anyway: it only shows an outage after the fact.

## Commands

```bash
.venv/Scripts/python -m pytest -q                          # all tests, offline (httpx.MockTransport), ~2s
.venv/Scripts/python -m pytest -q -k blocked               # single test
.venv/Scripts/python -m outagewatch collect                # one collector run (sync targets, poll, detect)
.venv/Scripts/python -m outagewatch probe https://x.ph/    # classify one URL, no DB
.venv/Scripts/python -m outagewatch sync-targets           # load targets.yaml into the DB
.venv/Scripts/python -m outagewatch loop --every 15        # local stand-in for the cron
.venv/Scripts/python -m outagewatch x-plan                 # print X queries + worst-case cost; never calls X
.venv/Scripts/python -m outagewatch x-resume <key>         # un-suspend an X query after tightening it
.venv/Scripts/streamlit run streamlit_app.py               # dashboard on :8501
```

With no `OW_DATABASE_URL`, everything uses `data/outagewatch.db` (SQLite). Production uses Postgres. A plain `postgresql://` URL is rewritten to psycopg 3. All settings are `OW_*` env vars in `outagewatch/config.py`. A git-ignored `.env` is also read (see `.env.example`); that is where the X token goes. `tests/conftest.py` makes tests ignore `.env` and keeps X off, so tests can never spend money. There is no linter. On Windows, set `PYTHONIOENCODING=utf-8` before printing status emoji or entity names.

## Architecture

The design is free-tier friendly. **The collector is a one-shot command started by an external scheduler** (`.github/workflows/collect.yml`, cron every 15 min), not a resident process. **The Streamlit app only reads the DB.** It never fetches websites, so viewers can't generate traffic to bank sites.

**Collector run** (`collect.run_once`): sync `targets.yaml` into the DB (removed entries are deactivated, never deleted) → fetch every active target → write one `Check` per target → `detect.mark_self_suspect` → `detect.update_incidents`. Hosts are fetched in parallel threads, but each host's URLs stay on one thread, so the per-host spacing holds. DB writes stay on the main thread.

**Polite fetching** (`fetch.py`). This is the user's standing rule. The fetcher obeys robots.txt, spaces requests to the same host `OW_PER_HOST_DELAY` apart, and treats 403/429 or a WAF block page as `blocked`. After that it leaves the host alone for the rest of the run. Never add retries, proxies, UA rotation or a headless browser to get around a refusal. The user agent identifies the project via `OW_CONTACT_URL` and never uses a personal email.

**Check states** (`uptime.classify`): `up`, `slow` (> `OW_SLOW_MS`), `down` (timeout, connection error, 5xx), `blocked`, `error` (4xx, or a broken TLS chain on their side, e.g. BancNet's), `skipped` (robots). **Only `down` can open an incident.** `blocked`, `error` and `skipped` are shown as "no usable data" and never open or close anything. Keep that separation: a site that dislikes bots is not an outage.

**Detection** (`detect.py`, whose docstring has the rules). An entity is `suspected` when any uptime target is `down` `OW_DOWN_CONSECUTIVE` times in a row. It becomes `confirmed` when a non-baseline outage advisory from the same entity also appeared within `OW_ADVISORY_WINDOW_H`. It is `reported` when there's an unplanned outage advisory but the checks are fine; app and rail problems are invisible to website checks. It is `resolved` when no `down` result appears in the last `OW_UP_CONSECUTIVE` checks. If more than `OW_SELF_FAIL_PCT`% of judged targets are down in one run, the monitor blames its own network (`Run.self_suspect`). That run is then excluded from detection and from `recent_checks`. The dashboard shows a "possible rail-wide issue" banner when at least `OW_NETWORK_MIN_ENTITIES` institutions are affected at once.

**Advisories** (`advisories.py`): items come from RSS/Atom or from page links with at least 12 characters of text. Outage relevance (`OUTAGE_RE`, which includes some Filipino terms), planned versus unplanned (`PLANNED_RE`) and affected channels are judged from the **title only**. The first read of each advisory target is a baseline (`is_baseline`, history), so old posts never alert.

**Targets** (`targets.yaml`): its header records, per site, what was probed and why entries are in or out. Read it before adding sites.
- **`ph_only: true`** is for sites that time out from US datacenters but work from the PH (BDO). Cloud runs (`config.IN_CLOUD`) record `skipped` for them without fetching. Without it, they cause false "Suspected" alerts about a named bank; that happened once, on 2026-12-16.
- **Advisory `mode`:** the default `links` treats new links as items. `maintenance` is for pages that list schedules as text, such as BPI's: new text lines become one planned advisory per run, using the line hashes in `Target.snapshot`.
- Only pages readable without a browser are added. JS-rendered pages read as empty.
- The `rails` values are unverified, so the dashboard hides that column (`RAILS_VERIFIED`).

**Maintenance redirects:** when an uptime target redirects to a maintenance-looking path, its state is `maintenance`, which is in `FAILING`.

**Schema changes:** `create_all` never alters existing tables. When you add a column to an existing table, also append it to `db._ADDED_COLUMNS`, because Neon already has the tables.

**X (Twitter)** (`xsearch.py`, `x_queries.yaml`). This is a paid pay-per-use API, so every change here is a cost decision. It stays off unless `OW_X_MODE=live` and a token is set. The guards listed in the module docstring are deliberate; don't loosen them without the user's say-so. The main ones:
- a daily and monthly budget, checked *before* each request against its worst case, using our own `x_call` ledger
- `max_results` 10, no pagination, no backfill (the first request uses `start_time`, then `since_id`)
- **no expansions or user fields**, because user objects are billed separately. Official posts are attributed via `author_id` → `Entity.x_user_id`, looked up once through `/2/users/by`.
- a query that keeps hitting the cap is suspended as too broad
- any HTTP error stops X for that pass, with no retry

There are two kinds of query:
- **`official`**: built automatically from `x:` handles in `targets.yaml`, excluding retweets and replies. Handles are only added when linked from the institution's own site; never guess one. Outage-related official posts become `Advisory` rows with `target_id = NULL`.
- **`complaint`**: one per institution in `x_queries.yaml`. They're stored as counts for spike detection (`detect.complaint_spike`), and individual people's posts are never shown on the public dashboard. Several names collide with other things on X: PNB and Union Bank with India, Maya with the first name, BDO with the accounting firm and "down payment", MariBank with Singapore. The queries work around this. A new query is enabled only after the user has watched its volume on x.com.

## Hosting plan (all free tiers)

- **GitHub Actions** runs the collector. It's free only in a public repo. Runs can start late, and schedules are disabled after 60 days without repo activity; the dashboard warns when the last run is over 30 min old. Runners are in US datacenters, so results can differ from a check made inside the PH.
- **Neon Postgres.** The free plan has a monthly compute-hours limit, which is why the cron runs every 15 min rather than 5.
- **Streamlit Community Cloud** hosts the dashboard. Put `OW_DATABASE_URL` in the app's Secrets (see `.streamlit/secrets.toml.example`).
