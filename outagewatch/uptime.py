"""Turn one fetch of an uptime target into a check state."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from . import config
from .fetch import Response

DOWN_STATUSES = {500, 502, 503, 504, 520, 521, 522, 523, 524}
FAILING = {"down", "maintenance"}  # states that count towards an incident ("slow" is shown, not alerted)
MAINTENANCE_PATH = re.compile(r"maintenance|maintenance-page|under-?construction|unavailable", re.I)


def classify(r: Response, requested_url: str = "") -> tuple[str, str]:
    """Return (state, detail)."""
    if r.robots_disallowed:
        return "skipped", "robots.txt disallows this URL"
    if r.blocked:
        return "blocked", r.error or f"HTTP {r.status}: site refuses automated clients"
    if r.status is None:
        if "CERTIFICATE_VERIFY_FAILED" in r.error:
            # Usually a server that omits its intermediate certificate (browsers repair this,
            # Python does not). A setup fault on their side, not evidence of an outage.
            return "error", "TLS certificate chain could not be verified: " + r.error[:150]
        return "down", r.error or "no response"
    if r.status in DOWN_STATUSES:
        return "down", f"HTTP {r.status}"
    if r.status >= 400:
        return "error", f"HTTP {r.status}: check the URL in targets.yaml"
    if requested_url and MAINTENANCE_PATH.search(urlsplit(r.url).path) \
            and not MAINTENANCE_PATH.search(urlsplit(requested_url).path):
        return "maintenance", f"redirected to a maintenance page ({urlsplit(r.url).path})"
    if r.latency_ms is not None and r.latency_ms > config.SLOW_MS:
        return "slow", f"{r.latency_ms} ms"
    return "up", ""
