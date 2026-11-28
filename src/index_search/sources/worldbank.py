import re
from typing import Any

from index_search.errors import SourceError
from index_search.schemas import Candidate, Observation, Selection
from index_search.sources.base import Source, get_json, rank

BASE = "https://api.worldbank.org/v2"
AGGREGATE_CODES = {"WLD": "WLD", "EU27": "EUU", "EA": "EMU"}


def title_unit(title: str) -> str:
    """WDI rarely fills `unit`; the unit is usually the trailing parenthetical of the title."""
    match = re.search(r"\(([^()]*)\)\s*$", title)
    if match:
        return match[1]
    return "persons" if "population" in title.lower() and "total" in title.lower() else ""


def wb_geo(code: str) -> str:
    return AGGREGATE_CODES.get(code, code)


class WorldBank(Source):
    name = "worldbank"
    label = "World Bank (WDI)"
    coverage = (
        "World Bank World Development Indicators and other WB databases: ~29,000 annual "
        "indicators for every country and world/EU aggregates. Population and demographics, "
        "GDP and national accounts, health expenditure, trade shares, energy, mining rents, "
        "manufacturing value added. Annual only."
    )
    frequencies = ("annual",)

    async def catalog(self) -> list[dict[str, str]]:
        cached = self.cache.load("worldbank_indicators")
        if isinstance(cached, list) and cached:
            return cached
        items: list[dict[str, str]] = []
        page, pages = 1, 1
        while page <= pages:
            body = await get_json(
                self.http,
                f"{BASE}/indicator",
                {"format": "json", "per_page": 20000, "page": page},
                source=self.label,
            )
            if not isinstance(body, list) or len(body) < 2:
                raise SourceError("World Bank indicator catalog has an unexpected shape")
            pages = int(body[0].get("pages", 1))
            for entry in body[1] or []:
                items.append(
                    {
                        "id": str(entry.get("id", "")),
                        "name": str(entry.get("name", "")),
                        "unit": str(entry.get("unit") or ""),
                        "source": str((entry.get("source") or {}).get("value", "")),
                        "note": str(entry.get("sourceNote") or "")[:600],
                    }
                )
            page += 1
        self.cache.save("worldbank_indicators", items)
        return items

    async def search(self, query: str) -> list[Candidate]:
        items = await self.catalog()
        # WDI is the canonical database; let it win ties against regional copies.
        ordered = sorted(items, key=lambda e: e["source"] != "World Development Indicators")
        found = rank(query, [(e["name"], e["note"], e) for e in ordered])
        candidates = [
            Candidate(
                code=e["id"],
                title=e["name"],
                unit=e["unit"],
                frequency="annual",
                detail=f"{e['source']}. {e['note'][:160]}",
            )
            for e in found
        ]
        self.seen_codes.update(c.code for c in candidates)
        return candidates

    async def inspect(self, code: str) -> dict[str, Any]:
        items = await self.catalog()
        entry = next((e for e in items if e["id"] == code), None)
        if entry is None:
            return {"error": f"Unknown World Bank indicator {code}"}
        self.seen_codes.add(code)
        details = {
            "code": code,
            "title": entry["name"],
            "unit": entry["unit"] or title_unit(entry["name"]),
            "database": entry["source"],
            "definition": entry["note"],
            "frequency": "annual",
            "geography": "ISO3 countries plus WLD/EUU/EMU aggregates",
        }
        self.inspected[code] = details
        return details

    async def _rows(self, code: str, geos: list[str], date: str) -> list[dict[str, Any]]:
        countries = ";".join(sorted({wb_geo(g) for g in geos}))
        body = await get_json(
            self.http,
            f"{BASE}/country/{countries}/indicator/{code}",
            {"format": "json", "date": date, "per_page": 20000},
            source=self.label,
        )
        if not isinstance(body, list) or not body:
            raise SourceError("World Bank returned an unexpected response")
        if isinstance(body[0], dict) and "message" in body[0]:
            raise SourceError("World Bank rejected the indicator or country codes")
        return list(body[1] or []) if len(body) > 1 else []

    async def fetch(
        self, selection: Selection, geos: list[str], start_year: int, end_year: int
    ) -> list[Observation]:
        reverse = {wb_geo(g): g for g in geos}
        rows = await self._rows(selection.code, geos, f"{start_year}:{end_year}")
        observations = []
        for row in rows:
            value = row.get("value")
            geo = reverse.get(str(row.get("countryiso3code", "")))
            if value is None or geo is None:
                continue
            observations.append(
                Observation(
                    period=str(row["date"]),
                    geo=geo,
                    value=float(value),
                    unit=selection.unit,
                )
            )
        return sorted(observations, key=lambda o: (o.geo, o.period))

    async def point(self, selection: Selection, geo: str, period: str) -> float | None:
        rows = await self._rows(selection.code, [geo], period)
        for row in rows:
            if row.get("value") is not None and str(row.get("date")) == period:
                return float(row["value"])
        return None
