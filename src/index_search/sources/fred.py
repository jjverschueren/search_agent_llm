from collections import defaultdict
from typing import Any

from index_search.errors import SourceError
from index_search.schemas import Candidate, Observation, Selection
from index_search.sources.base import CatalogCache, Source, get_json

BASE = "https://api.stlouisfed.org/fred"


def period_for(date: str, frequency: str) -> str:
    year, month = date[:4], int(date[5:7])
    if frequency.startswith("A"):
        return year
    if frequency.startswith("Q"):
        return f"{year}-Q{(month - 1) // 3 + 1}"
    return f"{year}-{month:02d}"


class FRED(Source):
    name = "fred"
    label = "FRED (St. Louis Fed)"
    coverage = (
        "FRED: ~800,000 time series (monthly, quarterly, annual). United States in depth: "
        "industrial production by NAICS (e.g. IPG3254S pharmaceuticals), producer prices, CPI, "
        "interest rates, employment. International: OECD indicators for many countries "
        "(unemployment, CPI, production, interest rates), exchange rates, and IMF world commodity "
        "prices (copper, aluminium, nickel, oil, gas, wheat...; monthly, geo WLD). Broad benchmark "
        "commodities only (no niche product spot prices). Requires FRED_API_KEY."
    )
    frequencies = ("annual", "quarterly", "monthly")
    requires_key = True

    def __init__(self, http: Any, cache: CatalogCache, api_key: str) -> None:
        super().__init__(http, cache)
        self._key = api_key
        self._meta: dict[str, dict[str, Any]] = {}

    @property
    def enabled(self) -> bool:
        return bool(self._key)

    async def _get(self, path: str, params: dict[str, Any]) -> Any:
        if not self._key:
            raise SourceError("FRED is disabled: set FRED_API_KEY in .env")
        return await get_json(
            self.http,
            f"{BASE}/{path}",
            {**params, "api_key": self._key, "file_type": "json"},
            source=self.label,
        )

    async def search(self, query: str) -> list[Candidate]:
        body = await self._get(
            "series/search", {"search_text": query, "limit": 12, "order_by": "popularity"}
        )
        candidates = []
        for entry in body.get("seriess", []) if isinstance(body, dict) else []:
            code = str(entry.get("id", ""))
            self._meta[code] = entry
            candidates.append(
                Candidate(
                    code=code,
                    title=str(entry.get("title", "")),
                    unit=str(entry.get("units", "")),
                    frequency=str(entry.get("frequency", "")),
                    detail=f"{entry.get('seasonal_adjustment_short', '')}, "
                    f"{entry.get('observation_start', '')} to {entry.get('observation_end', '')}",
                )
            )
        self.seen_codes.update(c.code for c in candidates)
        return candidates

    async def inspect(self, code: str) -> dict[str, Any]:
        body = await self._get("series", {"series_id": code})
        series = (body.get("seriess") or [None])[0] if isinstance(body, dict) else None
        if not series:
            return {"error": f"Unknown FRED series {code}"}
        self._meta[code] = series
        self.seen_codes.add(code)
        details = {
            key: series.get(key)
            for key in (
                "id",
                "title",
                "units",
                "frequency",
                "seasonal_adjustment",
                "observation_start",
                "observation_end",
            )
        }
        details["notes"] = str(series.get("notes") or "")[:600]
        self.inspected[code] = details
        return details

    async def _observations(self, code: str, start: str, end: str) -> list[tuple[str, float]]:
        if code not in self._meta:
            await self.inspect(code)
        frequency = str(self._meta.get(code, {}).get("frequency_short", "M"))
        body = await self._get(
            "series/observations",
            {"series_id": code, "observation_start": start, "observation_end": end},
        )
        grouped: dict[str, list[float]] = defaultdict(list)
        for row in body.get("observations", []) if isinstance(body, dict) else []:
            if row.get("value") in (None, "."):
                continue
            # Weekly/daily series are averaged to months; the panel works in months at most.
            target = frequency if frequency[:1] in "AQM" else "M"
            grouped[period_for(str(row["date"]), target)].append(float(row["value"]))
        return [(period, sum(values) / len(values)) for period, values in sorted(grouped.items())]

    async def fetch(
        self, selection: Selection, geos: list[str], start_year: int, end_year: int
    ) -> list[Observation]:
        geo = geos[0] if geos else "USA"
        rows = await self._observations(selection.code, f"{start_year}-01-01", f"{end_year}-12-31")
        return [Observation(period=p, geo=geo, value=v, unit=selection.unit) for p, v in rows]

    async def point(self, selection: Selection, geo: str, period: str) -> float | None:
        year = period[:4]
        rows = await self._observations(selection.code, f"{year}-01-01", f"{year}-12-31")
        return next((value for p, value in rows if p == period), None)
