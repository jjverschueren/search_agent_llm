import asyncio
from typing import Any

from index_search.errors import SourceError
from index_search.schemas import Candidate, Observation, Selection
from index_search.sources.base import Source, get_json, option, rank

BASE = "https://comtradeapi.un.org"
FLOWS = {"X": "exports", "M": "imports"}
MEASURES = {"primaryValue": "USD", "netWgt": "kg"}
# The keyless preview endpoint allows one period per call and throttles bursts.
PACE_S = 1.1
DATA_CACHE_S = 24 * 3600


class Comtrade(Source):
    name = "comtrade"
    label = "UN Comtrade"
    coverage = (
        "UN Comtrade: international merchandise trade by HS commodity code for ~200 reporting "
        "countries, the EU, and WLD (world total = sum of all reporting countries). Annual "
        "exports/imports to the world, as trade value (USD) or net weight (kg). Use for physical "
        "goods: pharmaceuticals (HS 30, e.g. 3002 vaccines), electronics & machinery (HS 84-85), "
        "food. Annual only (monthly would exceed the free API quota)."
    )
    frequencies = ("annual",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._lock = asyncio.Lock()

    async def _reference(self, name: str) -> list[dict[str, Any]]:
        cached = self.cache.load(f"comtrade_{name}")
        if isinstance(cached, list) and cached:
            return cached
        body = await get_json(
            self.http, f"{BASE}/files/v1/app/reference/{name}.json", source=self.label
        )
        results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(results, list):
            raise SourceError(f"Comtrade {name} reference has an unexpected shape")
        self.cache.save(f"comtrade_{name}", results)
        return results

    async def reporter_codes(self, geos: list[str]) -> dict[str, int]:
        reporters = await self._reference("Reporters")
        mapping: dict[str, int] = {}
        for geo in geos:
            if geo == "EU27":
                mapping[geo] = 97
                continue
            for entry in reporters:
                if entry.get("reporterCodeIsoAlpha3") == geo and not entry.get("entryExpiredDate"):
                    mapping[geo] = int(entry["reporterCode"])
                    break
        return mapping

    async def search(self, query: str) -> list[Candidate]:
        codes = await self._reference("HS")
        items = [
            (str(e.get("text", "")), "", e)
            for e in codes
            if str(e.get("id", "")).isdigit() and len(str(e.get("id"))) in (2, 4, 6)
        ]
        found = rank(query, items)
        candidates = [
            Candidate(
                code=str(e["id"]),
                title=str(e["text"]),
                unit="USD or kg",
                frequency="annual",
                detail=f"HS {len(str(e['id']))}-digit level",
            )
            for e in found
        ]
        self.seen_codes.update(c.code for c in candidates)
        return candidates

    async def inspect(self, code: str) -> dict[str, Any]:
        codes = await self._reference("HS")
        entry = next((e for e in codes if str(e.get("id")) == code), None)
        if entry is None:
            return {"error": f"Unknown HS code {code}"}
        self.seen_codes.add(code)
        details = {
            "code": code,
            "title": entry.get("text"),
            "parent": entry.get("parent"),
            "options": {
                "flow": "X = exports, M = imports (partner: World)",
                "measure": "primaryValue = trade value in USD, netWgt = net weight in kg",
            },
            "geography": "reporting country (ISO3) or EU27",
        }
        self.inspected[code] = details
        return details

    def validate(self, selection: Selection) -> str | None:
        base = super().validate(selection)
        if base:
            return base
        if option(selection, "flow") not in FLOWS:
            return "option flow must be X (exports) or M (imports)"
        if option(selection, "measure") not in MEASURES:
            return "option measure must be primaryValue (USD) or netWgt (kg)"
        return None

    async def _rows(
        self, selection: Selection, reporters: list[int] | None, year: int, fresh: bool = False
    ) -> list[dict[str, Any]]:
        """One year of trade rows; reporters=None means every reporting country.

        The keyless API has a small call quota, so downloads are cached for a day.
        QA re-downloads pass fresh=True: an independent check must not read the cache.
        """
        flow = option(selection, "flow", "X")
        who = "all" if reporters is None else "-".join(map(str, reporters))
        key = f"comtrade_data_{selection.code}_{flow}_{who}_{year}"
        if not fresh:
            cached = self.cache.load(key, max_age_s=DATA_CACHE_S)
            if isinstance(cached, list):
                return cached
        params = {
            "period": str(year),
            "partnerCode": "0",
            "cmdCode": selection.code,
            "flowCode": flow,
        }
        if reporters is not None:
            params["reporterCode"] = ",".join(str(r) for r in reporters)
        async with self._lock:  # serialize preview calls across scouts
            body = await get_json(
                self.http,
                f"{BASE}/public/v1/preview/C/A/HS",
                params,
                source=self.label,
                retries=3,
                backoff_s=3,
            )
            await asyncio.sleep(PACE_S)
        if isinstance(body, dict) and body.get("error"):
            raise SourceError("Comtrade rejected the query")
        rows = body.get("data") if isinstance(body, dict) else None
        result = [row for row in rows or [] if is_total(row)]
        self.cache.save(key, result)
        return result

    async def _group_reporters(self) -> set[int]:
        reporters = await self._reference("Reporters")
        return {int(e["reporterCode"]) for e in reporters if e.get("isGroup")}

    async def _world(
        self, selection: Selection, year: int, fresh: bool = False
    ) -> tuple[float, int] | None:
        """World total = sum over individual reporting countries (groups like the EU excluded)."""
        measure = option(selection, "measure", "primaryValue")
        groups = await self._group_reporters()
        values = [
            float(row[measure])
            for row in await self._rows(selection, None, year, fresh)
            if row.get(measure) is not None and int(row.get("reporterCode", -1)) not in groups
        ]
        return (sum(values), len(values)) if values else None

    async def fetch(
        self, selection: Selection, geos: list[str], start_year: int, end_year: int
    ) -> list[Observation]:
        countries = [g for g in geos if g != "WLD"]
        mapping = await self.reporter_codes(countries)
        reverse = {code: geo for geo, code in mapping.items()}
        measure = option(selection, "measure", "primaryValue")
        unit = MEASURES.get(measure, selection.unit)
        observations = []
        for year in range(start_year, end_year + 1):
            if reverse:
                for row in await self._rows(selection, sorted(reverse), year):
                    value = row.get(measure)
                    geo = reverse.get(int(row.get("reporterCode", -1)))
                    if value is not None and geo is not None:
                        observations.append(
                            Observation(period=str(year), geo=geo, value=float(value), unit=unit)
                        )
            if "WLD" in geos:
                world = await self._world(selection, year)
                if world is not None:
                    total, reporters = world
                    observations.append(
                        Observation(
                            period=str(year),
                            geo="WLD",
                            value=total,
                            unit=f"{unit} (sum of {reporters} reporters)",
                        )
                    )
        return sorted(observations, key=lambda o: (o.geo, o.period))

    async def point(self, selection: Selection, geo: str, period: str) -> float | None:
        if geo == "WLD":
            world = await self._world(selection, int(period[:4]), fresh=True)
            return None if world is None else world[0]
        mapping = await self.reporter_codes([geo])
        if geo not in mapping:
            return None
        measure = option(selection, "measure", "primaryValue")
        for row in await self._rows(selection, [mapping[geo]], int(period[:4]), fresh=True):
            if row.get(measure) is not None:
                return float(row[measure])
        return None


def is_total(row: dict[str, Any]) -> bool:
    """Keep only the all-partners, all-modes, all-procedures row (no double counting)."""
    return (
        int(row.get("partnerCode") or 0) == 0
        and int(row.get("partner2Code") or 0) == 0
        and int(row.get("motCode") or 0) == 0
        and str(row.get("customsCode") or "C00") == "C00"
    )
