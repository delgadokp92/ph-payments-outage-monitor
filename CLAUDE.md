# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Purpose

This is a public, unofficial monitor of problems in the Philippine retail payment system (InstaPay, PESONet, QR Ph,
bank and e-wallet transfers, apps). The **main signal is social media** (X, by API; more open sources later).
Supporting signals are Philippine news RSS, the institutions' own advisories and official X accounts, and, as a
secondary signal, uptime checks of their public websites. Only public information is used, and everything must be
safe to show publicly. It's a personal, non-commercial project. The audience is the public first, then regulators
and journalists. All public text follows `docs/public-information-protocol.md`: read it before changing any
wording, levels or AI prompts.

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
.venv/Scripts/python -m outagewatch watchdog              # exit 1 if no run finished in 60 min (hourly workflow)
.venv/Scripts/python -m outagewatch ai-status              # AI settings + spend; never calls Claude
.venv/Scripts/python -m outagewatch false-alarm <id> "reason"  # public correction (kept visible)
.venv/Scripts/python -m outagewatch trial-report --day 2026-12-20  # accuracy-trial report for one PHT day (default yesterday)
.venv/Scripts/python -m outagewatch replay --days 14 --thresholds 6,8,10  # re-run the alert rule on stored data, offline
.venv/Scripts/python -m outagewatch institutions-import    # BSP participant-list PDFs -> institutions.csv (Claude)
.venv/Scripts/python -m outagewatch institutions-refresh  # monthly: conditional download of the lists, re-read only if changed
.venv/Scripts/python -m outagewatch institutions-match     # suggest official_name values for targets.yaml
.venv/Scripts/streamlit run streamlit_app.py               # dashboard on :8501 (?lang=fil, ?admin=1)
```

With no `OW_DATABASE_URL`, everything uses `data/outagewatch.db` (SQLite). Production uses Postgres. A plain `postgresql://` URL is rewritten to psycopg 3. All settings are `OW_*` env vars in `outagewatch/config.py`. A git-ignored `.env` is also read (see `.env.example`); that is where the X token goes. `tests/conftest.py` makes tests ignore `.env` and keeps X and AI off, so tests can never spend money (Claude is `FakeLLM` in `tests/test_ai_news.py`). There is no linter. `.github/workflows/tests.yml` also runs `tests/test_ai_news.py` on a throwaway Postgres (`OW_TEST_PG_URL`), because SQLite doesn't enforce column sizes and production does. On Windows, set `PYTHONIOENCODING=utf-8` before printing status emoji or entity names.

## Architecture

The design is free-tier friendly. **The collector is a one-shot command started by an external scheduler** (`.github/workflows/collect.yml`, cron every 15 min), not a resident process. **The Streamlit app only reads the DB.** It never fetches websites, so viewers can't generate traffic to bank sites.

**Collector run** (`collect.run_once`):
1. Sync `targets.yaml` into the DB. Removed entries are deactivated, never deleted.
2. Fetch every active target and every `news.yaml` feed in one polite pass, writing one `Check` per target and new `NewsItem`s.
3. `detect.mark_self_suspect`.
4. X search (`xsearch.run`).
5. AI labels (`ai.run`).
6. `detect.update_incidents`, which sets the status, the public `level` and the `evidence` JSON.
7. AI public text (`ai.refresh_public_text`).
8. Retention (`OW_RETENTION_DAYS`, 30): blank raw post text, replace post ids with `"h" + sha256(id)[:31]` (and `ai_label.item_id` to match), and drop `sample_post_ids` from older trial reports.

The X and AI steps are wrapped so their failures never stop uptime monitoring or detection. Hosts are fetched in parallel threads, but each host's URLs stay on one thread, so the per-host spacing holds. DB writes stay on the main thread.

**Polite fetching** (`fetch.py`). This is the user's standing rule. The fetcher obeys robots.txt, spaces requests to the same host `OW_PER_HOST_DELAY` apart, and treats 403/429 or a WAF block page as `blocked`. After that it leaves the host alone for the rest of the run. Never add retries, proxies, UA rotation or a headless browser to get around a refusal. The user agent identifies the project via `OW_CONTACT_URL` and never uses a personal email.

**Check states** (`uptime.classify`): `up`, `slow` (> `OW_SLOW_MS`), `down` (timeout, connection error, 5xx), `blocked`, `error` (4xx, or a broken TLS chain on their side, e.g. BancNet's), `skipped` (robots). Website checks are **supporting evidence only** (owner's decision, 2026-12-17): `down` never opens an incident by itself; with an advisory, news or a spike it makes it `confirmed`. The Websites view is admin-only. `blocked`, `error` and `skipped` are shown as "no usable data" and never open or close anything. Keep that separation: a site that dislikes bots is not an outage.

**Detection** (`detect.py`, whose docstring has the rules). An entity is `suspected` on a report spike alone. It becomes `confirmed` when a non-baseline outage advisory from the same entity also appeared within `OW_ADVISORY_WINDOW_H`. It is `reported` when there's an unplanned outage advisory but the checks are fine; app and rail problems are invisible to website checks. It is `resolved` when no live signal is left. Notices and news count for `OW_ADVISORY_WINDOW_H` (6 h). Reports count while the last hour still has `OW_X_SPIKE_HOLD` of them. A newer "restored" notice or news story closes the incident early. Resolved alerts stay on the front page for `OW_RECENT_RESOLVED_H` with a public reason; see "Lifecycle" in the detect.py docstring. If more than `OW_SELF_FAIL_PCT`% of judged targets are down in one run, the monitor blames its own network (`Run.self_suspect`). That run is then excluded from detection and from `recent_checks`. The dashboard shows a "possible rail-wide issue" banner when at least `OW_NETWORK_MIN_ENTITIES` institutions are affected at once.

**AI step** (`ai.py`). This is a fixed processing step, not a free-roaming agent.
- **Labelling:** Claude Haiku labels new X posts and keyword-prefiltered news headlines (`news.hint`) into `ai_label`: category, institution (a tracked entity key, `rails`, or other), channels, symptoms, language, a personal-info flag, confidence, and a scrubbed summary. Raw rows are never changed.
- **Public text:** Claude Sonnet writes the English/Filipino text per incident from its evidence. Server-side refusal fallbacks are on. The text must pass `protocol.check`, or `protocol.template` is published instead.
- **Who decides alerts:** the AI **never decides whether an alert exists**. `detect.py` does, using the AI labels. Unlabelled posts count as before, so detection works with AI off.
- **Guards:** a daily/monthly budget checked before every call against the `ai_call` ledger; any API error stops AI for the run; posts are sent as JSON data under a fixed output schema. Bump `LABEL_PROMPT_VERSION` or `EXPLAIN_PROMPT_VERSION` when you change a prompt.

**Public information protocol** (`protocol.py` + `docs/public-information-protocol.md`, change them together):
- **Levels:** the only status phrases allowed. The level is picked from the evidence, strongest first.
- **Banned wording:** nothing about financial health, no handles or long numbers, no links, no alarm words.
- **Length limits** on headlines and explanations.
- **Safety line:** the OTP safety line is always added by the UI, never left to the AI.
- **False alarms:** they stay visible with a public reason. After one, reports alone can't reopen an alert for `OW_FALSE_ALARM_QUIET_H`.

**Institutions** (`institutions.py`):
- **Source:** the official BSP participant-list PDFs (InstaPay, PESONet, QR Ph P2P/P2M, Bills Pay, eGovPay).
- **Access:** bsp.gov.ph's robots.txt asks automated readers other than search engines to stay out. The owner allows one narrow exception (2026-12-17, narrowed 2026-12-20): one *conditional* request (If-None-Match / If-Modified-Since, validators kept in `institution_sources.csv`) for each of the six known PDFs, once a month, with an honest user agent and no retries. It is disclosed in the README and the About tab, with a promise to stop if the BSP asks. A refusal stops the refresh. Nothing else on that site is fetched and no links are followed; never add a browser workaround or raise the frequency.
- **Monthly refresh:** `institutions-refresh`, run by `.github/workflows/institutions.yml` (the 2nd of each month, 06:17 PHT). A 304 answer means unchanged and nothing is downloaded; Claude re-reads a list only when its file changed and its as-of date is newer; the workflow then commits the CSVs.
- **Import:** Claude extracts the names into the committed `institutions.csv` and `institution_sources.csv` (URL, file hash, the list's as-of date).
- **Rails shown:** a tracked entity's rails come **only** from that CSV, via `official_name` in `targets.yaml`. The `rails:` keys in targets.yaml are ignored.

**News** (`news.py`, `news.yaml`): RSS headlines are read every run with the polite fetcher. The first read of each feed is history. Only headlines with both a payments/institution term and a problem term go to the AI. A headline the AI labels a service problem for an entity counts like an unplanned advisory: it opens a "reported" incident at level `in_news`.

**Advisories** (`advisories.py`): items come from RSS/Atom or from page links with at least 12 characters of text. Outage relevance (`OUTAGE_RE`, which includes some Filipino terms), planned versus unplanned (`PLANNED_RE`) and affected channels are judged from the **title only**. The first read of each advisory target is a baseline (`is_baseline`, history), so old posts never alert.

**Targets** (`targets.yaml`): `name` is the short name people use (BPI, Metrobank), shown on the page; `official_name` is the legal name on the BSP lists (tooltip). its header records, per site, what was probed and why entries are in or out. Read it before adding sites.
- **`ph_only: true`** is for sites that time out from US datacenters but work from the PH (BDO). Cloud runs (`config.IN_CLOUD`) record `skipped` for them without fetching. Without it, they cause false "Suspected" alerts about a named bank; that happened once, on 2026-12-16.
- **Advisory `mode`:** the default `links` treats new links as items. `maintenance` is for pages that list schedules as text, such as BPI's: new text lines become one planned advisory per run, using the line hashes in `Target.snapshot`.
- Only pages readable without a browser are added. JS-rendered pages read as empty.
- `aliases` help the AI and the news filter attribute posts. The `rails` entity (kind `rail`, no website) collects rail-wide problems.

**Maintenance redirects:** when an uptime target redirects to a maintenance-looking path, its state is `maintenance`, which is in `FAILING`.

**Schema changes:** `create_all` never alters existing tables. When you add a column to an existing table, also append it to `db._ADDED_COLUMNS`, because Neon already has the tables.

**X (Twitter)** (`xsearch.py`, `x_queries.yaml`). This is a paid pay-per-use API, so every change here is a cost decision. It stays off unless `OW_X_MODE=live` and a token is set. The guards listed in the module docstring are deliberate; don't loosen them without the user's say-so. The main ones:
- a daily and monthly budget, checked *before* each request against its worst case, using our own `x_call` ledger
- `max_results` 10, no pagination, no backfill (the first request uses `start_time`, then `since_id`)
- **no expansions or user fields**, because user objects are billed separately. Official posts are attributed via `author_id` → `Entity.x_user_id`, looked up once through `/2/users/by`.
- a query that keeps hitting the cap is suspended as too broad, unless the AI labelled most of its recent posts as service problems (an outage, when the search matters most)
- any HTTP error stops X for that pass, with no retry

There are two kinds of query:
- **`official`**: built automatically from `x:` handles in `targets.yaml`, excluding retweets and replies. Handles are only added when linked from the institution's own site; never guess one. Outage-related official posts become `Advisory` rows with `target_id = NULL`.
- **`complaint`**: one per institution in `x_queries.yaml`. They're stored as counts for spike detection (`detect.complaint_spike`), and individual people's posts are never shown on the public dashboard. Several names collide with other things on X: PNB and Union Bank with India, Maya with the first name, BDO with the accounting firm and "down payment", MariBank with Singapore. The queries work around this. A new query is enabled only after the user has watched its volume on x.com.

## Releases

Semver lives in `outagewatch/__init__.py`; every release gets a `CHANGELOG.md` entry and a git tag. `docs/RELEASING.md` has
the checklist, the workflows that run on their own (GitHub disables schedules after 60 days without activity; the
cron-job.org PAT expires) and the watchdog. Before every push to the public repo: check `git ls-files` and the diff for
tokens and Neon hosts, and ask the owner first.

## Accuracy trial (2026-12-17 to 12-31) and going public

- `.github/workflows/trial.yml` runs `trial-report` and `replay --days 14` daily at 08:00 PHT (cron-job.org job 2;
  GitHub's cron is the backup). Reports are stored in the DB; `docs/trial-log.md` records changes made during the trial.
- The review is done locally with Claude Code on 12-31: the 14 daily reports, GitHub run history, a comparison with news,
  a hand check of AI labels, and `replay`. It ends in a go/no-go.
- Go-live criteria: runs arrive steadily; real outages that made the news showed up; false alarms are rare and explained;
  labels look right; spend stays under $3/day.
- While `OW_VIEWER_PASSWORD` is set in Streamlit Secrets, the whole app is behind a viewer password. **Going public means
  removing it.**
- Any public mention of the monitor (e.g. the owner's GitHub profile README) carries the standard disclaimers: unofficial,
  public information only (no supervisory or non-public data), no individual posts, not affiliated with the BSP or any
  tracked institution, not an official status source.

## Hosting plan (all free tiers)

- **GitHub Actions** runs the collector. It's free only in a public repo. Runs can start late, and schedules are disabled after 60 days without repo activity; the dashboard warns when the last run is over 30 min old. Runners are in US datacenters, so results can differ from a check made inside the PH.
- **Neon Postgres.** The free plan has a monthly compute-hours limit, which is why the cron runs every 15 min rather than 5.
- **Streamlit Community Cloud** hosts the dashboard. Put `OW_DATABASE_URL`, `OW_ADMIN_PASSWORD` and (during the trial) `OW_VIEWER_PASSWORD` in the app's Secrets (see `.streamlit/secrets.toml.example`).
  - The page layout and phone use: the page is "centered" for phones and comes in English/Filipino (`?lang=fil`).
  - The Admin tab appears with `?admin=1` and is password-protected. It shows costs, runs, X searches, AI calls, raw items with their labels, and technical incident details.
  - The public tabs never show costs, post text or usernames.
- **Scheduling:** cron-job.org starts the workflow every 15 min via `workflow_dispatch`, using a fine-grained PAT scoped to this repo's Actions. GitHub's own cron is unreliable here and is only a backup. A second cron-job.org job starts `trial.yml` daily. `.github/workflows/watchdog.yml` uses GitHub's own hourly cron on purpose (it must not depend on cron-job.org) and fails, so GitHub emails the owner, when no run finished in 60 min. `ANTHROPIC_API_KEY` is a repo secret; X budgets are repo variables ($3/day, $30/month). The repo must stay public: a private repo's free Actions minutes (2,000/month) are less than the collector needs (~2,900).
