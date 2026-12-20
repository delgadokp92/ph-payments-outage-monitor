"""Official participant lists of the Philippine payment rails, published by the BSP, read with Claude.

Source of truth: the PDFs at the URLs in SOURCES (bsp.gov.ph).

Monthly refresh (`python -m outagewatch institutions-refresh`, .github/workflows/institutions.yml):
1. Ask for each of the six PDFs once, with an honest user agent and no retries, as a *conditional* request
   (If-None-Match / If-Modified-Since, from the ETag / Last-Modified recorded last time). An unchanged
   file comes back as "304 Not Modified" and is not downloaded at all. A refusal stops the refresh (we
   never work around it).
2. Cheap checks first, no AI: a file whose SHA-256 is unchanged is skipped (for servers that ignore
   conditional requests). If the file changed, its
   "as of" date is read locally (pypdf). If that date isn't newer than the one on record (a re-upload
   of the same list), only the new hash is recorded.
3. Claude reads only the lists with a newer (or unreadable) date, with a fixed JSON schema. Formats
   change from time to time, so there's no hand-written table parser. The other lists keep their rows.
4. Write institutions.csv and institution_sources.csv (URL, hash, the list's own "as of" date). The
   workflow commits them, and the collector reads the CSV on its next run.

Note: bsp.gov.ph's robots.txt asks crawlers other than search engines to stay out. The owner decided
(2026-12-17, narrowed 2026-12-20) that one conditional request for each of these six known public files,
once a month, with an honest user agent, is acceptable: this is a fetch of published documents, not a crawl.
It is disclosed publicly (README, About tab), and it stops on the first refusal or if the BSP asks. This is
the only place the project makes that exception; nothing else on the site is fetched and no links are followed.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import config

BASE = "https://www.bsp.gov.ph/PaymentAndSettlement/"
SOURCES = [  # key, rail label shown publicly, URL
    ("instapay", "InstaPay", BASE + "InstaPay%20Participants.pdf"),
    ("pesonet", "PESONet", BASE + "PESONet%20Participants.pdf"),
    ("qrph_p2p", "QR Ph P2P", BASE + "QR%20Ph%20P2P%20Participants.pdf"),
    ("qrph_p2m", "QR Ph P2M", BASE + "QR%20Ph%20P2M%20Participants.pdf"),
    ("billspay", "Bills Pay PH", BASE + "Bills%20Pay%20Ph%20Participants.pdf"),
    ("egovpay", "eGovPay", BASE + "EGov%20Pay%20Participants.pdf"),
]
RAIL_LABELS = {k: label for k, label, _ in SOURCES}
LIST_DIR = config.ROOT / "data" / "bsp_lists"
INSTITUTIONS_CSV = config.ROOT / "institutions.csv"
SOURCES_CSV = config.ROOT / "institution_sources.csv"

SCHEMA = {
    "type": "object",
    "properties": {
        "list_title": {"type": "string"},
        "as_of": {"type": "string"},
        "participants": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "category": {"type": "string"}},
            "required": ["name", "category"], "additionalProperties": False}},
        "notes": {"type": "string"},
    },
    "required": ["list_title", "as_of", "participants", "notes"],
    "additionalProperties": False,
}
PROMPT = """This PDF is an official list of participants of a Philippine payment system, published by the Bangko Sentral ng Pilipinas. Extract it exactly.

- list_title: the list's title as printed.
- as_of: the "as of" / effectivity date printed on the list, as printed (empty if none).
- participants: every participating institution, in the order printed, with its name exactly as printed (fix only broken characters such as a replacement symbol where an "ñ" belongs) and the category or heading it is listed under (e.g. "Universal and Commercial Banks", "Thrift Banks", "Electronic Money Issuers"); empty category if the list has none. Do not include headings, totals, footnotes or page numbers as participants. Do not invent or merge names.
- notes: anything odd (unreadable parts, footnotes that qualify participation), else empty."""

_SUFFIX = re.compile(r"(?:\s+(?:incorporated|inc|corporation|corp|co|ltd|limited|company|a thrift bank|"
                     r"a savings bank|a rural bank|a private development bank|philippines branch|manila branch))+$")


def norm_key(name: str) -> str:
    """Collapse spelling differences between lists ("Inc." vs "Incorporated", "(A Thrift Bank)")."""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"\bdoing business (under|as)\b.*$|\(?\s*\bformerly\b.*$", "", s)
    # Parenthesised qualifiers and brands vary between lists ("(A Thrift Bank)", "(A Microfinance-Oriented
    # Rural Bank)", "(GCash)"); two-letter country codes like "(HK)" are kept: they tell entities apart.
    s = re.sub(r"\((?![a-z]{2}\))[^)]*\)", " ", s)
    s = s.replace("&", " and ")
    s = re.sub(r"\bphilippines\b", "philippine", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    prev = None
    while prev != s:
        prev, s = s, _SUFFIX.sub("", s).strip()
    return s


def local_name(url: str) -> str:
    return unquote(Path(urlsplit(url).path).name)


def _try_official(url: str) -> bytes | None:
    """Polite attempt at the official URL: only if robots.txt allows us, with our honest user agent, once.
    Returns the PDF bytes, or None (disallowed, refused or not a PDF): then the downloaded copy is used."""
    import httpx

    from .fetch import Robots
    root = "{0.scheme}://{0.netloc}".format(urlsplit(url))
    headers = {"User-Agent": config.USER_AGENT}
    try:
        with httpx.Client(timeout=config.TIMEOUT_S, headers=headers, follow_redirects=True) as c:
            r = c.get(root + "/robots.txt")
            if not Robots(r.text if r.status_code == 200 else "").allowed(url):
                return None
            r = c.get(url)
            return r.content if r.status_code == 200 and r.content[:5] == b"%PDF-" else None
    except httpx.HTTPError:
        return None


AS_OF_RE = re.compile(r"as of\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4}|[A-Za-z]+\s+\d{1,2},?\s+\d{4})", re.I)


def pdf_as_of(data: bytes) -> str:
    """The list's own "as of" date from its first page, read locally (no AI). '' when not found."""
    import io
    import logging
    try:
        import pypdf
        logging.getLogger("pypdf").setLevel(logging.ERROR)
        text = " ".join((pypdf.PdfReader(io.BytesIO(data)).pages[0].extract_text() or "").split())
    except Exception:
        return ""
    m = AS_OF_RE.search(text)
    return " ".join(m.group(1).replace(",", "").split()) if m else ""


def parse_date(s: str):
    from datetime import datetime
    for fmt in ("%d %B %Y", "%B %d %Y", "%d %b %Y", "%b %d %Y"):
        try:
            return datetime.strptime(" ".join(s.replace(",", "").split()), fmt).date()
        except ValueError:
            pass
    return None


def download_lists(folder: Path | None = None, log=print) -> tuple[dict[str, str], str]:
    """Download every list into `folder` and sort them without AI. Returns ({key: verdict}, error) where
    verdict is 'same' (identical file), 'same_date' (new file, same as-of date) or 'new' (needs reading)."""
    import httpx
    folder = Path(folder or LIST_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    known = {r["key"]: r for r in sources_as_of()}
    verdicts: dict[str, str] = {}
    validators: dict[str, dict] = {}
    with httpx.Client(timeout=config.TIMEOUT_S, follow_redirects=True,
                      headers={"User-Agent": config.USER_AGENT}) as c:
        for key, label, url in SOURCES:
            old = known.get(key, {})
            cond = {}  # conditional request: an unchanged file is answered with 304 and not sent again
            if old.get("etag"):
                cond["If-None-Match"] = old["etag"]
            if old.get("last_modified"):
                cond["If-Modified-Since"] = old["last_modified"]
            try:
                r = c.get(url, headers=cond)
            except httpx.HTTPError as e:
                _save_validators(validators)
                return verdicts, f"{label}: {type(e).__name__}; stopped (no retries)"
            if r.status_code == 304 and old:
                verdicts[key] = "same"
                log(f"  {label}: same (304 Not Modified, not downloaded; on record {old.get('as_of', '-')})")
                continue
            if r.status_code != 200 or r.content[:5] != b"%PDF-":
                _save_validators(validators)
                return verdicts, f"{label}: HTTP {r.status_code}, not a PDF; stopped (the site refused, not retried)"
            validators[key] = {"etag": r.headers.get("etag", ""), "last_modified": r.headers.get("last-modified", "")}
            (folder / local_name(url)).write_bytes(r.content)
            if old.get("sha256") == hashlib.sha256(r.content).hexdigest():
                verdicts[key] = "same"
            else:
                new_d, old_d = parse_date(pdf_as_of(r.content)), parse_date(old.get("as_of", ""))
                verdicts[key] = "same_date" if new_d and old_d and new_d <= old_d else "new"
            log(f"  {label}: {verdicts[key]} (as of {pdf_as_of(r.content) or '?'}; on record {old.get('as_of', '-')})")
    _save_validators(validators)
    return verdicts, ""


def _save_validators(validators: dict[str, dict]) -> None:
    """Record each file's ETag / Last-Modified for next month's conditional request. The CSV is rewritten
    only when a value changed, so the workflow doesn't commit a no-op."""
    rows = sources_as_of()
    changed = False
    for r in rows:
        v = validators.get(r["key"])
        if v and (r.get("etag", ""), r.get("last_modified", "")) != (v["etag"], v["last_modified"]):
            r.update(v)
            changed = True
    if changed:
        _write_sources(rows)


def refresh(llm, folder: Path | None = None, log=print) -> tuple[bool, str]:
    """Monthly job. Returns (ok, summary). Claude is called only for lists with a newer date."""
    verdicts, err = download_lists(folder, log)
    if err:
        return False, "stopped: " + err
    folder = Path(folder or LIST_DIR)
    rows = {r["key"]: r for r in sources_as_of()}
    rehashed = False
    for key, _, url in SOURCES:  # re-uploads of the same list: record the new hash, nothing else
        if verdicts.get(key) == "same_date" and key in rows:
            rows[key]["sha256"] = hashlib.sha256((folder / local_name(url)).read_bytes()).hexdigest()
            rehashed = True
    if rehashed:  # untouched otherwise, so the monthly job doesn't commit a no-op
        _write_sources(list(rows.values()))
    new = [k for k, v in verdicts.items() if v == "new"]
    if not new:
        return True, "no newer list (" + ", ".join(f"{k}: {v}" for k, v in verdicts.items()) + "); no AI used"
    res = import_lists(llm, folder, try_official=False, log=log, only=set(new))
    if res["missing"]:
        return False, f"newer lists {new}, but could not read: {[m[0] for m in res['missing']]}; table unchanged"
    return True, f"re-read newer lists {new}: {res['institutions']} institutions"


def import_lists(llm, folder: Path | None = None, try_official: bool = True, log=print,
                 only: set[str] | None = None) -> dict:
    """Read lists with Claude and rewrite institutions.csv + institution_sources.csv. With `only`, just those
    lists are read; every other list keeps its current rows and source record.
    Returns {"institutions": n, "sources": [...], "missing": [...]}."""
    folder = Path(folder or LIST_DIR)
    merged: dict[str, dict] = {}
    sources, missing = [], []
    previous = {r["key"]: r for r in sources_as_of()}
    if only:
        sources = [r for r in previous.values() if r["key"] not in only]
        if INSTITUTIONS_CSV.is_file():
            with INSTITUTIONS_CSV.open(encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    rails = [x for x in r["rails"].split(";") if x and x not in only]
                    if rails:
                        merged[r["norm_key"]] = {"name": r["name"], "category": r["category"], "rails": rails}
    for key, label, url in SOURCES:
        if only and key not in only:
            continue
        data = _try_official(url) if try_official else None
        how = "fetched from the official URL"
        if data is None:
            path = folder / local_name(url)
            if not path.is_file():
                missing.append((label, url, str(path)))
                log(f"  {label}: not available. Download {url} into {path}")
                continue
            data, how = path.read_bytes(), f"read from {path.name} (downloaded from the official URL)"
        if not data.startswith(b"%PDF-"):
            missing.append((label, url, "not a PDF"))
            log(f"  {label}: the file is not a PDF (an error page?); download it again")
            continue
        content = [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                            "data": base64.standard_b64encode(data).decode()}},
            {"type": "text", "text": PROMPT},
        ]
        out, usage, note = llm.json(model=config.AI_IMPORT_MODEL, system="You extract official lists exactly.",
                                    content=content, schema=SCHEMA, max_tokens=16000, effort="medium",
                                    fallbacks=config.AI_IMPORT_MODEL.startswith("claude-sonnet-5-5"))
        from .ai import cost
        if not out:
            missing.append((label, url, f"Claude could not read it ({note})"))
            log(f"  {label}: Claude could not read it ({note})")
            continue
        names = [p for p in out["participants"] if p["name"].strip()]
        log(f"  {label}: {len(names)} participants, as of {out['as_of'] or '?'} ({how}; ${cost(usage):.3f})"
            + (f"\n    note: {out['notes']}" if out["notes"] else ""))
        sources.append({"key": key, "rail": label, "url": url, "as_of": out["as_of"], "count": len(names),
                        "sha256": hashlib.sha256(data).hexdigest(), "list_title": out["list_title"],
                        "etag": previous.get(key, {}).get("etag", ""),
                        "last_modified": previous.get(key, {}).get("last_modified", "")})
        for p in names:
            name = " ".join(p["name"].split())
            row = merged.setdefault(norm_key(name), {"name": name, "category": p["category"].strip(), "rails": []})
            if key not in row["rails"]:
                row["rails"].append(key)
            if row["name"].isupper() and not name.isupper():
                row["name"] = name  # mixed case reads better than ALL CAPS
            row["category"] = row["category"] or p["category"].strip()
    if sources and not missing:  # never replace a full table with a partial one
        _write(merged, sources)
        remerge()
    elif sources:
        log("  some lists could not be read: institutions.csv left unchanged")
    return {"institutions": len(merged), "sources": sources, "missing": missing}


def _write(merged: dict, sources: list) -> None:
    with INSTITUTIONS_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["name", "norm_key", "category", "rails"])
        for k, r in sorted(merged.items(), key=lambda kv: kv[1]["name"].lower()):
            w.writerow([r["name"], k, r["category"], ";".join(r["rails"])])
    _write_sources(sources)


def _write_sources(sources: list) -> None:
    order = [k for k, _, _ in SOURCES]
    sources = sorted(sources, key=lambda r: order.index(r["key"]) if r["key"] in order else 99)
    with SOURCES_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["key", "rail", "url", "as_of", "count", "sha256", "list_title",
                                          "etag", "last_modified"], lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(sources)


def remerge(path: Path | None = None) -> int:
    """Re-key institutions.csv with the current norm_key (after improving it) without calling Claude again."""
    p = Path(path or INSTITUTIONS_CSV)
    merged: dict[str, dict] = {}
    with p.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            row = merged.setdefault(norm_key(r["name"]), {"name": r["name"], "category": r["category"], "rails": []})
            row["rails"] += [x for x in r["rails"].split(";") if x and x not in row["rails"]]
            if len(r["name"]) > len(row["name"]) and "(" not in r["name"]:
                row["name"] = r["name"]
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["name", "norm_key", "category", "rails"])
        order = [x for x, _, _ in SOURCES]
        for k, r in sorted(merged.items(), key=lambda kv: kv[1]["name"].lower()):
            w.writerow([r["name"], k, r["category"], ";".join(sorted(r["rails"], key=order.index))])
    return len(merged)


def load(path: Path | None = None) -> dict[str, dict]:
    """norm_key -> {name, category, rails: [keys]}; empty if the CSV doesn't exist yet."""
    p = Path(path or INSTITUTIONS_CSV)
    if not p.is_file():
        return {}
    with p.open(encoding="utf-8") as f:
        return {r["norm_key"]: {"name": r["name"], "category": r["category"],
                                "rails": [x for x in r["rails"].split(";") if x]} for r in csv.DictReader(f)}


def sources_as_of(path: Path | None = None) -> list[dict]:
    p = Path(path or SOURCES_CSV)
    if not p.is_file():
        return []
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def suggest(official_name: str, table: dict[str, dict], n: int = 3) -> list[str]:
    import difflib
    keys = difflib.get_close_matches(norm_key(official_name), list(table), n=n, cutoff=0.6)
    return [table[k]["name"] for k in keys]
