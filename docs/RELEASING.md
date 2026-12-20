# Releasing and deploying

There is no separate deploy step: **a push to `main` is a deploy.**
- **Streamlit Community Cloud** redeploys the dashboard within about a minute.
- **GitHub Actions** (`collect.yml`, `institutions.yml`) uses the new code on its next run. That is within 15 minutes for the collector and the next Monday for the list refresh.

## Every release

```bash
# 1. Tests (offline; they never call X or Claude)
.venv/Scripts/python -m pytest -q

# 2. Optional: look at it locally
.venv/Scripts/streamlit run streamlit_app.py          # add ?admin=1 for the admin tab

# 3. Bump the version in outagewatch/__init__.py and add a CHANGELOG.md entry

# 4. Check for secrets before anything leaves this PC
git status                      # .env, .neon, X-app-keys.txt, data/, secrets.toml must NOT appear
git diff --cached | grep -nE "sk-ant-|github_pat_|npg_|neon.tech"   # must print nothing

# 5. Commit, tag, push
git add -A
git commit -m "v2.1.0: <what changed>"
git tag v2.1.0
git push origin main --tags
```

## After pushing

1. **Actions tab → collect → Run workflow.** This starts a run right away instead of waiting. In the "Show settings" step, check that it says `ANTHROPIC_API_KEY secret present: true`.
2. **Open the app with `?admin=1`.**
   - Under Health, everything should be 🟢 or explained.
   - The footer shows the new version.
   - The first line of the latest run's note says `v2.1.0`.
3. **If you changed `requirements.txt`,** Streamlit reinstalls the packages. If the app shows an error, open the app's "Manage app" logs.

## Rolling back

```bash
git revert <commit>   # or: git revert v2.1.0..HEAD
git push origin main
```

Database changes only ever add tables or columns (`db._ADDED_COLUMNS`), so older code still runs on a newer database.

## Secrets and settings (set once)

| Where | Name | What |
|---|---|---|
| GitHub → Settings → Secrets → Actions | `OW_DATABASE_URL` | Neon connection string |
| GitHub secret | `ANTHROPIC_API_KEY` | Claude (AI step, list refresh) |
| GitHub secret | `OW_X_BEARER_TOKEN` | X API |
| GitHub variable | `OW_X_MODE` | `live` to search X |
| GitHub variables (optional) | `OW_AI_MODE`, `OW_*_BUDGET_USD` | Turn AI off; change budgets |
| Streamlit → App → Settings → Secrets | `OW_DATABASE_URL`, `OW_ADMIN_PASSWORD` | Dashboard |
| cron-job.org | job 1, with the GitHub PAT | Starts `collect` every 15 min |
| cron-job.org | job 2, with the same PAT | Starts `trial-report` daily at 08:00 PHT (see below) |

## Workflows that run on their own

- **tests:** on every push. It runs the tests, and the pipeline tests again on a throwaway Postgres. A red run
  means don't deploy.
- **watchdog:** hourly, on GitHub's own schedule. It fails, and GitHub emails you, when no collector run has
  finished in 60 minutes.
- **institutions:** monthly (the 2nd, 06:17 PHT). It refreshes the BSP lists with conditional requests.
- **Scheduled workflows get switched off:** GitHub disables them after 60 days without repository activity.
  Push something, or re-enable them in the Actions tab, if that happens.
- **Your cron-job.org token** (fine-grained PAT) has an expiry date. Renew it before then, or collect stops,
  and the watchdog will tell you.

## cron-job.org jobs

Both jobs send a `POST` to GitHub, which starts the workflow. They differ only in the workflow file name and the schedule.

| Setting | Value |
|---|---|
| URL | `https://api.github.com/repos/delgadokp92/ph-payments-outage-monitor/actions/workflows/<file>/dispatches` (`collect.yml` or `trial.yml`) |
| Method | POST |
| Headers | `Authorization: Bearer <your github_pat_...>` · `Accept: application/vnd.github+json` · `X-GitHub-Api-Version: 2022-11-28` · `Content-Type: application/json` |
| Body | `{"ref":"main"}` |
| Schedule | collect: every 15 minutes · trial: every day at 08:00, time zone Asia/Manila |
| Success | HTTP 204 (no content) |

## One-off operator commands

```bash
python -m outagewatch false-alarm <id> "<public reason>"   # correct a wrong alert (stays visible)
python -m outagewatch institutions-refresh                  # refresh the BSP lists now
python -m outagewatch ai-status                             # AI settings and spend
python -m outagewatch watchdog                              # has a run finished in the last 60 min?
python -m outagewatch trial-report [--day YYYY-MM-DD]       # accuracy-trial report (daily workflow does this)
python -m outagewatch replay --days 14 --thresholds 6,8,10 # what other alert thresholds would have done
python -m outagewatch --version
```
