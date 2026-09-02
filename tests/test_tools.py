from pathlib import Path

import httpx
import pytest

from evidence_first.schemas import Principal
from evidence_first.tools import IndicatorStore, ToolRegistry

SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "indicators.json"
GDP = "NY.GDP.MKTP.KD.ZG"


@pytest.fixture
def store():
    instance = IndicatorStore(SNAPSHOT)
    yield instance
    instance.close()


async def test_pinned_observation_has_exact_value_and_provenance(store):
    result = await store.get_indicator("CHL", GDP, 2023)
    assert result.error is None
    assert result.data["mode"] == "snapshot"
    item = result.evidence[0]
    assert item.value == 0.677024831595858
    assert item.published_at == "2026-07-13"
    assert item.retrieved_at == "2026-09-03"
    assert item.unit == "annual %"
    assert item.country == "CHL"
    assert item.year == 2023
    assert item.url.startswith("https://api.worldbank.org/v2/")


async def test_missing_is_not_zero(store):
    result = await store.get_indicator("CHL", GDP, 2024)
    assert result.error
    assert result.evidence == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"country": "CHL'; DROP TABLE observations;--", "indicator": GDP, "year": 2023},
        {"country": "CHL", "indicator": "https://example.com/", "year": 2023},
        {"country": "CHL", "indicator": GDP, "year": "2023"},
        {"country": "CHL", "indicator": GDP, "year": True},
        {"country": "CHL", "indicator": GDP, "year": 2023, "url": "http://localhost"},
        {"country": "CHL", "indicator": GDP, "year": 1999},
        {"country": "USA", "indicator": GDP, "year": 2023},
    ],
)
async def test_reject_untrusted_arguments(store, arguments):
    result = await ToolRegistry(store).call("get_indicator", arguments, Principal(user_id="test"))
    assert result.error
    assert result.evidence == []


async def test_history_computes_complete_mean_and_retains_inputs(store):
    result = await store.query_history("CHL", GDP, 2019, 2023)
    assert result.error is None
    assert result.data["count"] == 5
    assert len(result.evidence) == 6
    expected = sum(item.value for item in result.evidence[:-1]) / 5
    assert result.data["value"] == pytest.approx(expected)
    assert result.evidence[-1].unit == "annual % (mean 2019-2023)"
    assert result.data["input_evidence_ids"] == [item.id for item in result.evidence[:-1]]


@pytest.mark.parametrize("start,end", [(2018, 2023), (2023, 2019), (2000, 2020)])
async def test_history_withholds_incomplete_or_unbounded_means(store, start, end):
    result = await store.query_history("CHL", GDP, start, end)
    assert result.error
    assert not result.evidence


async def test_permission_checked_on_discovery_and_execution(store):
    registry = ToolRegistry(store)
    no_scope = Principal(user_id="visitor", scopes=frozenset())
    assert registry.definitions(no_scope) == []
    denied = await registry.call(
        "get_indicator", {"country": "CHL", "indicator": GDP, "year": 2023}, no_scope
    )
    assert "Permission denied" in denied.error
    allowed = Principal(user_id="reader")
    assert {item["function"]["name"] for item in registry.definitions(allowed)} == {
        "get_indicator",
        "query_history",
        "search_indicators",
    }
    assert (await registry.call("execute_sql", {"sql": "DELETE FROM observations"}, allowed)).error
    assert (await registry.call("write_file", {"path": "secrets"}, allowed)).error


async def test_indicator_catalog_search(store):
    result = await store.search_indicators("inflation")
    assert [item["code"] for item in result.data["indicators"]] == ["FP.CPI.TOTL.ZG"]
    assert (await store.search_indicators("unknown")).data["indicators"] == []


async def test_document_search_bounded(store):
    called = []
    registry = ToolRegistry(store, lambda query, k: called.append((query, k)) or [])
    principal = Principal(user_id="reader")
    assert not (
        await registry.call("search_documents", {"query": "growth", "k": 3}, principal)
    ).error
    assert called == [("growth", 3)]
    assert (
        await registry.call("search_documents", {"query": "growth", "k": 1000}, principal)
    ).error
    assert (
        await registry.call("search_documents", {"query": "growth", "limit": 3}, principal)
    ).error


async def test_document_search_invalid_filters_return_safe_tool_error(store):
    def invalid_query(query, k):
        raise ValueError("private internal details")

    registry = ToolRegistry(store, invalid_query)
    result = await registry.call(
        "search_documents", {"query": "growth year:now"}, Principal(user_id="reader")
    )
    assert result.error == "Invalid document search query or filters"
    assert result.evidence == []


async def test_unavailable_document_search_is_not_exposed_or_executable(store):
    registry = ToolRegistry(store)
    principal = Principal(user_id="reader")
    assert "search_documents" not in {
        item["function"]["name"] for item in registry.definitions(principal)
    }
    assert (await registry.call("search_documents", {"query": "growth"}, principal)).error


def live_payload(value=0.677024831595858, country="CHL"):
    return [
        {"lastupdated": "2026-07-13"},
        [{"countryiso3code": country, "indicator": {"id": GDP}, "date": "2023", "value": value}],
    ]


async def test_live_transport_is_fixed_host_and_explicit_timeout():
    requests = []

    def handle(request):
        requests.append(request)
        assert request.url.host == "api.worldbank.org"
        assert request.url.params["date"] == "2023"
        assert request.extensions["timeout"]["read"] == 10.0
        return httpx.Response(200, json=live_payload())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        instance = IndicatorStore(SNAPSHOT, mode="live", client=client)
        result = await instance.get_indicator("CHL", GDP, 2023)
        instance.close()
    assert not result.error
    assert result.data["mode"] == "live"
    assert result.evidence[0].value == 0.677024831595858
    assert len(requests) == 1


@pytest.mark.parametrize(
    "payload", [live_payload(None), live_payload(True), live_payload(country="PER"), {}, [{}, []]]
)
async def test_live_missing_or_malformed_response_never_becomes_fact(payload):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    ) as client:
        instance = IndicatorStore(SNAPSHOT, mode="live", client=client)
        result = await instance.get_indicator("CHL", GDP, 2023)
        instance.close()
    assert result.error
    assert not result.evidence


async def test_live_timeout_is_safe():
    def timeout(request):
        raise httpx.ReadTimeout("secret upstream detail", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
        instance = IndicatorStore(SNAPSHOT, mode="live", client=client)
        result = await instance.get_indicator("CHL", GDP, 2023)
        instance.close()
    assert "timed out" in result.error
    assert "secret" not in result.error


async def test_live_redirect_is_not_followed():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/private"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), follow_redirects=True
    ) as client:
        instance = IndicatorStore(SNAPSHOT, mode="live", client=client)
        result = await instance.get_indicator("CHL", GDP, 2023)
        instance.close()
    assert result.error
    assert len(requests) == 1
