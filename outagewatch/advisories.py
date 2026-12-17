"""Extract items from an advisory/news page or feed and flag the outage-related ones."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urljoin

from bs4 import BeautifulSoup

OUTAGE_RE = re.compile(
    r"down\s?time|maintenance|unavailab|interrupt|disrupt|outage|intermittent|delay|"
    r"system (upgrade|enhancement|migration)|temporar(il)?y (unavailable|suspend|offline)|offline|"
    r"not accessible|inaccessible|degraded|technical (issue|difficult|glitch|problem)|glitch|"
    r"service (advisory|interruption)|we are (experiencing|aware)|restored|"
    r"pansamantala|hindi (ma)?gagamit|aberya",
    re.I,
)
PLANNED_RE = re.compile(r"scheduled|maintenance|system (upgrade|enhancement|migration)|from .* to .*\d", re.I)
CHANNELS = {
    "instapay": re.compile(r"insta\s?pay", re.I),
    "pesonet": re.compile(r"peso\s?net", re.I),
    "qrph": re.compile(r"qr\s?ph", re.I),
    "transfers": re.compile(r"fund transfer|send money|bank transfer|transfer", re.I),
    "online banking": re.compile(r"online banking|internet banking|mobile (app|banking)|\bapp\b", re.I),
    "atm": re.compile(r"\batm\b", re.I),
    "cards": re.compile(r"credit card|debit card|\bcards?\b|pos\b", re.I),
    "bills pay": re.compile(r"bills? ?pay", re.I),
}
_SKIP_LINK = re.compile(r"^(#|javascript:|mailto:|tel:)", re.I)


@dataclass
class Item:
    title: str
    url: str
    published: str = ""  # feeds only: pubDate/updated as given

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.url}\n{self.title}".encode()).hexdigest()

    @property
    def outage_related(self) -> bool:
        return bool(OUTAGE_RE.search(self.title))

    @property
    def planned(self) -> bool:
        return bool(PLANNED_RE.search(self.title))

    @property
    def channels(self) -> list[str]:
        return [k for k, rx in CHANNELS.items() if rx.search(self.title)]


def extract(text: str, base_url: str, content_type: str = "") -> list[Item]:
    if "xml" in content_type or text.lstrip().startswith("<?xml") or "<rss" in text[:500]:
        return _extract_feed(text, base_url)
    return _extract_html(text, base_url)


def _extract_feed(text: str, base_url: str) -> list[Item]:
    soup = BeautifulSoup(text, "xml")
    items = []
    for node in soup.find_all(["item", "entry"]):
        title = (node.find("title").get_text(" ", strip=True) if node.find("title") else "")
        link = node.find("link")
        href = (link.get("href") or link.get_text(strip=True)) if link else ""
        date = node.find(["pubDate", "published", "updated"])
        if title:
            items.append(Item(title, urljoin(base_url, href) if href else base_url,
                              date.get_text(strip=True) if date else ""))
    return items


def _extract_html(text: str, base_url: str) -> list[Item]:
    soup = BeautifulSoup(text, "lxml")
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        tag.decompose()
    seen, items = set(), []
    for a in soup.find_all("a", href=True):
        title = " ".join(a.get_text(" ", strip=True).split())
        href = a["href"].strip()
        if len(title) < 12 or _SKIP_LINK.match(href):
            continue  # menu labels and icons, not advisories
        url = urljoin(base_url, href)
        if (url, title) not in seen:
            seen.add((url, title))
            items.append(Item(title[:500], url))
    return items


def text_lines(text: str, min_len: int = 20) -> list[str]:
    """Visible text lines of a page (no menus, header, footer, scripts), de-duplicated, in order."""
    soup = BeautifulSoup(text, "lxml")
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript", "form"]):
        tag.decompose()
    seen, out = set(), []
    for raw in soup.get_text("\n").split("\n"):
        line = " ".join(raw.split())
        if len(line) >= min_len and line not in seen and not re.search(r"cookie", line, re.I):
            seen.add(line)
            out.append(line[:300])
    return out


def line_hash(line: str) -> str:
    return hashlib.sha256(line.encode()).hexdigest()[:16]
