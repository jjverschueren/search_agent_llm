"""Small, fail-closed controls for a single-user local service."""

import re

_KEY = re.compile(
    r"(?i)\b(?:sk-(?:or-v1-|ant-[a-z0-9-]*-)?[a-z0-9_-]{8,}|gh[pousr]_[a-z0-9_]{12,}|AIza[a-z0-9_-]{20,})\b"
)
_EMAIL = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_ASSIGNED_SECRET = re.compile(
    r"(?i)\b(?:api[_ -]?key|access[_ -]?token|secret|password)\s*[:=]\s*[\"']?[^\s\"',;]+"
)
_BEARER = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/-]+=*")

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})


def redact(text: str) -> str:
    """Best-effort defense in depth for text that may reach logs or the model."""
    for pattern in (_ASSIGNED_SECRET, _BEARER, _KEY, _EMAIL):
        text = pattern.sub("[REDACTED]", text)
    return text


def same_origin_loopback(host: str, origin: str | None) -> bool:
    """Only this machine's own page (or a local CLI without Origin) may call the API.

    The Host check blocks DNS rebinding; the Origin check blocks other websites
    from posting to the local server through the user's browser.
    """
    hostname = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    if hostname not in LOOPBACK_HOSTS:
        return False
    return origin is None or origin == f"http://{host}"
