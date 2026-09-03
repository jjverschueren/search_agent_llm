"""Owner-isolated local reports with an explicit, digest-bound approval gate.

Delivery marks the immutable SQLite report as delivered. It never sends email,
invokes a webhook, or writes a caller-selected file.
"""

import hashlib
import hmac
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from evidence_first.errors import AppError
from evidence_first.schemas import Principal, ResearchResponse
from evidence_first.security import PermissionDenied


class ReportNotFound(AppError):
    code = "report_not_found"
    status_code = 404


class ReportConflict(AppError):
    code = "report_conflict"
    status_code = 409


def _require(principal: Principal, scope: str) -> None:
    if scope not in principal.scopes:
        raise PermissionDenied("This operation requires additional permissions")


def _digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _valid_id(report_id: str) -> None:
    try:
        valid = str(UUID(report_id)) == report_id
    except (ValueError, AttributeError):
        valid = False
    if not valid:
        raise ReportNotFound("Report not found")


class ReportStore:
    def __init__(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self.path = data_dir / "reports.sqlite3"
        with self._connection() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS reports (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'approved', 'delivered')),
                    digest TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    approved_at TEXT,
                    delivered_at TEXT,
                    idempotency_key TEXT,
                    UNIQUE(owner_id, idempotency_key)
                )
            """)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _record(row: sqlite3.Row) -> dict[str, Any]:
        # Corrupt digest storage must fail as a domain error, not leak an internal
        # TypeError from compare_digest when SQLite contains non-ASCII data.
        if (
            not isinstance(row["content"], str)
            or not isinstance(row["digest"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", row["digest"])
            or not hmac.compare_digest(_digest(row["content"]), row["digest"])
        ):
            raise ReportConflict("Stored report integrity check failed")
        return {
            "id": row["id"],
            "owner_id": row["owner_id"],
            "status": row["status"],
            "digest": row["digest"],
            "content": json.loads(row["content"]),
            "created_at": row["created_at"],
            "approved_at": row["approved_at"],
            "delivered_at": row["delivered_at"],
        }

    @staticmethod
    def _owned(connection: sqlite3.Connection, report_id: str, principal: Principal) -> sqlite3.Row:
        _valid_id(report_id)
        row = connection.execute(
            "SELECT * FROM reports WHERE id = ? AND owner_id = ?",
            (report_id, principal.user_id),
        ).fetchone()
        if row is None:
            # Do not reveal whether another user's report exists.
            raise ReportNotFound("Report not found")
        return cast(sqlite3.Row, row)

    def create(
        self,
        response: ResearchResponse,
        principal: Principal,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        _require(principal, "research:read")
        if response.status != "completed" or response.answer.abstained:
            raise ReportConflict("Only completed, non-abstained research can become a report")
        if idempotency_key is not None and not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,128}", idempotency_key
        ):
            raise ReportConflict("Idempotency key must be 1-128 safe ASCII characters")
        # Exclude traces, prompts, timing and provider raw responses from reports.
        content = json.dumps(
            {
                "request_id": response.request_id,
                "mode": response.mode,
                "model": response.model,
                "answer": response.answer.model_dump(mode="json"),
                "evidence": [item.model_dump(mode="json") for item in response.evidence],
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        digest = _digest(content)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if idempotency_key is not None:
                previous = connection.execute(
                    "SELECT * FROM reports WHERE owner_id = ? AND idempotency_key = ?",
                    (principal.user_id, idempotency_key),
                ).fetchone()
                if previous is not None:
                    record = self._record(previous)
                    if not hmac.compare_digest(digest, record["digest"]):
                        raise ReportConflict(
                            "Idempotency key was already used for different content"
                        )
                    return record
            report_id = str(uuid4())
            connection.execute(
                "INSERT INTO reports (id, owner_id, status, digest, content, created_at, idempotency_key) "
                "VALUES (?, ?, 'pending', ?, ?, ?, ?)",
                (
                    report_id,
                    principal.user_id,
                    digest,
                    content,
                    datetime.now(UTC).isoformat(),
                    idempotency_key,
                ),
            )
            return self._record(self._owned(connection, report_id, principal))

    def get(self, report_id: str, principal: Principal) -> dict[str, Any]:
        _require(principal, "research:read")
        with self._connection() as connection:
            return self._record(self._owned(connection, report_id, principal))

    def approve(self, report_id: str, principal: Principal, expected_digest: str) -> dict[str, Any]:
        _require(principal, "report:approve")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._record(self._owned(connection, report_id, principal))
            if not hmac.compare_digest(record["digest"].encode(), expected_digest.encode()):
                raise ReportConflict("Approval digest does not match the inspected report")
            if record["status"] == "pending":
                connection.execute(
                    "UPDATE reports SET status = 'approved', approved_at = ? WHERE id = ?",
                    (datetime.now(UTC).isoformat(), report_id),
                )
            # Replayed approval is harmless, including after delivery.
            return self._record(self._owned(connection, report_id, principal))

    def publish(self, report_id: str, principal: Principal) -> dict[str, Any]:
        _require(principal, "report:approve")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._record(self._owned(connection, report_id, principal))
            if record["status"] == "pending":
                raise ReportConflict("Explicit approval is required before local delivery")
            if record["status"] == "approved":
                connection.execute(
                    "UPDATE reports SET status = 'delivered', delivered_at = ? WHERE id = ?",
                    (datetime.now(UTC).isoformat(), report_id),
                )
            return self._record(self._owned(connection, report_id, principal))
