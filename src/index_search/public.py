"""Public demo mode: access codes, signed sessions, quotas and spending caps.

Only used when PUBLIC_MODE=true. The service then runs as a single instance
behind a proxy that adds a shared-secret header, so plain JSON files on the
data volume, guarded by one lock, are enough to persist codes and counters.
"""

import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from index_search.config import Settings
from index_search.errors import DemoLimit

log = logging.getLogger(__name__)

COOKIE = "__Host-demo_session"
PROXY_HEADER = "x-demo-proxy-secret"
CLIENT_IP_HEADER = "x-demo-client-ip"
FORWARDED_HOST_HEADER = "x-demo-host"
SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
CODE_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{7,63}")
KEEP_DAYS = 3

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


async def verify_turnstile(
    http: httpx.AsyncClient, settings: Settings, token: str, remote_ip: str
) -> bool:
    """Cloudflare Turnstile server-side check; any failure means 'not verified'."""
    if not token or len(token) > 2048:
        return False
    try:
        response = await http.post(
            SITEVERIFY_URL,
            data={
                "secret": settings.turnstile_secret.get_secret_value(),
                "response": token,
                "remoteip": remote_ip,
            },
            timeout=10,
        )
        body = response.json()
    except (httpx.HTTPError, ValueError):
        return False
    return (
        isinstance(body, dict)
        and body.get("success") is True
        and body.get("hostname") == settings.public_host
    )


# ---------------------------------------------------------------- limits


def _empty() -> dict[str, Any]:
    return {"days": {}, "months": {}, "totals": {}, "owners": {}, "tickets": {}}


class Limits:
    """Per-code quotas, per-IP caps and global dollar caps in one JSON file.

    Dollar caps work by reservation: a plan or run first reserves its full
    budget (fails if that would cross the daily or monthly cap) and is settled
    to its real cost when it ends. A reservation interrupted by a restart
    stays charged in full, which errs on the safe side.
    """

    def __init__(self, settings: Settings, clock: Clock = utc_now) -> None:
        self.settings = settings
        self.path: Path = settings.data_dir / "public_limits.json"
        self.clock = clock
        self._lock = threading.Lock()

    # -- storage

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

    def _keys(self) -> tuple[str, str]:
        today = self.clock().date()
        return today.isoformat(), today.strftime("%Y-%m")

    def _prune(self, data: dict[str, Any]) -> None:
        oldest = (self.clock().date() - timedelta(days=KEEP_DAYS)).isoformat()
        data["days"] = {k: v for k, v in data["days"].items() if k >= oldest}
        months = sorted(data["months"])[-3:]
        data["months"] = {k: data["months"][k] for k in months}
        data["tickets"] = {k: v for k, v in data["tickets"].items() if v["day"] >= oldest}

    @staticmethod
    def _day(data: dict[str, Any], key: str) -> dict[str, Any]:
        day: dict[str, Any] = data["days"].setdefault(key, {})
        for field, value in (("usd", 0.0), ("ips", {}), ("codes", {}), ("failures", {})):
            day.setdefault(field, value)
        return day

    # -- operations

    def admit(self, kind: Literal["plan", "run"], grant: Grant, ip: str, reserve_usd: float) -> str:
        """Check every cap, count the request and reserve its budget. Returns a ticket."""
        s = self.settings
        with self._lock:
            data = self._read()
            self._prune(data)
            day_key, month_key = self._keys()
            day = self._day(data, day_key)
            if day["ips"].get(ip, 0) >= s.demo_ip_daily_requests:
                raise DemoLimit(
                    "This network reached today's demo limit. Please come back tomorrow."
                )
            usage = day["codes"].setdefault(grant.id, {"plans": 0, "runs": 0})
            if kind == "plan" and usage["plans"] >= grant.plans_per_day:
                raise DemoLimit(
                    f"Your access code reached today's limit of {grant.plans_per_day} plans."
                )
            if kind == "run":
                if data["totals"].get(grant.id, 0) >= grant.max_runs:
                    raise DemoLimit(f"Your access code has used all {grant.max_runs} of its runs.")
                if usage["runs"] >= grant.runs_per_day:
                    raise DemoLimit(
                        f"Your access code reached today's limit of {grant.runs_per_day} runs."
                    )
            if day["usd"] + reserve_usd > s.demo_daily_usd:
                raise DemoLimit(
                    "The demo reached its spending cap for today. Please come back tomorrow."
                )
            month_usd = data["months"].get(month_key, 0.0)
            if month_usd + reserve_usd > s.demo_monthly_usd:
                raise DemoLimit("The demo reached its spending cap for this month.")
            day["ips"][ip] = day["ips"].get(ip, 0) + 1
            usage[f"{kind}s"] += 1
            if kind == "run":
                data["totals"][grant.id] = data["totals"].get(grant.id, 0) + 1
            day["usd"] += reserve_usd
            data["months"][month_key] = month_usd + reserve_usd
            self._touch_grant(data, grant.id, plans=1 if kind == "plan" else 0)
            ticket = secrets.token_hex(8)
            data["tickets"][ticket] = {"day": day_key, "month": month_key, "usd": reserve_usd}
            self._write(data)
            return ticket

    def _touch_grant(
        self, data: dict[str, Any], grant_id: str, *, opens: int = 0, plans: int = 0
    ) -> None:
        now_iso = self.clock().isoformat()
        grant_stats = data.setdefault("grant_stats", {})
        entry = grant_stats.setdefault(
            grant_id,
            {"opens": 0, "plans": 0, "runs": 0, "first_at": now_iso, "last_at": now_iso},
        )
        entry["opens"] = int(entry.get("opens", 0)) + opens
        entry["plans"] = int(entry.get("plans", 0)) + plans
        entry["runs"] = max(int(entry.get("runs", 0)), int(data.get("totals", {}).get(grant_id, 0)))
        entry["last_at"] = now_iso

    def seen(self, grant_id: str) -> None:
        """Record that an access code was validated to start a demo session."""
        with self._lock:
            data = self._read()
            self._prune(data)
            self._touch_grant(data, grant_id, opens=1)
            self._write(data)

    def all_usage(self) -> dict[str, dict[str, Any]]:
        """Aggregate opens, plans, and runs per grant id without storing any raw code."""
        with self._lock:
            data = self._read()
        stats = data.get("grant_stats", {})
        totals = data.get("totals", {})
        recent_plans: dict[str, int] = {}
        recent_runs: dict[str, int] = {}
        for day_entry in data.get("days", {}).values():
            for gid, counts in day_entry.get("codes", {}).items():
                recent_plans[gid] = recent_plans.get(gid, 0) + int(counts.get("plans", 0))
                recent_runs[gid] = recent_runs.get(gid, 0) + int(counts.get("runs", 0))
        all_ids = set(stats) | set(totals) | set(recent_plans) | set(recent_runs)
        out: dict[str, dict[str, Any]] = {}
        for gid in all_ids:
            entry = stats.get(gid, {})
            opens = int(entry.get("opens", 0))
            plans = max(int(entry.get("plans", 0)), recent_plans.get(gid, 0))
            runs = max(int(entry.get("runs", 0)), int(totals.get(gid, 0)), recent_runs.get(gid, 0))
            if opens or plans or runs:
                out[gid] = {
                    "opens": opens,
                    "plans": plans,
                    "runs": runs,
                    "first_at": str(entry.get("first_at", "")),
                    "last_at": str(entry.get("last_at", "")),
                }
        return out

    def settle(self, ticket: str, actual_usd: float) -> None:
        """Replace a reservation by the real cost (never below zero)."""
        with self._lock:
            data = self._read()
            held = data["tickets"].pop(ticket, None)
            if held is None:
                return
            delta = max(actual_usd, 0.0) - held["usd"]
            if held["day"] in data["days"]:
                day = data["days"][held["day"]]
                day["usd"] = max(day.get("usd", 0.0) + delta, 0.0)
            if held["month"] in data["months"]:
                data["months"][held["month"]] = max(data["months"][held["month"]] + delta, 0.0)
            self._write(data)

    def own(self, run_id: str, grant_id: str) -> None:
        with self._lock:
            data = self._read()
            data["owners"][run_id] = grant_id
            self._write(data)

    def owner(self, run_id: str) -> str | None:
        with self._lock:
            owner = self._read()["owners"].get(run_id)
        return owner if isinstance(owner, str) else None

    def blocked(self, ip: str) -> bool:
        """Too many failed access attempts from this network today."""
        with self._lock:
            day = self._read()["days"].get(self._keys()[0], {})
        return (
            int(day.get("failures", {}).get(ip, 0)) >= self.settings.demo_ip_daily_access_failures
        )

    def failed(self, ip: str) -> None:
        with self._lock:
            data = self._read()
            self._prune(data)
            failures = self._day(data, self._keys()[0])["failures"]
            failures[ip] = failures.get(ip, 0) + 1
            self._write(data)

    def usage(self, grant: Grant) -> dict[str, Any]:
        with self._lock:
            data = self._read()
        day = data["days"].get(self._keys()[0], {})
        used = day.get("codes", {}).get(grant.id, {})
        return {
            "label": grant.label,
            "expires": grant.expires.isoformat(),
            "runs_today": used.get("runs", 0),
            "runs_per_day": grant.runs_per_day,
            "runs_total": data["totals"].get(grant.id, 0),
            "max_runs": grant.max_runs,
            "plans_today": used.get("plans", 0),
            "plans_per_day": grant.plans_per_day,
        }
