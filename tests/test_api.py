import json

import pytest
from fastapi.testclient import TestClient

from evidence_first.api import create_app
from evidence_first.config import Settings

READER = {"Authorization": "Bearer test-reader"}
REVIEWER = {"Authorization": "Bearer test-reviewer"}
QUESTION = {"question": "Compare Chile and Peru inflation in 2023"}


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        reader_token="test-reader",
        reviewer_token="test-reviewer",
    )
    with TestClient(create_app(settings)) as http:
        yield http


def test_health_and_documentation(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/docs").status_code == 200
    assert "/v1/research" in client.get("/openapi.json").json()["paths"]


def test_query_authentication_required(client):
    response = client.post("/v1/research", json=QUESTION)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


def test_research_returns_validated_sources_and_no_credits(client):
    response = client.post("/v1/research", headers=READER, json=QUESTION)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["mode"] == "fixture"
    assert body["cost_usd"] == 0
    assert len(body["answer"]["numbers"]) == 2
    assert {claim["country"] for claim in body["answer"]["numbers"]} == {"CHL", "PER"}
    assert any(item["stage"] == "validation" for item in body["trace"])


def test_local_delivery_requires_explicit_digest_approval(client):
    result = client.post("/v1/research", headers=REVIEWER, json=QUESTION).json()
    payload = {"request_id": result["request_id"], "idempotency_key": "demo-report"}
    draft = client.post("/v1/reports", headers=REVIEWER, json=payload)
    assert draft.status_code == 201
    record = draft.json()
    report_id = record["id"]
    assert client.post(f"/v1/reports/{report_id}/publish", headers=REVIEWER).status_code == 409
    assert (
        client.post(
            f"/v1/reports/{report_id}/approve", headers=REVIEWER, json={"expected_digest": "0" * 64}
        ).status_code
        == 409
    )
    approved = client.post(
        f"/v1/reports/{report_id}/approve",
        headers=REVIEWER,
        json={"expected_digest": record["digest"]},
    )
    assert approved.json()["status"] == "approved"
    delivered = client.post(f"/v1/reports/{report_id}/publish", headers=REVIEWER)
    replay = client.post(f"/v1/reports/{report_id}/publish", headers=REVIEWER)
    assert delivered.json()["status"] == "delivered"
    assert replay.json() == delivered.json()
    same = client.post("/v1/reports", headers=REVIEWER, json=payload)
    assert same.json()["id"] == report_id


def test_reader_cannot_approve_or_read_other_owner_report(client):
    result = client.post("/v1/research", headers=REVIEWER, json=QUESTION).json()
    report = client.post(
        "/v1/reports",
        headers=REVIEWER,
        json={"request_id": result["request_id"], "idempotency_key": "a"},
    ).json()
    assert client.get(f"/v1/reports/{report['id']}", headers=READER).status_code == 404
    assert (
        client.post(
            f"/v1/reports/{report['id']}/approve",
            headers=READER,
            json={"expected_digest": report["digest"]},
        ).status_code
        == 403
    )


def test_cannot_forge_completed_research_at_report_endpoint(client):
    response = client.post(
        "/v1/reports",
        headers=REVIEWER,
        json={"request_id": "12345678-1234-1234-1234-123456789012", "idempotency_key": "a"},
    )
    assert response.status_code == 404
    forged = client.post(
        "/v1/reports",
        headers=REVIEWER,
        json={"response": {"status": "completed", "answer": "invented"}},
    )
    assert forged.status_code == 422


def test_cannot_draft_another_principals_result(client):
    result = client.post("/v1/research", headers=READER, json=QUESTION).json()
    draft = client.post(
        "/v1/reports",
        headers=REVIEWER,
        json={"request_id": result["request_id"], "idempotency_key": "a"},
    )
    assert draft.status_code == 404


def test_validation_response_does_not_echo_secret(client):
    secret = "private-value-" * 200
    response = client.post("/v1/research", headers=READER, json={"question": secret})
    assert response.status_code == 422
    assert "private-value" not in response.text


def test_per_principal_rate_limit(client):
    for _ in range(10):
        assert client.post("/v1/research", headers=READER, json=QUESTION).status_code == 200
    assert client.post("/v1/research", headers=READER, json=QUESTION).status_code == 429
    assert client.post("/v1/research", headers=REVIEWER, json=QUESTION).status_code == 200


def test_audit_records_trace_without_query_or_credentials(client, tmp_path):
    response = client.post("/v1/research", headers=READER, json=QUESTION).json()
    contents = (tmp_path / "audit.jsonl").read_text()
    record = json.loads(contents.splitlines()[-1])
    assert record["request_id"] == response["request_id"]
    assert "trace" in record
    assert "test-reader" not in contents
    assert QUESTION["question"] not in contents


def test_empty_auth_config_fails_closed(tmp_path):
    with TestClient(create_app(Settings(_env_file=None, data_dir=tmp_path))) as client:
        assert client.get("/healthz").status_code == 200
        assert client.post("/v1/research", headers=READER, json=QUESTION).status_code == 403
