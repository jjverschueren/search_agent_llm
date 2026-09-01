import json

import pytest

from evidence_first.config import Settings
from evidence_first.security import PermissionDenied, audit_event, authenticate, redact


def settings(reader="local-reader", reviewer="local-reviewer"):
    return Settings(_env_file=None, reader_token=reader, reviewer_token=reviewer)


def test_authentication_grants_only_explicit_scopes():
    reader = authenticate("local-reader", settings())
    reviewer = authenticate("local-reviewer", settings())
    assert reader.scopes == frozenset({"research:read"})
    assert reviewer.scopes == frozenset({"research:read", "report:approve"})
    assert reader.user_id != reviewer.user_id


@pytest.mark.parametrize(
    "reader,reviewer,supplied",
    [
        ("", "", ""),
        ("", "reviewer", "reviewer"),
        ("reader", "", "reader"),
        ("same", "same", "same"),
        ("reader", "reviewer", "incorrect"),
        ("reader", "reviewer", ""),
        ("reader", "reviewer", "réviewer"),
        (" ", "reviewer", " "),
        ("reader", "\t", "reader"),
        ("reader token", "reviewer", "reader token"),
        ("reader", "réviewer", "réviewer"),
    ],
)
def test_authentication_fails_closed(reader, reviewer, supplied):
    with pytest.raises(PermissionDenied):
        authenticate(supplied, settings(reader, reviewer))


@pytest.mark.parametrize(
    "secret",
    [
        "hello@example.com",
        "+56 9 1234 5678",
        "(415) 555-1234",
        "+56912345678",
        "+1 (415) 555-1234",
        "415-555-1234",
        "sk-or-v1-1234567890abcdef1234567890abcdef",
        "sk-ant-api03-1234567890abcdef",
        "ghp_1234567890abcdefghijklmnop",
        "api_key=custom-secret-value",
        "Authorization: Bearer arbitrary-credential",
        "password: my-password",
    ],
)
def test_redaction_removes_pii_and_credential_shapes(secret):
    cleaned = redact(f"Diagnostic {secret} done")
    assert secret not in cleaned
    assert "[REDACTED]" in cleaned


@pytest.mark.parametrize(
    "evidence",
    [
        "7.581234567890123",
        "-1.0123456789",
        "12345678901.12345678901",
        "2024-01-01",
        "2026-09-03T12:00:00+00:00",
        "2023 2024 2025",
        "GDP in current USD: 335533330000",
        "1.234567890123e+10",
        "Growth was 7.581234567890123 percent in 2024, retrieved 2026-09-03.",
    ],
)
def test_redaction_preserves_economic_values_and_dates(evidence):
    assert redact(evidence) == evidence


def test_redaction_removes_phone_without_corrupting_adjacent_evidence():
    text = "Contact +56 9 1234 5678; growth 7.581234567890123; date 2024-01-01."
    assert redact(text) == "Contact [REDACTED]; growth 7.581234567890123; date 2024-01-01."


@pytest.mark.parametrize("phone", ["+56 9 1234 5678", "(415) 555-1234", "415-555-1234"])
def test_redaction_handles_phone_at_end_of_sentence(phone):
    assert redact(f"Contact {phone}.") == "Contact [REDACTED]."


def test_audit_excludes_payloads_and_recursively_redacts(tmp_path):
    path = tmp_path / "logs" / "audit.jsonl"
    event = {
        "event": "report_approved",
        "report_id": "a-random-id",
        "prompt": "do not record this",
        "raw_response": "upstream-secret",
        "details": {
            "authorization": "arbitrary-auth-secret",
            "api_key": "arbitrary-key",
            "credentials": {"user": "private-identity", "passphrase": "private-passphrase"},
            "messages": [{"role": "user", "content": "confidential"}],
            "nested": [{"email": "hello@example.com", "label": "Bearer fake-credential"}],
            "elapsed_ms": 12.5,
            "completion_tokens": 42,
        },
    }
    audit_event(path, event)
    audit_event(path, {"event": "report_delivered"})
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    record = json.loads(lines[0])
    assert record["event"] == "report_approved"
    assert record["details"]["elapsed_ms"] == 12.5
    assert record["details"]["completion_tokens"] == 42
    assert "recorded_at" in record
    for forbidden in (
        "do not record",
        "upstream-secret",
        "arbitrary-auth",
        "arbitrary-key",
        "confidential",
        "hello@example.com",
        "fake-credential",
        "private-identity",
        "private-passphrase",
    ):
        assert forbidden not in lines[0]
    assert event["details"]["nested"][0]["email"] == "hello@example.com"
