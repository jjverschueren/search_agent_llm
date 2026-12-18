"""Public demo mode: proxy gate, access codes, run scoping, quotas and spending caps."""

import asyncio
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeSource, ScriptedLLM, plan, settings
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_pipeline_api import DATA, router

from index_search.api import create_app
from index_search.errors import DemoLimit
from index_search.pipeline import RunStore
from index_search.public import (
    COOKIE,
    CodeBook,
    Grant,
    Limits,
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
    "tiny-demo-9999": {
        "label": "Tiny",
        "expires": "2099-12-31",
        "runs_per_day": 1,
        "plans_per_day": 2,
    },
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
        "turnstile_site_key": "site-key-123",
        "turnstile_secret": "turnstile-secret",
        "access_codes": json.dumps(CODES),
        "public_example_url": "https://example.org/projects/index-search/",
    }
    values.update(overrides)
    return settings(tmp_path, **values)


async def captcha(token, ip):
    return token == "human"


@pytest.fixture
def demo(tmp_path):
    """Yields a factory of proxied clients sharing one public app."""
    config = public_settings(tmp_path)
    app = create_app(
        config,
        llm_factory=lambda s, http: ScriptedLLM(route=router()),
        sources_factory=lambda s, http: {"worldbank": FakeSource(data=DATA)},
        captcha=captcha,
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


def login(http, code="acme-demo-1234", token="human"):
    return http.post("/v1/access", json={"code": code, "token": token})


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
    with pytest.raises(ValidationError, match="TURNSTILE_SECRET"):
        public_settings(tmp_path, turnstile_secret="")


def test_public_mode_lowers_budgets_unless_set_explicitly(tmp_path):
    local = settings(tmp_path)
    assert (local.run_budget_usd, local.plan_budget_usd) == (1.0, 0.10)
    public = public_settings(tmp_path)
    assert (public.run_budget_usd, public.plan_budget_usd) == (0.50, 0.15)
    assert public_settings(tmp_path, run_budget_usd=0.4).run_budget_usd == 0.4


# ---------------------------------------------------------------- proxy gate


def test_only_the_proxy_for_the_configured_host_gets_in(demo):
    client, _ = demo
    direct = client(headers={})
    for path in ("/", "/healthz", "/v1/health", "/access", "/v1/runs", "/ui/app.js"):
        assert direct.get(path).status_code == 403, path
    wrong_secret = client(headers={**PROXIED, "X-Demo-Proxy-Secret": "x" * 40})
    assert wrong_secret.get("/healthz").status_code == 403
    wrong_host = client(headers={**PROXIED, "X-Demo-Host": "evil.example"})
    assert wrong_host.get("/healthz").status_code == 403
    proxied = client()
    assert proxied.get("/healthz").status_code == 200
    # The web page uses /v1/health: Cloud Run answers /healthz itself.
    assert proxied.get("/v1/health").json() == proxied.get("/healthz").json()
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


def test_visitors_can_write_a_query_but_cannot_run_the_agents_without_a_code(demo):
    client, _ = demo
    http = client()
    page = http.get("/", follow_redirects=False)
    assert page.status_code == 200
    assert '<textarea id="request"' in page.text
    assert "Enter an invite access code to run a live query." in page.text
    assert 'data-sitekey="site-key-123"' in page.text
    assert 'id="request-card" aria-labelledby="request-title" hidden' not in page.text
    assert "https://challenges.cloudflare.com" in page.headers["content-security-policy"]
    assert http.get("/v1/examples").status_code == 200
    assert http.get("/v1/me").status_code == 401
    request = "population aged 65+ for Chile and Japan"
    assert http.post("/v1/plan", json={"request": request}).status_code == 401
    assert http.post("/v1/runs", json={}).status_code == 401
    access = http.get("/access")
    assert "site-key-123" in access.text and "https://example.org/projects" in access.text
    assert "https://challenges.cloudflare.com" in access.headers["content-security-policy"]


def test_public_example_is_bundled_only_and_does_not_spend_or_expose_private_runs(demo):
    client, config = demo
    bundled = Path(__file__).resolve().parents[1] / "examples" / "runs"
    shutil.copytree(bundled, config.examples_dir / "runs")
    http = client()
    body = http.get("/v1/example").json()
    assert body["state"]["example"] is True
    assert body["preview"]["panel"]["total"] > 0
    assert "panel.xlsx" in body["state"]["files"]
    # Even an identically named private run (and a forged example flag) cannot leak.
    shadow = config.runs_dir / body["state"]["id"]
    shadow.mkdir(parents=True)
    private = {**body["state"], "request": "CONFIDENTIAL COMPANY QUESTION"}
    (shadow / "run.json").write_text(json.dumps(private), encoding="utf-8")
    (shadow / "panel.csv").write_text("period,private\n2024,SECRET\n", encoding="utf-8")
    assert "CONFIDENTIAL" not in http.get("/v1/example").text
    assert "SECRET" not in http.get("/v1/example/files/panel.csv").text
    assert http.get("/v1/example/files/panel.xlsx").content[:2] == b"PK"
    assert http.get("/v1/runs").status_code == 401
    assert http.get(f"/v1/runs/{body['state']['id']}").status_code == 401
    assert http.app.state.runtime.llm.calls == []
    assert not http.app.state.runtime.limits.path.exists()


def test_public_example_rejects_untrusted_requests_and_non_deliverable_files(demo):
    client, config = demo
    bundled = Path(__file__).resolve().parents[1] / "examples" / "runs"
    shutil.copytree(bundled, config.examples_dir / "runs")
    http = client()
    for path in ("/v1/example", "/v1/example/files/panel.xlsx"):
        assert client(headers={}).get(path).status_code == 403
        assert http.get(path, headers={"Origin": "https://evil.test"}).status_code == 403
    for name in ("run.json", ".env", "..%2F.env", "private.xlsx"):
        assert http.get(f"/v1/example/files/{name}").status_code == 404


def test_example_does_not_fall_back_to_private_runs(demo):
    client, config = demo
    private = RunStore(config).create(plan(), "Private company request")
    private.status, private.example = "completed", True
    RunStore(config).save(private)
    http = client()
    assert http.get("/v1/example").status_code == 404
    assert http.get("/v1/example/files/panel.xlsx").status_code == 404
    refused = http.get("/v1/runs")
    assert refused.status_code == 401
    assert refused.json()["error"]["code"] == "access_required"
    health = http.get("/healthz").json()
    assert health["public"] is True and health["run_budget_usd"] == 0.50


def test_code_exchange_sets_a_signed_httponly_cookie(demo):
    client, _ = demo
    http = client()
    assert login(http, token="robot").status_code == 403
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


def test_repeated_failures_block_the_network(tmp_path):
    config = public_settings(tmp_path, demo_ip_daily_access_failures=2)
    with TestClient(
        create_app(config, captcha=captcha),
        base_url=f"https://{HOST}",
        headers={**PROXIED, "Origin": f"https://{HOST}"},
    ) as http:
        assert login(http, code="wrong-code-1").status_code == 403
        assert login(http, token="robot").status_code == 403
        blocked = login(http)
        assert blocked.status_code == 429 and blocked.json()["error"]["code"] == "demo_limit"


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


# ---------------------------------------------------------------- quotas and caps


def test_switch_codes_in_one_session_after_three_runs(demo):
    client, config = demo
    http = client()
    codes = {
        "three-demo": {"expires": "2099-12-31", "max_runs": 3, "runs_per_day": 3},
        "next-demo": {"expires": "2099-12-31", "max_runs": 100, "runs_per_day": 100},
        "empty-demo": {"expires": "2099-12-31", "max_runs": 0},
        "daily-demo": {"expires": "2099-12-31", "runs_per_day": 0},
    }
    config.data_dir.mkdir(parents=True, exist_ok=True)
    (config.data_dir / "access_codes.json").write_text(json.dumps(codes))
    assert login(http, code="three-demo").status_code == 200
    for _ in range(3):
        run_id = run_once(http).json()["id"]
        wait(http, run_id)
    quota = http.get("/v1/me").json()
    assert quota["runs_total"] == quota["max_runs"] == 3
    assert run_once(http).status_code == 429
    assert login(http, code="wrong-code").status_code == 403
    switch = {"token": "human", "require_runs": True}
    for code in ("empty-demo", "daily-demo"):
        refused = http.post("/v1/access", json={**switch, "code": code})
        assert refused.status_code == 429
        assert "set-cookie" not in refused.headers
    assert http.get(f"/v1/runs/{run_id}/files/panel.xlsx").status_code == 200
    assert http.post("/v1/access", json={**switch, "code": "next-demo"}).status_code == 200
    quota = http.get("/v1/me").json()
    assert quota["max_runs"] == quota["runs_per_day"] == 100
    assert quota["runs_total"] == 0
    assert http.get(f"/v1/runs/{run_id}").status_code == 404
    wait(http, run_once(http).json()["id"])
    assert http.get("/v1/me").json()["runs_total"] == 1
    assert login(http, code="three-demo").status_code == 200
    assert http.get("/v1/me").json()["runs_total"] == 3


def test_per_code_quotas_and_settled_cost(demo):
    client, config = demo
    http = client()
    assert login(http, code="tiny-demo-9999").status_code == 200
    first = run_once(http)
    assert first.status_code == 202
    wait(http, first.json()["id"])
    second = run_once(http)  # second plan is allowed, second run is not
    assert second.status_code == 429
    assert "limit of 1 runs" in second.json()["error"]["message"]
    third = http.post("/v1/plan", json={"request": "population aged 65+ for Chile"})
    assert third.status_code == 429 and "2 plans" in third.json()["error"]["message"]
    # Reservations were settled to the real (tiny) model cost, not the full budget.
    ledger = json.loads((config.data_dir / "public_limits.json").read_text())
    day = next(iter(ledger["days"].values()))
    assert 0 < day["usd"] < 0.05
    assert ledger["tickets"] == {}


def test_spending_cap_reaches_the_ui_with_the_example_link(tmp_path):
    config = public_settings(tmp_path, demo_daily_usd=0.04)  # below one plan budget
    app = create_app(
        config,
        llm_factory=lambda s, http: ScriptedLLM(route=router()),
        sources_factory=lambda s, http: {"worldbank": FakeSource(data=DATA)},
        captcha=captcha,
    )
    with TestClient(
        app, base_url=f"https://{HOST}", headers={**PROXIED, "Origin": f"https://{HOST}"}
    ) as http:
        assert login(http).status_code == 200
        capped = http.post("/v1/plan", json={"request": "population aged 65+ for Chile"})
        assert capped.status_code == 429
        assert capped.json()["error"]["code"] == "demo_limit"
        assert "spending cap for today" in capped.json()["error"]["message"]
        assert http.get("/healthz").json()["example_url"].startswith("https://example.org/")
        script = http.get("/ui/app.js").text
        assert "demo_limit" in script and "innerHTML" not in script
        assert "innerHTML" not in http.get("/ui/access.js").text


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 12, tzinfo=UTC)

    def __call__(self):
        return self.now


GRANT = Grant(
    id="g1",
    label="G",
    expires=datetime(2099, 1, 1).date(),
    runs_per_day=100,
    max_runs=100,
    plans_per_day=100,
)


def test_daily_and_monthly_dollar_caps_use_reservations(tmp_path):
    clock = Clock()
    config = public_settings(tmp_path, demo_daily_usd=0.30, demo_monthly_usd=0.50)
    limits = Limits(config, clock)
    ticket = limits.admit("plan", GRANT, "ip1", 0.05)
    first = limits.admit("run", GRANT, "ip1", 0.25)
    with pytest.raises(DemoLimit, match="today"):
        limits.admit("run", GRANT, "ip2", 0.25)  # 0.05 + 0.25 + 0.25 > 0.30
    limits.settle(ticket, 0.01)
    limits.settle(first, 0.20)
    clock.now += timedelta(days=1)
    limits.admit("run", GRANT, "ip1", 0.25)  # month: 0.21 + 0.25 = 0.46
    with pytest.raises(DemoLimit, match="month"):
        limits.admit("plan", GRANT, "ip1", 0.05)
    clock.now += timedelta(days=31)  # a new month
    Limits(config, clock).admit("plan", GRANT, "ip1", 0.05)


def test_per_ip_cap_and_counters_survive_a_restart(tmp_path):
    clock = Clock()
    config = public_settings(tmp_path, demo_ip_daily_requests=2)
    Limits(config, clock).admit("plan", GRANT, "ip1", 0.01)
    Limits(config, clock).admit("plan", GRANT, "ip1", 0.01)
    with pytest.raises(DemoLimit, match="network"):
        Limits(config, clock).admit("plan", GRANT, "ip1", 0.01)
    Limits(config, clock).admit("plan", GRANT, "ip2", 0.01)  # another network
    clock.now += timedelta(days=1)
    Limits(config, clock).admit("plan", GRANT, "ip1", 0.01)


def test_total_runs_per_code_are_capped_across_days(tmp_path):
    clock = Clock()
    config = public_settings(tmp_path)
    grant = Grant(
        id="g2", label="G", expires=GRANT.expires, runs_per_day=5, max_runs=2, plans_per_day=5
    )
    limits = Limits(config, clock)
    limits.admit("run", grant, "ip", 0.01)
    clock.now += timedelta(days=1)
    limits.admit("run", grant, "ip", 0.01)
    clock.now += timedelta(days=1)
    with pytest.raises(DemoLimit, match="all 2"):
        limits.admit("run", grant, "ip", 0.01)


# ---------------------------------------------------------------- local mode unchanged


def test_local_mode_has_no_access_flow(tmp_path):
    with TestClient(create_app(settings(tmp_path)), base_url="http://127.0.0.1:8000") as http:
        assert http.get("/access", follow_redirects=False).headers["location"] == "/"
        assert http.post("/v1/access", json={"code": "acme-demo-1234"}).status_code == 404
        assert http.get("/v1/me").json() == {"public": False}
        assert http.get("/healthz").json()["public"] is False
        assert http.get("/docs").status_code == 200


def test_code_usage_endpoint_and_tracking(tmp_path):
    clock = Clock()
    limits = Limits(public_settings(tmp_path), clock)
    limits.seen("g1")
    limits.admit("plan", GRANT, "ip1", 0.01)
    limits.admit("run", GRANT, "ip1", 0.05)
    summary = limits.all_usage()
    assert summary["g1"]["opens"] == 1
    assert summary["g1"]["plans"] == 1
    assert summary["g1"]["runs"] == 1
    assert summary["g1"]["last_at"]

    # 404 when usage_read_token is unset
    no_tok_app = create_app(
        public_settings(tmp_path / "none"),
        llm_factory=lambda s, http: ScriptedLLM(route=router()),
        sources_factory=lambda s, http: {"worldbank": FakeSource(data=DATA)},
        captcha=captcha,
    )
    with TestClient(no_tok_app, base_url=f"https://{HOST}", headers=PROXIED) as http:
        assert http.get("/v1/code-usage").status_code == 404

    # 403 on bad token, 200 + CORS on valid token + tracks enter/plan/run + neutral app.js text
    token = "read-token-1234567890"
    cfg = public_settings(tmp_path / "live", usage_read_token=token)
    app = create_app(
        cfg,
        llm_factory=lambda s, http: ScriptedLLM(route=router()),
        sources_factory=lambda s, http: {"worldbank": FakeSource(data=DATA)},
        captcha=captcha,
    )
    with TestClient(
        app, base_url=f"https://{HOST}", headers={**PROXIED, "Origin": f"https://{HOST}"}
    ) as http:
        pre = http.options("/v1/code-usage")
        assert pre.status_code == 204
        assert pre.headers["access-control-allow-origin"] == "*"
        bad = http.get("/v1/code-usage", headers={"Authorization": "Bearer wrong"})
        assert bad.status_code == 403
        assert bad.headers["access-control-allow-origin"] == "*"

        assert login(http, code="acme-demo-1234").status_code == 200
        started = run_once(http)
        assert started.status_code == 202
        wait(http, started.json()["id"])

        ok = http.get("/v1/code-usage", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200
        assert ok.headers["access-control-allow-origin"] == "*"
        gid = code_id("acme-demo-1234")
        entry = ok.json()["usage"][gid]
        assert entry["opens"] == 1
        assert entry["plans"] == 1
        assert entry["runs"] == 1

        js = http.get("/ui/app.js").text
        assert "demo run" in js and "remaining" in js
        assert "Demo access for" not in js
