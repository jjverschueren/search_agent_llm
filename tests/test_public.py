"""Public demo mode: proxy gate and host checks."""

import pytest
from fakes import FakeSource, ScriptedLLM, settings
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_pipeline_api import DATA, router

from index_search.api import create_app

HOST = "demo.test"
PROXY = "p" * 40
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


def test_public_mode_refuses_to_start_half_configured(tmp_path):
    with pytest.raises(ValidationError, match="PROXY_SECRET"):
        public_settings(tmp_path, proxy_secret="")
    with pytest.raises(ValidationError, match="at least 32"):
        public_settings(tmp_path, proxy_secret="short")
    with pytest.raises(ValidationError, match="PUBLIC_HOST"):
        public_settings(tmp_path, public_host="https://bad.example")


def test_only_the_proxy_for_the_configured_host_gets_in(demo):
    client, _ = demo
    direct = client(headers={})
    for path in ("/", "/healthz", "/v1/runs", "/ui/app.js"):
        assert direct.get(path).status_code == 403, path
    wrong_secret = client(headers={**PROXIED, "X-Demo-Proxy-Secret": "x" * 40})
    assert wrong_secret.get("/healthz").status_code == 403
    wrong_host = client(headers={**PROXIED, "X-Demo-Host": "evil.example"})
    assert wrong_host.get("/healthz").status_code == 403
    proxied = client()
    assert proxied.get("/healthz").status_code == 200
    assert proxied.get("/healthz").json()["public"] is True
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert proxied.get(path).status_code == 404, path


def test_cross_site_requests_are_refused(demo):
    client, _ = demo
    http = client()
    evil = {"Origin": "https://evil.example"}
    assert http.get("/v1/runs", headers=evil).status_code == 403


def test_local_mode_keeps_docs_and_non_public_health(tmp_path):
    with TestClient(create_app(settings(tmp_path)), base_url="http://127.0.0.1:8000") as http:
        assert http.get("/healthz").json()["public"] is False
        assert http.get("/docs").status_code == 200
