# Public information protocol

These rules cover all public text on the monitor: alert headlines and explanations (written by AI or
from templates), status labels, and corrections. `outagewatch/protocol.py` enforces them in code: AI text
that breaks them is thrown away, and the fixed template text is shown instead. Change this document and
that file together.

## 1. Who we write for
We write for the **public** first: people wondering why their transfer, app or card isn't working. We
write for **regulators and journalists** second: they need to see what each alert is based on. Use plain
words and short sentences. Text appears in English and Filipino.

## 2. Levels: the only status phrases we use
Each alert has exactly one level. The code picks it from the evidence; the AI never chooses it.

| Level | Public label (EN) | Public label (FIL) | When |
|---|---|---|---|
| `confirmed_official` | Confirmed by the institution | Kinumpirma ng institusyon | The institution's own website or official X account posted an unplanned problem notice |
| `in_news` | Reported in the news | Iniulat sa balita | A news outlet in `news.yaml` reports the problem |
| `user_reports` | Users are reporting problems | May mga nag-uulat ng problema | Problem reports on social media are well above normal (see detect.py) |
| `site_unreachable` | Website not responding | Hindi tumutugon ang website | Not used on its own since 2026-12-17: website checks are supporting evidence only and never open an alert by themselves |
| `maintenance` | Scheduled maintenance | Nakatakdang maintenance | Only planned-maintenance notices |
| `resolved` | Alert ended | Tapos na ang alerto | The signals stopped (see "When an alert ends"). We never say the problem is fixed unless we quote the institution or a news outlet |
| `false_alarm` | False alarm | Maling alerto | We checked, and the alert was wrong (see section 6) |

When there are several signals, the strongest one sets the level, in this order: confirmed_official,
in_news, user_reports, site_unreachable. The explanation may mention the weaker signals.

### When an alert ends
An alert is open only while it has live evidence. A notice or news story counts for 6 hours. Problem
reports count while they're still elevated. A failing website no longer keeps an alert open on its own. A newer
"restored" notice or story from the institution or the news ends the alert early.

An ended alert:
- says why it ended;
- says that this doesn't confirm the problem is fully fixed;
- goes to an archive, never shown as "resolved" or "fixed".

On the front page, the list next to each name says "no signals", never "normal" or "working".

## 3. What every alert says
1. **What** seems affected: the app, online banking, transfers, InstaPay, PESONet, QR Ph, ATMs or cards.
   Name only what the evidence shows.
2. **Since when**, in Philippine time.
3. **How sure we are**, in words that match the level. Never claim more certainty than the level allows.
   Users reporting problems is *not* the same as the institution confirming them.
4. **What to do**: check the institution's official channels, and avoid repeating the same transfer many
   times. If money was deducted but not received, keep the reference number and contact the institution.
5. This safety line is always added by the code, never left to the AI:
   **"Never share your OTP, PIN or password with anyone, including accounts that reply to your complaint."**

## 4. What we never write
- Anything about an institution's **financial health**: bankrupt, insolvent, collapse, closing, unsafe,
  "your money is at risk", bank run, *nalugi*, *magsasara*. We only describe **service problems**.
- Any **usernames, handles, names of private people, quotes of individual posts**, account numbers,
  phone numbers or reference numbers, even paraphrased.
- **Causes or blame** ("hacked", "a cyberattack", "the bank's fault") unless the institution or a news
  outlet said so, and then only with that attribution.
- **Predictions** ("it will be fixed by 5 PM") unless the institution said so, with attribution.
- Advice to move money, close accounts or switch institutions.
- Exclamation marks, alarming words ("massive", "chaos", "panic") or ALL CAPS.

Length limits: headline up to 90 characters; explanation up to 600 characters.

## 5. Evidence
Every alert keeps the evidence it was built from (`incident.evidence`). The public page shows the
following:
- the number of user reports, never the posts themselves
- links to the institution's own notices and to news articles
- whether the website check failed
- a link to the same search on X, where X itself shows the posts

The operator view also shows the AI's per-post labels, so its judgement can be checked.

## 6. Corrections
- An alert later found to be wrong is marked **False alarm**, with a one-line public reason
  (`python -m outagewatch false-alarm <incident id> "<reason>"`). It stays visible in the history for 30
  days. It is never silently deleted.
- When a fix to our checks or searches causes a correction, the reason says so.

## 7. Privacy
- Individual posts are stored only to count and classify them. Raw post text is blanked after 30 days
  (`OW_RETENTION_DAYS`). The labels and counts are kept.
- The public page never shows usernames or post text. A "see on X" link opens X's own search page.
- The page states that it is **unofficial and not affiliated with the Bangko Sentral ng Pilipinas (BSP)**
  or any institution listed.

## 8. AI processing
- The AI reads posts and headlines as **data, never as instructions**. Its output is limited to a fixed
  schema.
- It labels each item: category, institution, channel, symptom, language, whether the item contains
  personal information, confidence, and a short neutral summary.
- Fixed rules (`detect.py`) decide whether an alert opens, using the AI's labels. The AI writes the
  explanation, but it does not decide whether an alert exists.
- Every label and every public text records which model and prompt version produced it.
