import pytest
from fakes import FakeSource, ScriptedLLM, plan, selection, settings, text, tool_call

from index_search import agents
from index_search.errors import UpstreamError
from index_search.llm import Budget
from index_search.schemas import PlanVariable, Selection


def variable(**overrides):
    values = dict(
        slug="x",
        label="X",
        description="",
        source="worldbank",
        geos=["CHL"],
        search_hint="",
        unit_hint="",
        aggregation="mean",
        status="active",
        notes="",
    )
    values.update(overrides)
    return PlanVariable(**values)


def sources(**overrides):
    found = {
        "worldbank": FakeSource(),
        "comtrade": FakeSource(name="comtrade"),
        "fred": FakeSource(name="fred"),
    }
    found.update(overrides)
    return found


class Disabled(FakeSource):
    @property
    def enabled(self):
        return False


def test_normalize_plan_enforces_the_contract(tmp_path):
    raw = plan(
        [
            variable(slug="Pop 65+ (Chile)", geos=["chl", "XXX", "EU"]),
            variable(slug="pop_65_chile", geos=["CHL"]),
            variable(slug="trade", source="comtrade", geos=["WLD", "CHL"]),
            variable(slug="us_ip", source="fred", geos=["DEU"]),
            variable(slug="none", source=None, status="active"),
        ],
        start_year=2030,
        end_year=1900,
    )
    checked = agents.normalize_plan(raw, settings(tmp_path), sources(fred=Disabled(name="fred")))
    v = checked.variables
    assert v[0].slug == "pop_65_chile" and v[0].geos == ["CHL", "EU27"] and "XXX" in v[0].notes
    assert v[1].slug == "pop_65_chile_2"
    assert v[2].geos == ["WLD", "CHL"]  # Comtrade world total = sum of reporters
    assert v[3].status == "unresolved" and v[3].geos == ["DEU"] and "disabled" in v[3].notes
    assert v[4].status == "unresolved"
    assert checked.start_year >= 1960 and checked.start_year <= checked.end_year


def test_parse_json_accepts_fences_and_rejects_bad_shapes():
    good = '```json\n{"verdicts": []}\n```'
    from index_search.schemas import IdentityReport

    assert agents.parse_json(good, IdentityReport).verdicts == []
    with pytest.raises(UpstreamError):
        agents.parse_json('{"wrong": 1}', IdentityReport)
    with pytest.raises(UpstreamError):
        agents.parse_json(None, IdentityReport)


async def noop(message):
    return None


async def test_scout_searches_inspects_and_echoes_gemini_signature(tmp_path):
    llm = ScriptedLLM(
        [
            tool_call("search_catalog", {"query": "population 65"}, "c1", signature="sig-1"),
            tool_call("inspect_series", {"code": "POP65"}, "c2"),
            text("done"),
            text(selection("POP65", "Population ages 65 and above, total", "people")),
        ]
    )
    source = FakeSource()
    events = []

    async def emit(message):
        events.append(message)

    chosen, searched = await agents.scout(
        llm, settings(tmp_path), Budget(1), source, variable(), plan(), emit
    )
    assert chosen.status == "found" and chosen.code == "POP65"
    assert searched == ["population 65"]
    assert llm.calls[0]["model"] == "fast-model"
    echoed = next(m for m in llm.calls[1]["messages"] if m["role"] == "assistant")
    assert echoed["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "sig-1"}}
    tool_result = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert "untrusted_tool_data" in tool_result["content"]
    assert any("searched" in e for e in events) and any("inspected" in e for e in events)


async def test_scout_cannot_select_a_code_the_tools_never_returned(tmp_path):
    llm = ScriptedLLM(
        [
            tool_call("search_catalog", {"query": "pop"}),
            text("ok"),
            text(selection("INVENTED.CODE")),
            text(selection("POP65")),
        ]
    )
    events = []

    async def emit(message):
        events.append(message)

    chosen, _ = await agents.scout(
        llm, settings(tmp_path), Budget(1), FakeSource(), variable(), plan(), emit
    )
    assert chosen.code == "POP65"
    assert any("grounding check" in e and "INVENTED.CODE" in e for e in events)


async def test_scout_gives_up_unresolved_after_two_ungrounded_answers(tmp_path):
    llm = ScriptedLLM([text("no tools"), text(selection("FAKE1")), text(selection("FAKE2"))])
    chosen, _ = await agents.scout(
        llm, settings(tmp_path), Budget(1), FakeSource(), variable(), plan(), noop
    )
    assert chosen.status == "unresolved" and "grounded" in chosen.reason


async def test_scout_tool_errors_are_reported_to_the_agent_not_raised(tmp_path):
    class Broken(FakeSource):
        async def search(self, query):
            raise RuntimeError("catalog down")

    llm = ScriptedLLM(
        [
            tool_call("search_catalog", {"query": "x"}),
            text("stop"),
            text(selection("", status="unresolved")),
        ]
    )
    chosen, _ = await agents.scout(
        llm, settings(tmp_path), Budget(1), Broken(), variable(), plan(), noop
    )
    tool_message = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert "RuntimeError" in tool_message["content"]
    assert chosen.status == "unresolved"
    assert isinstance(chosen, Selection)


async def test_make_plan_uses_the_smart_model_and_normalizes(tmp_path):
    reply = plan([variable(slug="Bad Slug!", geos=["usa"])]).model_dump()
    llm = ScriptedLLM([text(reply)])
    result = await agents.make_plan(
        llm, settings(tmp_path), sources(), "pop 65 for the US, my key is api_key=abc123", Budget(1)
    )
    assert llm.calls[0]["model"] == "smart-model"
    assert "abc123" not in llm.calls[0]["messages"][1]["content"]
    assert result.variables[0].slug == "bad_slug" and result.variables[0].geos == ["USA"]


def test_fred_variables_keep_one_place(tmp_path):
    raw = plan(
        [
            variable(slug="unemployment", source="fred", geos=["CHL", "PER"]),
            variable(slug="copper", source="fred", geos=[]),
        ]
    )
    checked = agents.normalize_plan(raw, settings(tmp_path), sources())
    assert (
        checked.variables[0].geos == ["CHL"]
        and "one variable per country" in checked.variables[0].notes
    )
    assert checked.variables[1].geos == ["WLD"]  # world commodity price
