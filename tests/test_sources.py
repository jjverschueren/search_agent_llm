"""Source parsers against recorded response shapes (no network)."""

import json

import httpx
import pytest

from index_search.schemas import Option, Selection
from index_search.sources.base import CatalogCache, rank
from index_search.sources.comtrade import Comtrade
from index_search.sources.eurostat import Eurostat, decode_jsonstat, normalize_period
from index_search.sources.fred import period_for
from index_search.sources.imf import IMF
from index_search.sources.worldbank import WorldBank


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def pick(code, series_unit="", **options):
    return Selection(
        status="found",
        code=code,
        title="",
        unit=series_unit,
        options=[Option(name=k, value=v) for k, v in options.items()],
        reason="",
    )


def test_rank_prefers_full_title_matches():
    items = [
        ("GDP per capita growth", "", "a"),
        ("Population ages 65 and above, total", "", "b"),
        ("Population, total", "ages 65 mentioned", "c"),
    ]
    assert rank("population ages 65", items)[0] == "b"
    assert rank("of the", items) == []


async def test_worldbank_maps_aggregates_and_skips_nulls(tmp_path):
    def handler(request):
        assert "CHL;EUU" in request.url.path
        rows = [
            {"countryiso3code": "CHL", "date": "2020", "value": 1.5},
            {"countryiso3code": "EUU", "date": "2020", "value": 2.5},
            {"countryiso3code": "CHL", "date": "2019", "value": None},
        ]
        return httpx.Response(200, json=[{"page": 1}, rows])

    async with client(handler) as http:
        wb = WorldBank(http, CatalogCache(tmp_path))
        rows = await wb.fetch(pick("X", "people"), ["CHL", "EU27"], 2019, 2020)
    assert [(o.geo, o.period, o.value) for o in rows] == [
        ("CHL", "2020", 1.5),
        ("EU27", "2020", 2.5),
    ]


def test_eurostat_periods_and_jsonstat():
    assert normalize_period("2023") == "2023"
    assert normalize_period("2023Q2") == "2023-Q2"
    assert normalize_period("2023M07") == "2023-07"
    assert normalize_period("2023-13") is None
    assert normalize_period("2023-07") == "2023-07"
    body = {
        "id": ["unit", "geo", "time"],
        "size": [1, 2, 2],
        "dimension": {
            "unit": {"category": {"index": {"I21": 0}}},
            "geo": {"category": {"index": {"DE": 0, "FR": 1}}},
            "time": {"category": {"index": {"2023-01": 0, "2023-02": 1}}},
        },
        "value": {"0": 10.0, "1": 11.0, "3": 21.0},
    }
    decoded = decode_jsonstat(body)
    assert ({"unit": "I21", "geo": "DE", "time": "2023-02"}, 11.0) in decoded
    assert ({"unit": "I21", "geo": "FR", "time": "2023-02"}, 21.0) in decoded
    assert len(decoded) == 3


def test_eurostat_rejects_unseen_or_invalid_filters(tmp_path):
    es = Eurostat(None, CatalogCache(tmp_path))  # type: ignore[arg-type]
    es.seen_codes.add("sts_inpr_m")
    es.inspected["sts_inpr_m"] = {"allowed": {"unit": ["I21", "I15"], "freq": ["M"]}}
    assert "never appeared" in es.validate(pick("made_up"))
    assert "no value" in es.validate(pick("sts_inpr_m"))
    assert "not a valid category" in es.validate(pick("sts_inpr_m", unit="I99"))
    assert es.validate(pick("sts_inpr_m", unit="I21")) is None  # single-valued freq auto-filled


async def test_comtrade_keeps_world_partner_rows_only(tmp_path, monkeypatch):
    reporters = {"results": [{"reporterCode": 152, "reporterCodeIsoAlpha3": "CHL"}]}

    def handler(request):
        if request.url.path.endswith("Reporters.json"):
            return httpx.Response(200, json=reporters)
        assert request.url.params["period"] in {"2021", "2022"}
        return httpx.Response(
            200,
            json={
                "data": [
                    {"reporterCode": 152, "partnerCode": 0, "netWgt": 100.0, "primaryValue": 5.0},
                    {"reporterCode": 152, "partnerCode": 392, "netWgt": 40.0, "primaryValue": 2.0},
                ]
            },
        )

    monkeypatch.setattr("index_search.sources.comtrade.PACE_S", 0)
    async with client(handler) as http:
        ct = Comtrade(http, CatalogCache(tmp_path))
        rows = await ct.fetch(pick("280120", flow="X", measure="netWgt"), ["CHL"], 2021, 2022)
    assert [(o.period, o.value, o.unit) for o in rows] == [
        ("2021", 100.0, "kg"),
        ("2022", 100.0, "kg"),
    ]


def test_comtrade_options_are_validated(tmp_path):
    ct = Comtrade(None, CatalogCache(tmp_path))  # type: ignore[arg-type]
    ct.seen_codes.add("280120")
    assert "flow" in ct.validate(pick("280120", flow="Z", measure="netWgt"))
    assert "measure" in ct.validate(pick("280120", flow="X", measure="weight"))
    assert ct.validate(pick("280120", flow="M", measure="primaryValue")) is None


async def test_imf_filters_geos_years_and_labels_forecasts(tmp_path):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "values": {
                    "NGDP_RPCH": {"CHL": {"2020": -6.1, "2099": 2.0}, "PER": {"2020": -11.0}}
                }
            },
        )

    async with client(handler) as http:
        imf = IMF(http, CatalogCache(tmp_path))
        rows = await imf.fetch(pick("NGDP_RPCH", "%"), ["CHL"], 2020, 2100)
    assert [(o.period, o.value) for o in rows] == [("2020", -6.1), ("2099", 2.0)]
    assert rows[1].unit.endswith("(IMF forecast)")


def test_fred_period_mapping():
    assert period_for("2023-08-01", "Q") == "2023-Q3"
    assert period_for("2023-08-15", "W") == "2023-08"
    assert period_for("2023-01-01", "A") == "2023"


async def test_source_errors_never_echo_urls_or_keys(tmp_path):
    def handler(request):
        return httpx.Response(403, json={"error": "bad key secret123"})

    from index_search.errors import SourceError
    from index_search.sources.fred import FRED

    async with client(handler) as http:
        fred = FRED(http, CatalogCache(tmp_path), "secret123")
        with pytest.raises(SourceError) as caught:
            await fred.search("pharma")
    assert "secret123" not in caught.value.message
    assert json.dumps(caught.value.message)


def test_worldbank_unit_comes_from_the_title_when_missing():
    from index_search.sources.worldbank import title_unit

    assert title_unit("Current health expenditure (% of GDP)") == "% of GDP"
    assert title_unit("Population ages 65 and above, total") == "persons"
    assert title_unit("Something else") == ""


async def test_comtrade_caches_downloads_but_qa_redownload_is_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr("index_search.sources.comtrade.PACE_S", 0)
    calls = []

    def handler(request):
        if request.url.path.endswith("Reporters.json"):
            return httpx.Response(
                200, json={"results": [{"reporterCode": 152, "reporterCodeIsoAlpha3": "CHL"}]}
            )
        calls.append(request.url.params["period"])
        return httpx.Response(
            200, json={"data": [{"reporterCode": 152, "partnerCode": 0, "netWgt": 7.0}]}
        )

    choice = pick("280120", flow="X", measure="netWgt")
    async with client(handler) as http:
        first = Comtrade(http, CatalogCache(tmp_path))
        await first.fetch(choice, ["CHL"], 2020, 2021)
        second = Comtrade(http, CatalogCache(tmp_path))
        rows = await second.fetch(choice, ["CHL"], 2020, 2021)
        assert len(rows) == 2 and calls == ["2020", "2021"]  # second run used the cache
        assert await second.point(choice, "CHL", "2020") == 7.0
    assert calls == ["2020", "2021", "2020"]  # QA re-download went to the source


async def test_quota_errors_say_when_to_retry(tmp_path):
    from index_search.errors import SourceError

    def handler(request):
        if request.url.path.endswith("Reporters.json"):
            return httpx.Response(
                200, json={"results": [{"reporterCode": 152, "reporterCodeIsoAlpha3": "CHL"}]}
            )
        return httpx.Response(
            403,
            json={
                "statusCode": 403,
                "message": "Out of call volume quota. Quota will be replenished in 00:04:28.",
            },
        )

    async with client(handler) as http:
        with pytest.raises(SourceError) as caught:
            await Comtrade(http, CatalogCache(tmp_path)).fetch(
                pick("280120", flow="X", measure="netWgt"), ["CHL"], 2020, 2020
            )
    assert "quota" in caught.value.message and "00:04:28" in caught.value.message


async def test_comtrade_world_total_sums_countries_and_skips_groups(tmp_path, monkeypatch):
    monkeypatch.setattr("index_search.sources.comtrade.PACE_S", 0)
    reporters = {
        "results": [
            {"reporterCode": 152, "reporterCodeIsoAlpha3": "CHL", "isGroup": False},
            {"reporterCode": 392, "reporterCodeIsoAlpha3": "JPN", "isGroup": False},
            {"reporterCode": 97, "reporterCodeIsoAlpha3": "EUR", "isGroup": True},
        ]
    }

    def handler(request):
        if request.url.path.endswith("Reporters.json"):
            return httpx.Response(200, json=reporters)
        assert "reporterCode" not in request.url.params  # all reporters in one call
        return httpx.Response(
            200,
            json={
                "data": [
                    {"reporterCode": 152, "partnerCode": 0, "netWgt": 20.0},
                    {"reporterCode": 392, "partnerCode": 0, "netWgt": 5.0},
                    {"reporterCode": 97, "partnerCode": 0, "netWgt": 99.0},
                    {"reporterCode": 152, "partnerCode": 0, "motCode": 2100, "netWgt": 7.0},
                ]
            },
        )

    choice = pick("280120", flow="X", measure="netWgt")
    async with client(handler) as http:
        ct = Comtrade(http, CatalogCache(tmp_path))
        rows = await ct.fetch(choice, ["WLD"], 2023, 2023)
        assert [(o.geo, o.value) for o in rows] == [("WLD", 25.0)]
        assert "sum of 2 reporters" in rows[0].unit
        assert await ct.point(choice, "WLD", "2023") == 25.0


async def test_eurostat_half_years_become_complete_annual_means(tmp_path):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "id": ["geo", "time"],
                "size": [1, 3],
                "dimension": {
                    "geo": {"category": {"index": {"DE": 0}}},
                    "time": {"category": {"index": {"2022-S1": 0, "2022-S2": 1, "2023-S1": 2}}},
                },
                "value": {"0": 0.20, "1": 0.30, "2": 0.25},
            },
        )

    async with client(handler) as http:
        es = Eurostat(http, CatalogCache(tmp_path))
        rows = await es.fetch(pick("nrg_pc_205", "EUR/kWh"), ["DEU"], 2022, 2023)
    assert [(o.period, round(o.value, 3)) for o in rows] == [
        ("2022", 0.25)
    ]  # 2023 has one half only
