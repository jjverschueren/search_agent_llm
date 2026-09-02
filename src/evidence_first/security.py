"""Small, fail-closed controls for a local portfolio deployment.

These controls are not an identity provider or a prompt-injection detector.
"""

import hmac
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evidence_first.config import Settings
from evidence_first.errors import AppError
from evidence_first.schemas import Principal


class PermissionDenied(AppError):
    code = "permission_denied"
    status_code = 403


_KEY = re.compile(
    r"(?i)\b(?:sk-(?:or-v1-|ant-[a-z0-9-]*-)?[a-z0-9_-]{8,}|gh[pousr]_[a-z0-9_]{12,}|AIza[a-z0-9_-]{20,})\b"
)
_EMAIL = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
# Require a recognizable phone format, rather than treating any long number as
# PII. In particular, a decimal's fractional digits and ISO dates are evidence,
# not phone numbers. This intentionally does not detect unformatted local numbers.
_PHONE = re.compile(
    r"(?<![\w.+-])(?:"
    r"\+\d(?:[ ()-]*\d){7,14}"
    r"|(?:\(\d{3}\)[ -]*|\d{3}[ -])\d{3}[ -]\d{4}"
    r")(?!\w|\.\d|[ ()-]*\d)"
)
_BEARER_CREDENTIAL = re.compile(rb"[A-Za-z0-9._~+/-]+=*")
_ASSIGNED_SECRET = re.compile(
    r"(?i)\b(?:api[_ -]?key|access[_ -]?token|secret|password)\s*[:=]\s*[\"']?[^\s\"',;]+"
)
_BEARER = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/-]+=*")
_EXCLUDED_FIELDS = frozenset(
    {
        "prompt",
        "question",
        "input",
        "output",
        "messages",
        "message",
        "text",
        "body",
        "content",
        "data",
        "evidence",
        "headers",
        "raw",
        "response",
        "request",
    }
)


def redact(text: str) -> str:
    """Best-effort defense in depth; do not pass arbitrary secrets to logs."""
    for pattern in (_ASSIGNED_SECRET, _BEARER, _KEY, _EMAIL, _PHONE):
        text = pattern.sub("[REDACTED]", text)
    return text


def authenticate(token: str, settings: Settings) -> Principal:
    """Accept two explicitly configured, distinct local bearer credentials."""
    reader = settings.reader_token.get_secret_value().encode("utf-8")
    reviewer = settings.reviewer_token.get_secret_value().encode("utf-8")
    supplied = token.encode("utf-8")
    # Compare both candidates regardless of which role matches.
    reader_match = hmac.compare_digest(supplied, reader)
    reviewer_match = hmac.compare_digest(supplied, reviewer)
    same_config = hmac.compare_digest(reader, reviewer)
    if (
        not _BEARER_CREDENTIAL.fullmatch(reader)
        or not _BEARER_CREDENTIAL.fullmatch(reviewer)
        or same_config
        or not supplied
    ):
        raise PermissionDenied("Authentication is not configured or credentials are invalid")
    if reviewer_match:
        return Principal(user_id="reviewer", scopes=frozenset({"research:read", "report:approve"}))
    if reader_match:
        return Principal(user_id="reader", scopes=frozenset({"research:read"}))
    raise PermissionDenied("Authentication is not configured or credentials are invalid")


def _safe_metadata(value: Any) -> Any:
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            name = str(key)
            normalized = name.casefold().replace("-", "_")
            if (
                normalized in _EXCLUDED_FIELDS
                or any(
                    part in normalized
                    for part in (
                        "secret",
                        "password",
                        "authorization",
                        "credential",
                        "api_key",
                        "prompt",
                    )
                )
                or normalized.endswith("token")
                or normalized.startswith("raw_")
                or normalized.endswith("_raw")
            ):
                continue
            safe[redact(name)] = _safe_metadata(item)
        return safe
    if isinstance(value, (list, tuple)):
        return [_safe_metadata(item) for item in value]
    if isinstance(value, str):
        return redact(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    # Never invoke arbitrary repr() implementations which may expose credentials.
    return "[OMITTED]"


def audit_event(path: Path, event: dict[str, Any]) -> None:
    """Append metadata only, with defense-in-depth redaction of nested values.

    The caller supplies a trusted, configured path; never pass a request path.
    Event authors must not put prompts, source text, or arbitrary secrets here.
    """
    record = _safe_metadata(event)
    record["recorded_at"] = datetime.now(UTC).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=True, allow_nan=False) + "\n")
