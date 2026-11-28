import asyncio
import json

import pytest
from fakes import FakeSource, ScriptedLLM, plan, selection, settings, text, tool_call
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from index_search.api import create_app
from index_search.pipeline import Pipeline, RunStore
from index_search.schemas import PlanVariable

DATA = {
    "POP65": {
        "CHL": {y: 1000.0 + y for y in range(2015, 2021)},
        "JPN": {y: 5000.0 + y for y in range(2015, 2021)},
    }
}


def router(identity="match", report=True):
    """Answer each agent by what it is asking for."""

    def route(schema_name, tools, messages):
        if tools:  # scout tool phase: search once, then stop
            if not any(m["role"] == "tool" for m in messages):
                return tool_call("search_catalog", {"query": "population 65"})
            return text("enough")
        if schema_name == "selection":
            return text(selection("POP65", "Population ages 65 and above, total", "people"))
        if schema_name == "identity_report":
            slugs = [v["slug"] for v in json.loads(messages[-1]["content"])["variables"]]
            return text(
                {"verdicts": [{"slug": s, "verdict": identity, "reason": "checked"} for s in slugs]}
            )
        if schema_name == "report":
            if not report:
                return text("not json")
            return text(
                {
                    "headline": "All good",
                    "summary": "Collected.",
                    "findings": ["f"],
                    "caveats": [],
                    "next_steps": [],
                }
            )
        if schema_name == "plan":
            return text(plan().model_dump())
        raise AssertionError(schema_name)

    return route


def pipeline(tmp_path, llm, source=None, **overrides):
    config = settings(tmp_path, **overrides)
    store = RunStore(config)
    fake = source or FakeSource(data=DATA)
    return Pipeline(config, store, llm, lambda: {"worldbank": fake}), store, fake


async def test_full_run_produces_validated_panel_and_files(tmp_path):
    runner, store, _ = pipeline(tmp_path, ScriptedLLM(route=router()))
    state = await runner.run(store.create(plan(), "population request"))
    assert state.status == "completed", state.error
    assert [s.status for s in state.stages] == ["done"] * 7
    record = state.variables[0]
    assert record.status == "accepted"
    assert record.qa.identity == "match" and record.qa.refetch == "pass"
    assert record.geos_found == ["CHL", "JPN"] and record.rows == 12
    run_dir = store.directory(state.id)
    for name in (
        "panel.xlsx",
        "panel.csv",
        "dictionary.csv",
        "raw_long.csv",
        "plan.json",
        "qa_report.json",
        "report.md",
    ):
        assert (run_dir / name).is_file(), name
    assert (run_dir / "raw" / "wb_pop65.csv").is_file()
    header = (run_dir / "panel.csv").read_text().splitlines()[0]
    assert header == "period,wb_pop65__chl,wb_pop65__jpn"
    book = load_workbook(run_dir / "panel.xlsx")
    assert book.sheetnames == ["panel", "dictionary", "qa", "raw_long", "plan"]
    report = (run_dir / "report.md").read_text()
    assert "All good" in report and "| Population 65+ |" in report
    assert state.budget["calls"] >= 4


async def test_identity_mismatch_excludes_the_series(tmp_path):
    runner, store, _ = pipeline(tmp_path, ScriptedLLM(route=router(identity="mismatch")))
    state = await runner.run(store.create(plan(), ""))
    assert state.variables[0].status == "rejected"
    assert "mismatch" in state.variables[0].message.lower()
    assert (store.directory(state.id) / "panel.csv").read_text().splitlines()[0] == "period"


async def test_values_that_change_on_redownload_fail_qa(tmp_path):
    runner, store, _ = pipeline(
        tmp_path, ScriptedLLM(route=router()), source=FakeSource(data=DATA, drift=0.5)
    )
    state = await runner.run(store.create(plan(), ""))
    assert state.variables[0].qa.refetch == "fail"
    assert state.variables[0].status == "rejected"


async def test_report_agent_failure_still_writes_a_factual_report(tmp_path):
    runner, store, _ = pipeline(tmp_path, ScriptedLLM(route=router(report=False)))
    state = await runner.run(store.create(plan(), ""))
    assert state.status == "completed"
    assert next(s for s in state.stages if s.name == "report").status == "failed"
    assert "## Method" in (store.directory(state.id) / "report.md").read_text()


async def test_budget_exhaustion_leaves_variables_unresolved_not_crashed(tmp_path):
    runner, store, fake = pipeline(
        tmp_path, ScriptedLLM(route=router(), cost=0.4), run_budget_usd=0.5
    )
    state = await runner.run(store.create(plan(), ""))
    assert state.status == "completed"
    assert state.variables[0].status == "unresolved"
    assert "budget" in state.variables[0].message.lower()
    assert fake.fetches == 0


async def test_unresolved_plan_variables_are_never_scouted(tmp_path):
    unresolved = PlanVariable(
        slug="us_ip",
        label="US IP",
        description="",
        source=None,
        geos=["USA"],
        search_hint="",
        unit_hint="",
        aggregation="mean",
        status="unresolved",
        notes="FRED disabled",
    )
    llm = ScriptedLLM(route=router())
    runner, store, _ = pipeline(tmp_path, llm)
    state = await runner.run(store.create(plan([*plan().variables, unresolved]), ""))
    assert next(v for v in state.variables if v.slug == "us_ip").status == "unresolved"
    assert state.variables[0].status == "accepted"


# ---------------------------------------------------------------- HTTP API


@pytest.fixture
def api(tmp_path):
    config = settings(tmp_path)
    fake = FakeSource(data=DATA)
    app = create_app(
        config,
        llm_factory=lambda s, http: ScriptedLLM(route=router()),
        sources_factory=lambda s, http: {"worldbank": fake},
    )
    with TestClient(app, base_url="http://127.0.0.1:8000") as http:
        yield http, config


def test_page_is_served_with_strict_csp(api):
    http, _ = api
    page = http.get("/")
    assert page.status_code == 200 and "/ui/app.js" in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    script = http.get("/ui/app.js")
    assert script.headers["x-content-type-options"] == "nosniff"
    assert "innerHTML" not in script.text


def test_health_reports_models_and_sources(api):
    http, _ = api
    health = http.get("/healthz").json()
    assert health["llm_configured"] is True
    assert health["smart_model"] == "smart-model" and health["fast_model"] == "fast-model"
    assert health["sources"][0]["name"] == "worldbank"


def test_plan_then_run_end_to_end_over_http(api):
    http, _ = api
    drafted = http.post(
        "/v1/plan", json={"request": "population aged 65+ for Chile and Japan"}
    ).json()
    assert drafted["plan"]["variables"][0]["slug"] == "wb_pop65"
    started = http.post("/v1/runs", json={"request": "population", "plan": drafted["plan"]})
    assert started.status_code == 202
    run_id = started.json()["id"]
    for _ in range(100):
        body = http.get(f"/v1/runs/{run_id}").json()
        if body["state"]["status"] in ("completed", "failed"):
            break
        asyncio.run(asyncio.sleep(0.05))
    assert body["state"]["status"] == "completed"
    assert body["preview"]["panel"]["header"] == ["period", "wb_pop65__chl", "wb_pop65__jpn"]
    assert body["preview"]["raw"]["wb_pop65"]["total"] == 12
    xlsx = http.get(f"/v1/runs/{run_id}/files/panel.xlsx")
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    assert any(r["id"] == run_id for r in http.get("/v1/runs").json())


def test_files_are_whitelisted_and_ids_validated(api):
    http, _ = api
    assert http.get("/v1/runs/..%2F..%2Fsecrets").status_code == 404
    assert http.get("/v1/runs/20260101-000000-x-abcd/files/run.json").status_code == 404
    assert http.get("/v1/runs/20260101-000000-x-abcd/files/..%2F.env").status_code == 404


def test_example_runs_are_listed_read_only(api, tmp_path):
    http, config = api
    example = config.examples_dir / "runs" / "20260101-000000-demo-abcd"
    example.mkdir(parents=True)
    state_json = (
        RunStore(config)
        .create(plan(), "demo")
        .model_copy(update={"id": "20260101-000000-demo-abcd"})
    )
    (example / "run.json").write_text(state_json.model_dump_json())
    listed = {r["id"]: r for r in http.get("/v1/runs").json()}
    assert listed["20260101-000000-demo-abcd"]["example"] is True


def test_cross_site_and_foreign_host_requests_are_refused(api):
    http, _ = api
    assert http.get("/v1/runs", headers={"Origin": "https://evil.example"}).status_code == 403
    assert http.get("/v1/runs", headers={"Host": "attacker.example:8000"}).status_code == 403
    assert http.get("/v1/runs", headers={"Origin": "http://127.0.0.1:8000"}).status_code == 200


def test_agents_need_a_key(tmp_path):
    config = settings(tmp_path, gemini_api_key="")
    with TestClient(create_app(config), base_url="http://127.0.0.1:8000") as http:
        refused = http.post("/v1/plan", json={"request": "population aged 65+ for Chile"})
        assert refused.status_code == 409
        assert "GEMINI_API_KEY" in refused.json()["error"]["message"]
        assert http.get("/healthz").json()["llm_configured"] is False
