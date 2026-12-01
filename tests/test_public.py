"""Public demo mode: proxy gate, access codes, signed sessions and run scoping."""

import asyncio
import json

import pytest
from fakes import FakeSource, ScriptedLLM, plan, settings
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_pipeline_api import DATA, router

from index_search.api import create_app
from index_search.pipeline import RunStore
from index_search.public import (
    COOKIE,
    CodeBook,
    code_id,
    read_session,
    sign_session,
)

HOST = "demo.test"
PROXY = "p" * 40
SESSION = "s" * 40
CODES = {
    "acme-demo-1234": {"label": "Acme", "expires": "2099-12-31"},
    "beta-demo-5678": {"label": "Beta", "expires": "2099-12-31"},
    "old-demo-0000": {"label": "Old", "expires": "2020-01-01"},
}
PROXIED = {
    "X-Demo-Proxy-Secret": PROXY,
    "X-Demo-Host": HOST,
    "X-Demo-Client-IP": "203.0.113.7",
}


def public_settings(tmp_path, **overrides):
    values = {
        "public_mode": True,
        "public_host": HOST,
        "proxy_secret": PROXY,
        "session_secret": SESSION,
        "access_codes": json.dumps(CODES),
        "public_example_url": "https://example.org/projects/index-search/",
    }
    values.update(overrides)
    return settings(tmp_path, **values)


@pytest.fixture
def demo(tmp_path):
    """Yields a factory of proxied clients sharing one public app."""
    config = public_settings(tmp_path)
    app = create_app(
        config,
        llm_factory=lambda s, http: ScriptedLLM(route=router()),
        sources_factory=lambda s, http: {"worldbank": FakeSource(data=DATA)},
    )
    clients = []

    def client(headers=PROXIED, origin=True):
        extra = {"Origin": f"https://{HOST}"} if origin else {}
        http = TestClient(app, base_url=f"https://{HOST}", headers={**headers, **extra})
        http.__enter__()
        clients.append(http)
        return http

    yield client, config
    for http in reversed(clients):
        http.__exit__(None, None, None)


def login(http, code="acme-demo-1234"):
    return http.post("/v1/access", json={"code": code})


def wait(http, run_id):
    for _ in range(100):
        body = http.get(f"/v1/runs/{run_id}").json()
        if body["state"]["status"] in ("completed", "failed"):
            return body
        asyncio.run(asyncio.sleep(0.05))
    raise AssertionError("run did not finish")


def run_once(http):
    drafted = http.post("/v1/plan", json={"request": "population aged 65+ for Chile and Japan"})
    assert drafted.status_code == 200, drafted.text
    return http.post("/v1/runs", json={"request": "population", "plan": drafted.json()["plan"]})


# ---------------------------------------------------------------- configuration


def test_public_mode_refuses_to_start_half_configured(tmp_path):
    with pytest.raises(ValidationError, match="PROXY_SECRET"):
        public_settings(tmp_path, proxy_secret="")
    with pytest.raises(ValidationError, match="at least 32"):
        public_settings(tmp_path, session_secret="short")


# ---------------------------------------------------------------- proxy gate


def test_only_the_proxy_for_the_configured_host_gets_in(demo):
    client, _ = demo
    direct = client(headers={})
    for path in ("/", "/healthz", "/access", "/v1/runs", "/ui/app.js"):
        assert direct.get(path).status_code == 403, path
    wrong_secret = client(headers={**PROXIED, "X-Demo-Proxy-Secret": "x" * 40})
    assert wrong_secret.get("/healthz").status_code == 403
    wrong_host = client(headers={**PROXIED, "X-Demo-Host": "evil.example"})
    assert wrong_host.get("/healthz").status_code == 403
    proxied = client()
    assert proxied.get("/healthz").status_code == 200
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert proxied.get(path).status_code == 404, path


def test_cross_site_requests_are_refused(demo):
    client, _ = demo
    http = client()
    assert login(http).status_code == 200
    evil = {"Origin": "https://evil.example"}
    assert http.get("/v1/runs", headers=evil).status_code == 403
    assert http.post("/v1/access", json={"code": "x" * 8}, headers=evil).status_code == 403


# ---------------------------------------------------------------- access codes


def test_pages_ask_for_an_access_code_first(demo):
    client, _ = demo
    http = client()
    page = http.get("/", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/access"
    access = http.get("/access")
    assert "https://example.org/projects" in access.text
    refused = http.get("/v1/runs")
    assert refused.status_code == 401
    assert refused.json()["error"]["code"] == "access_required"
    assert http.get("/healthz").json()["public"] is True


def test_code_exchange_sets_a_signed_httponly_cookie(demo):
    client, _ = demo
    http = client()
    assert login(http, code="nope-nope-nope").status_code == 403
    assert login(http, code="old-demo-0000").status_code == 403  # expired
    entered = login(http, code="  ACME-demo-1234 ")
    assert entered.status_code == 200 and entered.json() == {"label": "Acme"}
    cookie = entered.headers["set-cookie"].lower()
    assert cookie.startswith(COOKIE.lower()) and "acme" not in cookie
    for flag in ("httponly", "secure", "samesite=strict", "path=/"):
        assert flag in cookie, flag
    assert http.get("/", follow_redirects=False).status_code == 200
    me = http.get("/v1/me").json()
    assert me["label"] == "Acme" and me["runs_per_day"] == 3 and me["max_runs"] == 10


def test_forged_or_stale_sessions_are_rejected(demo):
    client, _ = demo
    http = client()
    forged = sign_session("x" * 40, code_id("acme-demo-1234"), 2_000_000_000)
    http.cookies.set(COOKIE, forged, domain=HOST)
    assert http.get("/v1/runs").status_code == 401
    good = sign_session(SESSION, "abc", 1000)
    assert read_session(SESSION, good, 60, 1030) == "abc"
    assert read_session(SESSION, good, 60, 1100) is None  # too old
    assert read_session(SESSION, good[:-1] + "0", 60, 1030) is None


def test_code_file_on_the_volume_adds_and_revokes_codes(tmp_path):
    config = public_settings(tmp_path)
    book = CodeBook(config)
    assert book.lookup("acme-demo-1234") is not None
    config.data_dir.mkdir(parents=True)
    path = config.data_dir / "access_codes.json"
    path.write_text(
        json.dumps(
            {
                "acme-demo-1234": {"expires": "2099-01-01", "disabled": True},
                "gamma-demo-0001": {"label": "Gamma", "expires": "2099-01-01", "max_runs": 2},
            }
        )
    )
    assert book.lookup("acme-demo-1234") is None
    gamma = book.lookup("GAMMA-demo-0001")
    assert gamma is not None and gamma.max_runs == 2 and gamma.runs_per_day == 3
    path.write_text("{not json")
    assert book.lookup("gamma-demo-0001") is None  # invalid file fails closed
    assert book.lookup("beta-demo-5678") is None


# ---------------------------------------------------------------- run scoping


def test_each_code_only_sees_its_own_runs_and_the_example(demo):
    client, config = demo
    example_id = "20260101-000000-demo-abcd"
    example = config.examples_dir / "runs" / example_id
    example.mkdir(parents=True)
    state = RunStore(config).create(plan(), "demo").model_copy(update={"id": example_id})
    (example / "run.json").write_text(state.model_dump_json())

    acme, beta = client(), client()
    assert login(acme).status_code == 200
    assert login(beta, code="beta-demo-5678").status_code == 200
    started = run_once(acme)
    assert started.status_code == 202
    run_id = started.json()["id"]
    assert wait(acme, run_id)["state"]["status"] == "completed"

    mine = {r["id"] for r in acme.get("/v1/runs").json()}
    theirs = {r["id"] for r in beta.get("/v1/runs").json()}
    assert run_id in mine and example_id in mine
    assert run_id not in theirs and example_id in theirs
    assert beta.get(f"/v1/runs/{run_id}").status_code == 404
    assert beta.get(f"/v1/runs/{run_id}/files/panel.xlsx").status_code == 404
    assert acme.get(f"/v1/runs/{run_id}/files/panel.xlsx").status_code == 200
    assert beta.get(f"/v1/runs/{example_id}").status_code == 200


# ---------------------------------------------------------------- local mode unchanged


def test_local_mode_has_no_access_flow(tmp_path):
    with TestClient(create_app(settings(tmp_path)), base_url="http://127.0.0.1:8000") as http:
        assert http.get("/access", follow_redirects=False).headers["location"] == "/"
        assert http.post("/v1/access", json={"code": "acme-demo-1234"}).status_code == 404
        assert http.get("/v1/me").json() == {"public": False}
        assert http.get("/healthz").json()["public"] is False
        assert http.get("/docs").status_code == 200
