# Accuracy trial log (2026-12-17 to 2026-12-31)

**Purpose:** decide whether the monitor is accurate enough to share publicly.
- **Daily report:** written at 08:00 PHT by `.github/workflows/trial.yml`. Read it in admin → Trial.
- **Review:** each day's report is checked against news and official advisories for that day.

## Settings during the trial
These stay unchanged unless the owner approves.
- **Report-based alert:** at least 8 reports in an hour, and 3 times the usual rate. It stays open while there are 4 or more an hour.
- **Notices and news:** they keep an alert open for 6 hours.
- **X budget:** $1/day and $10/month. **AI budget:** $0.50/day and $10/month.

## How entries are written
Each entry has:
- the date (PHT)
- the type: false alarm, miss, delay, wrong label, failure, or cost
- the institution
- what happened
- the evidence (links)
- what to change, if anything

Urgent items are flagged to the owner right away:
- a false alarm naming a bank
- spend near a limit
- repeated failures

## Entries

### 2026-12-17 (day 0, baseline)
- **Cost.** X spent $0.31 with 7 searches, which projects to about $9.30/month against the $10 limit. Eight more searches were switched on locally and are not live yet. Raise the monthly budget or search less often before they go live.
- **Coverage.**
  - The BDO and UnionBank X searches found 0 posts in 37 searches. They may be too strict; review on x.com.
  - From the cloud, the websites of BDO, Security Bank, BancNet and PNB can't be read.
- **Alerts.** None opened. The highest hourly report count was 3 (BPI), below the alert level of 8.
- **Correction.** Incident 1 (BDO, 2026-12-16) was marked a false alarm. Its website check ran from overseas servers.
