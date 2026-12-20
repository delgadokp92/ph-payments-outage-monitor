# PH Payments Outage Monitor

An unofficial, experimental monitor of service problems in the Philippine retail payment system
(InstaPay, PESONet, QR Ph, bank and e-wallet transfers, apps). It answers one question for the public:
*is my bank or e-wallet having problems right now?* It uses **public information only**:

- **Problem reports on social media (X):** this is the main signal. An AI (Claude) labels each post, telling
  real service problems apart from noise, naming the institution, and noting what isn't working. Only
  **counts** are shown; individual posts and usernames never are.
- **Philippine news** RSS feeds.
- **Official notices** from the institutions' websites and official X accounts.
- **Website checks:** supporting evidence only, shown in the admin tab. A website that doesn't answer never opens
  an alert by itself. The checks are polite: robots.txt is obeyed, and a site that refuses automated visitors
  is "blocked", never "down".

Fixed rules decide when an alert opens. The AI only labels items and writes the explanation, in English and
Filipino, following the [public information protocol](docs/public-information-protocol.md). Every alert
states how sure we are, never comments on any institution's financial health, and keeps a public
correction if it turns out wrong. Rail participation comes only from the BSP's published participant lists.

**How we get the BSP lists:** once a month, the program asks bsp.gov.ph for its six public participant-list PDFs
and downloads one only if it has changed (a conditional request; unchanged files aren't sent again). These are
direct requests for known files: we don't crawl bsp.gov.ph, follow links or read any other page, and the program
identifies itself honestly. If the site refuses, it stops and doesn't retry. If the BSP prefers that we stop, we
will: open an issue here, or block the program, and it stops immediately.

This project is not affiliated with the Bangko Sentral ng Pilipinas, or with any bank, e-wallet or payment
system operator.

## How it works

```
cron-job.org (every 15 min) → GitHub Actions → python -m outagewatch collect → Postgres ← Streamlit (read-only)
                                   │  websites, news RSS, X API, Claude (labels + alert text)
```

- `targets.yaml`: the institutions, their aliases, websites and advisory pages, and their official X accounts.
- `x_queries.yaml`: the X searches. Each one is enabled only after its volume was checked by hand.
- `news.yaml`: the news feeds.
- `outagewatch/detect.py`: the rules that turn signals into alerts.
- `outagewatch/ai.py` and `outagewatch/protocol.py`: the AI step and the rules for public text.
- `institutions.csv`: the official BSP participant lists, read by `python -m outagewatch institutions-import`.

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
2. **GitHub:** under Settings → Secrets and variables → Actions, add the secret `OW_DATABASE_URL`. To use X, also add the secret `OW_X_BEARER_TOKEN` and the variable `OW_X_MODE=live`. For the AI step, add the secret `ANTHROPIC_API_KEY`. Then run the `collect` workflow once by hand. Because GitHub's own schedule can be unreliable, an external timer such as cron-job.org can start the workflow every 15 minutes through the `workflow_dispatch` API.
3. **Streamlit Community Cloud:** create an app from this repo with main file `streamlit_app.py` and Python 3.12. Under Secrets, add `OW_DATABASE_URL = "..."` and `OW_ADMIN_PASSWORD = "..."`. Open the app with `?admin=1` to reach the admin tab.
