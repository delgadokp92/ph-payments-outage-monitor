# PH Payments Outage Monitor

An unofficial, experimental monitor of service disruptions in the Philippine retail payment system
(InstaPay, PESONet, QR Ph, bank and e-wallet transfers, online banking), built from **public signals only**:

- **Uptime checks.** Each institution's public website is checked every 15 minutes. The checks are polite: robots.txt is obeyed, there is one request per site per run, and a site that refuses automated visitors is left alone and shown as "blocked", never as "down".
- **Official advisories.** These come from institutions' websites and their official X accounts.
- **Complaint volume on X** (optional, paid API). Only hourly **counts** are shown; individual people's posts are never displayed.

**Suspected** means our checks could not reach a site, or complaints spiked. It does not prove that payments are failing. **Confirmed** needs two independent signals. This project is not affiliated with any bank, e-wallet, payment system operator or regulator.

## How it works

```
GitHub Actions (cron, every 15 min) → python -m outagewatch collect → Postgres ← Streamlit dashboard (read-only)
```

- `targets.yaml`: which institutions and URLs are checked.
- `x_queries.yaml`: X searches, each enabled only after its volume was checked by hand.
- `outagewatch/detect.py`: the rules that turn signals into incidents.

## Run locally

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt -r requirements-dev.txt
.venv/Scripts/python -m pytest -q                      # offline tests
.venv/Scripts/python -m outagewatch collect            # one run (SQLite in ./data by default)
.venv/Scripts/streamlit run streamlit_app.py
```

Settings are `OW_*` environment variables (see `outagewatch/config.py` and `.env.example`).

## Deploy (free tiers)

1. **Postgres:** create a free Neon database and copy its connection string.
2. **GitHub:** under Settings → Secrets and variables → Actions, add the secret `OW_DATABASE_URL`. To use X, also add the secret `OW_X_BEARER_TOKEN` and the variable `OW_X_MODE=live`. Then run the `collect` workflow once by hand.
3. **Streamlit Community Cloud:** create an app from this repo with main file `streamlit_app.py` and Python 3.12. Under Secrets, add `OW_DATABASE_URL = "..."`.
