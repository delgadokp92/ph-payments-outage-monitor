"""Official participant lists of the Philippine payment rails, published by the BSP, read with Claude.

Source of truth: the PDFs at the URLs in SOURCES (bsp.gov.ph).

Weekly refresh (`python -m outagewatch institutions-refresh`, .github/workflows/institutions.yml):
1. Download the six PDFs: one plain request each, honest user agent, no retries. A refusal stops the
   refresh (we never work around it).
2. Compare each file's SHA-256 with institution_sources.csv. If nothing changed, stop: no AI cost.
3. Otherwise Claude reads every list with a fixed JSON schema. Formats change from time to time, so
   there's no hand-written table parser.
4. Write institutions.csv and institution_sources.csv (URL, hash, the list's own "as of" date). The
   workflow commits them, and the collector reads the CSV on its next run.

Note: bsp.gov.ph's robots.txt asks crawlers other than search engines to stay out. The owner decided
(2026-12-17) that six direct downloads of these specific public files, once a week, with an honest user
agent, are acceptable. This is the only place the project makes that exception; nothing crawls the site.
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
    from urllib.robotparser import RobotFileParser

    import httpx
    root = "{0.scheme}://{0.netloc}".format(urlsplit(url))
    headers = {"User-Agent": config.USER_AGENT}
    try:
        with httpx.Client(timeout=config.TIMEOUT_S, headers=headers, follow_redirects=True) as c:
            r = c.get(root + "/robots.txt")
            rp = RobotFileParser()
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            if not rp.can_fetch(config.USER_AGENT, url):
                return None
            r = c.get(url)
            return r.content if r.status_code == 200 and r.content[:5] == b"%PDF-" else None
    except httpx.HTTPError:
        return None


def download_lists(folder: Path | None = None, log=print) -> tuple[list[str], str]:
    """Download every list into `folder`. Returns (keys whose file changed vs institution_sources.csv, error)."""
    import httpx
    folder = Path(folder or LIST_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    known = {r["key"]: r["sha256"] for r in sources_as_of()}
    changed = []
    with httpx.Client(timeout=config.TIMEOUT_S, follow_redirects=True,
                      headers={"User-Agent": config.USER_AGENT}) as c:
        for key, label, url in SOURCES:
            try:
                r = c.get(url)
            except httpx.HTTPError as e:
                return changed, f"{label}: {type(e).__name__}; stopped (no retries)"
            if r.status_code != 200 or r.content[:5] != b"%PDF-":
                return changed, f"{label}: HTTP {r.status_code}, not a PDF; stopped (the site refused, not retried)"
            (folder / local_name(url)).write_bytes(r.content)
            sha = hashlib.sha256(r.content).hexdigest()
            if known.get(key) != sha:
                changed.append(key)
            log(f"  {label}: {'CHANGED' if known.get(key) != sha else 'unchanged'} ({len(r.content)} bytes)")
    return changed, ""


def refresh(llm, folder: Path | None = None, log=print) -> str:
    """Weekly job: download; if any list changed, re-read all of them with Claude. Returns a summary."""
    changed, err = download_lists(folder, log)
    if err:
        return "refresh stopped: " + err
    if not changed:
        return "no change in the official lists"
    res = import_lists(llm, folder, try_official=False, log=log)
    remerge()
    return (f"lists changed ({', '.join(changed)}): {res['institutions']} institutions re-read"
            + (f"; could not read: {[m[0] for m in res['missing']]}" if res["missing"] else ""))


def import_lists(llm, folder: Path | None = None, try_official: bool = True, log=print) -> dict:
    """Read every list with Claude and rewrite institutions.csv + institution_sources.csv.
    Returns {"institutions": n, "sources": [...], "missing": [...]}."""
    folder = Path(folder or LIST_DIR)
    merged: dict[str, dict] = {}
    sources, missing = [], []
    for key, label, url in SOURCES:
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
                        "sha256": hashlib.sha256(data).hexdigest(), "list_title": out["list_title"]})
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
        w = csv.writer(f)
        w.writerow(["name", "norm_key", "category", "rails"])
        for k, r in sorted(merged.items(), key=lambda kv: kv[1]["name"].lower()):
            w.writerow([r["name"], k, r["category"], ";".join(r["rails"])])
    with SOURCES_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["key", "rail", "url", "as_of", "count", "sha256", "list_title"])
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
        w = csv.writer(f)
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
