from datetime import UTC, datetime
from typing import Any

from index_search.errors import SourceError
from index_search.schemas import Candidate, Observation, Selection
from index_search.sources.base import Source, get_json, rank

BASE = "https://www.imf.org/external/datamapper/api/v1"
AGGREGATE_CODES = {"WLD": "WEOWORLD", "EU27": "EU", "EA": "EURO"}


def imf_geo(code: str) -> str:
    return AGGREGATE_CODES.get(code, code)


class IMF(Source):
    name = "imf"
    label = "IMF DataMapper (WEO)"
    coverage = (
        "IMF DataMapper / World Economic Outlook: ~130 annual macro indicators for all countries "
        "and world/EU/euro-area aggregates, including IMF projections ~5 years ahead. Real GDP "
        "growth, GDP in USD, inflation, unemployment, current account, government debt. Annual; "
        "values after the current year are forecasts."
    )
    frequencies = ("annual",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._data: dict[str, dict[str, dict[str, float]]] = {}

    async def catalog(self) -> dict[str, dict[str, str]]:
        cached = self.cache.load("imf_indicators")
        if isinstance(cached, dict) and cached:
            return cached
        body = await get_json(self.http, f"{BASE}/indicators", source=self.label)
        indicators = body.get("indicators") if isinstance(body, dict) else None
        if not isinstance(indicators, dict):
            raise SourceError("IMF indicator list has an unexpected shape")
        catalog = {
            code: {
                "label": str(entry.get("label") or ""),
                "description": str(entry.get("description") or "")[:500],
                "unit": str(entry.get("unit") or ""),
                "source": str(entry.get("source") or ""),
            }
            for code, entry in indicators.items()
            if code and isinstance(entry, dict) and entry.get("label")
        }
        self.cache.save("imf_indicators", catalog)
        return catalog

    async def search(self, query: str) -> list[Candidate]:
        catalog = await self.catalog()
        found = rank(query, [(e["label"], e["description"], code) for code, e in catalog.items()])
        candidates = [
            Candidate(
                code=code,
                title=catalog[code]["label"],
                unit=catalog[code]["unit"],
                frequency="annual",
                detail=catalog[code]["source"],
            )
            for code in found
        ]
        self.seen_codes.update(c.code for c in candidates)
        return candidates

    async def inspect(self, code: str) -> dict[str, Any]:
        catalog = await self.catalog()
        if code not in catalog:
            return {"error": f"Unknown IMF indicator {code}"}
        self.seen_codes.add(code)
        details = {"code": code, **catalog[code], "frequency": "annual (includes forecasts)"}
        self.inspected[code] = details
        return details

    async def _series(self, code: str) -> dict[str, dict[str, float]]:
        if code not in self._data:
            body = await get_json(self.http, f"{BASE}/{code}", source=self.label)
            values = (body.get("values") or {}).get(code) if isinstance(body, dict) else None
            if not isinstance(values, dict):
                raise SourceError(f"IMF returned no values for {code}")
            self._data[code] = values
        return self._data[code]

    async def fetch(
        self, selection: Selection, geos: list[str], start_year: int, end_year: int
    ) -> list[Observation]:
        series = await self._series(selection.code)
        this_year = datetime.now(UTC).year
        observations = []
        for geo in geos:
            for year, value in (series.get(imf_geo(geo)) or {}).items():
                if value is None or not year.isdigit() or not start_year <= int(year) <= end_year:
                    continue
                unit = selection.unit + (" (IMF forecast)" if int(year) > this_year else "")
                observations.append(
                    Observation(period=year, geo=geo, value=float(value), unit=unit)
                )
        return sorted(observations, key=lambda o: (o.geo, o.period))

    async def point(self, selection: Selection, geo: str, period: str) -> float | None:
        # Re-download the series (bypassing the in-memory copy) for an independent check.
        self._data.pop(selection.code, None)
        series = await self._series(selection.code)
        value = (series.get(imf_geo(geo)) or {}).get(period)
        return None if value is None else float(value)
