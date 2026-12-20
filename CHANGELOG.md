# Changelog

Version numbers: MAJOR.MINOR.PATCH.
- **MAJOR:** a new design or data model.
- **MINOR:** new features or signals.
- **PATCH:** fixes and wording.

Each version is a git tag (`v2.1.0`). See [docs/RELEASING.md](docs/RELEASING.md).

## 2.3.2 (2026-12-20)

- The BSP participant lists are now checked once a month instead of weekly, with a conditional request: a file
  that hasn't changed answers "304 Not Modified" and isn't downloaded. Validators are kept in
  `institution_sources.csv`.
- The README and the About tab now say how the lists are fetched (six known public files, no crawling, honest user
  agent, stops on refusal) and that we stop if the BSP asks.

## 2.3.1 (2026-12-18)

**One list instead of three views of the same reports**
- "All banks and e-wallets we track" (renamed from "Everything we watch") now shows, for each institution:
  - its alert, or "No alert"
  - its problem reports in the last 24 hours, with a trend line
  - when it peaked, if it reached the alert level
- The separate "Problem reports on X" table is gone.

**Plainer wording**
- "No alert" instead of "No signals".
- "in 24 h" instead of "today": the count is for the last 24 hours, not since midnight.
- "Limited coverage" moved from the rows to the tooltip and the institution's own view ("👀 Watched: …").
- The summary says what "no problems" is based on.
- The news heading says "last 3 days".
- A shorter intro under the title: one line plus the disclaimer.

**Your bank or e-wallet**
- "What people report" and "Payment system named in the reports" moved here, per institution, instead of one
  summary for all institutions.
- The hourly chart's dashed line is the institution's own alert level.
- Fixed: an institution with an open alert showed its details without the alert. A new test checks it.

## 2.3.0 (2026-12-17)

A review of the whole page from the point of view of users, designers, data scientists, engineers, regulators, the
media and data privacy.

**Easier to read**
- Common names everywhere: BPI, Metrobank, RCBC, China Bank, PCHC. The official name is in the tooltip.
- "Your bank or e-wallet" is right under the summary.
- Plainer summary: "2 of 17 may be having problems now".
- The safety line stands on its own.
- "No signals" uses a grey dot: it is not a guarantee that everything works.
- "What people report" is a plain list.
- History is phone-friendly: start, end and duration, plus a CSV download.
- About and Websites fit a phone screen.

**The real alert rule**
- The X table shows each institution's real alert level: 8 reports an hour, or 3 times its usual rate if that is
  higher.
- A very busy hour shows as "40+".

**Links and contact**
- Each alert has its own link (`?alert=<id>`), for sharing and citing.
- About now has how to cite, a link to the information protocol, and corrections through GitHub Issues. Communication is one-way, with no contact address.
- Active alerts are grouped by source:
  - official notices and news
  - emerging from posts on X (not confirmed)
  - our website checks
- "What people report" also shows a payment system (InstaPay, PESONet, QR Ph), counted only when posts name it.
- More disclaimers where people meet the data without the header:
  - every alert card carries a small "unofficial" tag, so screenshots keep the context
  - shared alert links
  - an institution with no problems ("not a guarantee")
  - the X table ("posts by the public, not verified one by one")
  - the CSV download
  - About: what the page is not (no meaning for financial health, not advice, as is) and trademarks
- The Filipino version says it's under construction: AI-translated, not yet checked line by line.

**Privacy**
- A privacy notice in About.
- The public page no longer links to people's posts on X; admin only.
- After the retention period, post ids are replaced by a one-way code and dropped from old trial reports.
- The admin tab masks numbers, emails and @handles in post text.

**Website checks are supporting evidence only**
- A website that doesn't answer never opens an alert by itself. With a notice, news or report spike, it makes the
  alert "confirmed".
- The Websites view moved to the admin tab.
- "Limited coverage" now depends only on X searches and official notices.

**Reliability**
- A search that keeps filling up is no longer suspended when the AI says most of its posts are real service
  problems: that is an outage, exactly when the search matters.
- New `watchdog` command and hourly workflow: it fails, and GitHub emails you, when no run has finished in
  60 minutes.
- New `tests` workflow: runs the tests on every push, and the pipeline tests on a real Postgres.

## 2.2.5 (2026-12-17)

- The PNB, Security Bank and EastWest X searches are looser, in the same way as BDO and UnionBank. Claude's labels screen out unrelated posts.
  - PNB: "pnb" plus a banking word, without India or Punjab.
  - Security Bank: "securitybank" or "security bank".
  - EastWest: "eastwest" or its official account.

## 2.2.4 (2026-12-17)

- The BDO and UnionBank X searches are looser. The old exact phrases found no posts in 24 hours; the owner checked on x.com how people actually write about them.
  - BDO: "bdo" plus a banking word (app, online, ATM, transfer, InstaPay, Unibank), without the accounting firm.
  - UnionBank: "unionbank" as one word, without India.
- Claude's labels still screen out unrelated posts, and a search that keeps hitting the 10-post cap is suspended automatically.

## 2.2.3 (2026-12-17)

- The Maya X search was 544 characters, over X's 512 limit, so it was suspended automatically. It's now 495.
- A new test checks that every enabled search fits the limit.

## 2.2.2 (2026-12-17)

**"Problem reports on X" is now a compact table**
- One line per institution: a 24-hour trend line on a shared scale (the dotted top is the alert level), and "busiest hour vs. alert level" (e.g. "3 of 8").
- It fits a phone screen.
- The per-institution chart in "Your bank or e-wallet" has the dashed alert line.

**Wording**
- Singular and plural counts ("1 report").

## 2.2.1 (2026-12-17)

**Fix: collector runs failing (8:00 PM PHT onwards)**
- The alert-text stamp could be longer than its database column (32 characters). Postgres rejects that, so the whole run failed.
  - It happened once an alert was marked a false alarm.
  - The same bug would have hit any "confirmed" alert, and any alert text written by AI.
- Stamps are now at most 20 characters, and a test checks this.
- Advisory links are trimmed to fit their column.

**Fix: list refresh**
- The weekly refresh no longer rewrites (and commits) the sources file when nothing changed.

**Private trial**
- With `OW_VIEWER_PASSWORD` set in Streamlit Secrets, only people with the password can open the app.
- A link with `?k=<password>` opens it directly.
- A "trial version" notice is shown.
- To go public, remove the secret.

## 2.2.0 (2026-12-17)

**Dashboard**
- Small line charts of problem reports per hour for each institution, with a dashed "alert level" line.
  People can see there are reports even when there isn't an alert.
- Coverage labels:
  - Rows say "limited coverage" where we can't search X, or can't read the website or notices.
  - The summary says "in the sources we monitor".
  - The About tab has a table of what we can see for each institution.

**X searches**
- Switched on for Maya, PNB, Security Bank, RCBC, China Bank, EastWest, GoTyme and MariBank.

**Accuracy trial**
- A daily trial report (`trial-report`, workflow at 08:00 PHT), shown in admin → Trial.
- `replay --days 14` re-runs the report rule offline with other thresholds.
- `docs/trial-log.md`.

**Fixes**
- The `x-plan` and `ai-status` commands crashed after the 2.1.0 change.
- X search skipped every other run. Runs arrive every 13–16 minutes, so a run 14½ minutes after the last
  one counted as "too soon". It now allows 3 minutes of slack, and there's still at most one search per run.
- The admin tab shows the budget limits that are actually in force, taken from the trial report.

## 2.1.3 (2026-12-17)

- The page opens in English. Filipino appears only when chosen with the toggle or linked with `?lang=fil`.

## 2.1.2 (2026-12-17)

**Fix: robots.txt wildcards are now obeyed**
- Problem: Python's built-in reader ignored `*` and `$` in rules. It took BDO's `Disallow: */search-results?q=*` to mean everything was allowed.
- Fix: our own reader follows RFC 9309, including those wildcards. It picks the right group of rules for our bot, and its longest-match rule decides.
- Each site's `Crawl-delay` is honoured when it's longer than our own spacing.
- Rechecked: all 31 current URLs are allowed.

## 2.1.1 (2026-12-17)

- Website checks can be "headers only" (`mode: head` in targets.yaml): they never download the page or file.
- PNB and UnionBank homepages refuse automated clients, so each is now checked through another public
  link on its own site, headers only:
  - PNB: the downloadable-forms page.
  - UnionBank: a public PDF.
- Security Bank, BancNet and BDO also refuse those links, so they stay unchanged.

## 2.1.0 (2026-12-17)

**Alert lifecycle**
- An alert ends when its signals stop:
  - Notices and news count for 6 hours.
  - Reports count while they are still elevated.
  - A newer "service is back" notice or news story ends the alert early.
- Ended alerts go to an archive that says why they ended. It never says "resolved" or "fixed".

**Institutions**
- Official BSP participant lists for InstaPay, PESONet, QR Ph P2P/P2M, Bills Pay PH and eGovPay (as of 31 Oct 2026). Rails are shown only from these lists.
- Weekly refresh of the lists:
  - It compares each file and reads its "as of" date locally first.
  - Claude reads a list only when that list has a newer date.

**Dashboard**
- Phone-first redesign:
  - A summary box at the top.
  - A compact list that gives the reason in words for each institution.
  - A one-line data-freshness indicator.
  - A calm colour theme.
- Admin tab:
  - A Health section showing which parts are failing and how many times in a row.
  - A list of the websites we can't read.
- A version number is shown in the footer and the admin tab, and in the collector log.

## 2.0.0 (2026-12-17)

**Social media first.** Problem reports on X are the main signal, and website checks are secondary.

**AI step (Claude)**
- It labels posts and news, telling real problems apart from noise and attributing each one to an institution.
- It writes the alert text in English and Filipino.
- It has its own daily and monthly budgets.
- It never decides whether an alert exists.

**Other changes**
- Philippine news RSS from 10 outlets.
- A public information protocol (`docs/public-information-protocol.md`): fixed levels, banned wording, corrections that stay visible.
- A password-protected admin tab (`?admin=1`) with costs, runs, searches, AI calls and raw items.
- Post text is blanked after 30 days.

## 1.x (2026-12-15 to 2026-12-16)

The first public version:
- website uptime checks
- official advisories
- X complaint counts with cost guards
- GitHub Actions + Neon + Streamlit Community Cloud
