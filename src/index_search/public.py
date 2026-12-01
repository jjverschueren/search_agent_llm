"""Public demo mode: access codes, signed sessions and run ownership.

Only used when PUBLIC_MODE=true. The service then runs as a single instance
behind a proxy that adds a shared-secret header, so plain JSON files on the
data volume, guarded by one lock, are enough to persist codes and ownership.
"""

import hashlib
import hmac
import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from index_search.config import Settings

log = logging.getLogger(__name__)

COOKIE = "__Host-demo_session"
PROXY_HEADER = "x-demo-proxy-secret"
CLIENT_IP_HEADER = "x-demo-client-ip"
FORWARDED_HOST_HEADER = "x-demo-host"
CODE_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{7,63}")

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def normalize_code(code: str) -> str:
    return code.strip().lower()


def code_id(code: str) -> str:
    """Stable, non-reversible id: cookies and counters never hold the code itself."""
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()[:20]


def keyed_hash(secret: str, value: str) -> str:
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()[:20]


# ---------------------------------------------------------------- access codes


class AccessCode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(default="", max_length=80)
    expires: date  # last valid day, UTC
    runs_per_day: int | None = Field(default=None, ge=0)
    max_runs: int | None = Field(default=None, ge=0)
    plans_per_day: int | None = Field(default=None, ge=0)
    disabled: bool = False


@dataclass(frozen=True)
class Grant:
    id: str
    label: str
    expires: date
    runs_per_day: int
    max_runs: int
    plans_per_day: int


class CodeBook:
    """Codes from ACCESS_CODES, overridden by <data_dir>/access_codes.json.

    The file is re-read whenever it changes, so codes can be added or revoked
    by uploading a new file to the bucket, without a redeploy. An invalid
    file fails closed: no code is accepted until it is fixed.
    """

    def __init__(self, settings: Settings, clock: Clock = utc_now) -> None:
        self.settings = settings
        self.path = settings.data_dir / "access_codes.json"
        self.clock = clock
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None | Literal["unset"] = "unset"
        self._grants: dict[str, Grant] = {}

    def _parse(self, raw: str, origin: str) -> dict[str, Grant | None]:
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            raise ValueError(f"{origin} must be a JSON object of code -> settings")
        s = self.settings
        parsed: dict[str, Grant | None] = {}
        for code, spec in data.items():
            normal = normalize_code(str(code))
            if not CODE_PATTERN.fullmatch(normal):
                raise ValueError(f"{origin}: a code needs 8-64 letters, digits, '-' or '_'")
            item = AccessCode.model_validate(spec)
            cid = code_id(normal)
            parsed[cid] = (
                None
                if item.disabled
                else Grant(
                    id=cid,
                    label=item.label or "guest",
                    expires=item.expires,
                    runs_per_day=(
                        s.demo_code_runs_per_day if item.runs_per_day is None else item.runs_per_day
                    ),
                    max_runs=s.demo_code_max_runs if item.max_runs is None else item.max_runs,
                    plans_per_day=(
                        s.demo_code_plans_per_day
                        if item.plans_per_day is None
                        else item.plans_per_day
                    ),
                )
            )
        return parsed

    def grants(self) -> dict[str, Grant]:
        try:
            stat = self.path.stat()
            stamp: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            stamp = None
        with self._lock:
            if stamp != self._stamp:
                try:
                    merged = self._parse(self.settings.access_codes, "ACCESS_CODES")
                    if stamp is not None:
                        merged.update(
                            self._parse(self.path.read_text(encoding="utf-8"), self.path.name)
                        )
                    self._grants = {k: v for k, v in merged.items() if v is not None}
                except (OSError, ValueError, ValidationError) as exc:
                    log.error("Access codes are invalid; refusing all codes: %s", exc)
                    self._grants = {}
                self._stamp = stamp
            return dict(self._grants)

    def get(self, grant_id: str) -> Grant | None:
        grant = self.grants().get(grant_id)
        if grant is None or self.clock().date() > grant.expires:
            return None
        return grant

    def lookup(self, code: str) -> Grant | None:
        return self.get(code_id(code))


# ---------------------------------------------------------------- sessions


def sign_session(secret: str, grant_id: str, issued: int) -> str:
    payload = f"{grant_id}.{issued}"
    return f"{payload}.{keyed_hash(secret, 'session:' + payload)}"


def read_session(secret: str, value: str, max_age_s: int, now: int) -> str | None:
    """Return the grant id of a valid, unexpired session cookie, else None."""
    parts = value.split(".")
    if len(parts) != 3 or not parts[1].isdigit():
        return None
    grant_id, issued, mac = parts
    expected = keyed_hash(secret, f"session:{grant_id}.{issued}")
    if not hmac.compare_digest(mac, expected):
        return None
    if not 0 <= now - int(issued) <= max_age_s:
        return None
    return grant_id


# ---------------------------------------------------------------- run ownership


def _empty() -> dict[str, Any]:
    return {"owners": {}}


class Limits:
    """Persistent state for public demo mode on the data volume."""

    def __init__(self, settings: Settings, clock: Clock = utc_now) -> None:
        self.settings = settings
        self.path: Path = settings.data_dir / "public_limits.json"
        self.clock = clock
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return _empty()
        if not isinstance(data, dict):
            raise ValueError("public_limits.json is not a JSON object")
        for key, value in _empty().items():
            data.setdefault(key, value)
        return data

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        temporary.replace(self.path)

    def own(self, run_id: str, grant_id: str) -> None:
        with self._lock:
            data = self._read()
            data["owners"][run_id] = grant_id
            self._write(data)

    def owner(self, run_id: str) -> str | None:
        with self._lock:
            owner = self._read()["owners"].get(run_id)
        return owner if isinstance(owner, str) else None
