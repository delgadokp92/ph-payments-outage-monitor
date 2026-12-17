"""Polite HTTP: robots.txt obeyed, same-host requests spaced out, refusals respected.

A 403/429 or a WAF block page means the site does not want automated visitors. We record that as
"blocked" and leave the host alone for the rest of the run. Never add retries, proxies or browser
tricks to get around it.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from . import config

BLOCK_MARKERS = (
    "access denied",
    "request unsuccessful. incapsula",
    "attention required! | cloudflare",
    "just a moment...",
    "the requested url was rejected",
    "pardon our interruption",
    "sucuri_cloudproxy_js",  # Sucuri JS challenge (served as 307 with no Location)
    "javascript is required. please enable javascript before you are allowed to see this page",
)
MAX_BODY = 512 * 1024


@dataclass
class Response:
    url: str
    status: int | None
    latency_ms: int | None
    text: str
    content_type: str = ""
    error: str = ""  # network-level failure (timeout, DNS, TLS, reset)
    blocked: bool = False
    robots_disallowed: bool = False


class Fetcher:
    def __init__(self, client: httpx.Client | None = None, per_host_delay: float | None = None):
        self.client = client or httpx.Client(
            headers={"User-Agent": config.USER_AGENT, "Accept-Language": "en-PH,en;q=0.9"},
            timeout=config.TIMEOUT_S,
            follow_redirects=True,
        )
        self.delay = config.PER_HOST_DELAY_S if per_host_delay is None else per_host_delay
        self._last: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._refused: set[str] = set()

    def close(self) -> None:
        self.client.close()

    def _wait(self, host: str) -> None:
        last = self._last.get(host)
        if last is not None:
            gap = self.delay - (time.monotonic() - last)
            if gap > 0:
                time.sleep(gap)
        self._last[host] = time.monotonic()

    def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp = RobotFileParser()
            try:
                self._wait(parts.netloc)
                r = self.client.get(base + "/robots.txt")
                if r.status_code == 200 and "html" not in r.headers.get("content-type", ""):
                    rp.parse(r.text.splitlines())
                else:
                    rp = None  # no usable robots.txt: allowed
            except httpx.HTTPError:
                rp = None  # unreachable robots.txt is not a refusal; the real fetch will tell
            self._robots[base] = rp
        rp = self._robots[base]
        return rp is None or rp.can_fetch(config.USER_AGENT, url)

    def get(self, url: str, method: str = "GET") -> Response:
        """method="HEAD" asks for headers only: an uptime check that never downloads the file or page."""
        host = urlsplit(url).netloc
        if host in self._refused:
            return Response(url, None, None, "", blocked=True, error="host refused earlier this run")
        if not self._allowed(url):
            return Response(url, None, None, "", robots_disallowed=True)
        self._wait(host)
        t0 = time.monotonic()
        try:
            with self.client.stream(method, url) as r:
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) >= MAX_BODY:
                        break
                latency = int((time.monotonic() - t0) * 1000)
                text = body.decode(r.encoding or "utf-8", errors="replace")
                resp = Response(str(r.url), r.status_code, latency, text, r.headers.get("content-type", ""))
        except httpx.HTTPError as e:
            return Response(url, None, int((time.monotonic() - t0) * 1000), "", error=f"{type(e).__name__}: {e}"[:300])
        # A challenge/WAF page (any non-error status, e.g. 200 or a 3xx we couldn't follow) tells us
        # nothing about whether the service works: it's "blocked", never "up".
        if resp.status in (403, 429) or (resp.status < 400 and is_block_page(resp.text)):
            resp.blocked = True
            self._refused.add(host)
        return resp


def is_block_page(text: str) -> bool:
    head = text[:4000].lower()
    return len(text) < 20000 and any(m in head for m in BLOCK_MARKERS)
