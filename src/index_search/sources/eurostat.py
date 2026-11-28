import csv
import io
import re
from typing import Any

from index_search import geo as geodata
from index_search.errors import SourceError
from index_search.schemas import Candidate, Observation, Selection
from index_search.sources.base import Source, get_json, rank

BASE = "https://ec.europa.eu/eurostat/api/dissemination"
SPECIAL = {"GRC": "EL", "GBR": "UK", "EU27": "EU27_2020", "EA": "EA20"}
FIXED_DIMS = {"geo", "time"}
MAX_CATEGORIES = 40


def es_geo(code: str) -> str | None:
    if code in SPECIAL:
        return SPECIAL[code]
    return geodata.iso2(code)


def normalize_period(raw: str) -> str | None:
    """Eurostat time codes ('2023', '2023-Q1', '2023Q1', '2023-01', '2023M01') to plan periods."""
    text = raw.strip()
    if re.fullmatch(r"\d{4}", text):
        return text
    match = re.fullmatch(r"(\d{4})-?Q([1-4])", text)
    if match:
        return f"{match[1]}-Q{match[2]}"
    match = re.fullmatch(r"(\d{4})-?M?(\d{2})", text)
    if match and 1 <= int(match[2]) <= 12:
        return f"{match[1]}-{match[2]}"
    return None


def frequency_of(start: str) -> str:
    if "Q" in start:
        return "quarterly"
    if "M" in start or re.search(r"\d{4}-\d{2}", start):
        return "monthly"
    return "annual"


def decode_jsonstat(body: dict[str, Any]) -> list[tuple[dict[str, str], float]]:
    """Flatten a JSON-stat 2.0 dataset into (coordinates, value) pairs."""
    ids: list[str] = body["id"]
    sizes: list[int] = body["size"]
    reverse: list[dict[int, str]] = []
    for dim in ids:
        index = body["dimension"][dim]["category"]["index"]
        if isinstance(index, list):
            reverse.append(dict(enumerate(index)))
        else:
            reverse.append({int(position): code for code, position in index.items()})
    strides = []
    for i in range(len(sizes)):
        stride = 1
        for size in sizes[i + 1 :]:
            stride *= size
        strides.append(stride)
    raw_values = body.get("value") or {}
    items = (
        enumerate(raw_values)
        if isinstance(raw_values, list)
        else ((int(k), v) for k, v in raw_values.items())
    )
    decoded = []
    for flat, value in items:
        if value is None:
            continue
        coordinates = {
            dim: reverse[i][(flat // strides[i]) % sizes[i]] for i, dim in enumerate(ids)
        }
        decoded.append((coordinates, float(value)))
    return decoded


class Eurostat(Source):
    name = "eurostat"
    label = "Eurostat"
    coverage = (
        "Eurostat: ~7,000 EU datasets with monthly, quarterly and annual data for EU members, "
        "EU27/euro-area aggregates and some neighbours. Industrial production by NACE sector "
        "(e.g. C21 pharmaceuticals), producer prices, HICP inflation, labour, energy, "
        "international trade by product, health. Each dataset has dimensions "
        "(unit, sector, seasonal adjustment...) that must each be fixed to one value."
    )
    frequencies = ("annual", "quarterly", "monthly")

    async def catalog(self) -> list[dict[str, str]]:
        cached = self.cache.load("eurostat_toc")
        if isinstance(cached, list) and cached:
            return cached
        try:
            response = await self.http.get(
                f"{BASE}/catalogue/toc/txt", params={"lang": "en"}, timeout=90
            )
        except Exception as exc:
            raise SourceError("Eurostat catalog did not respond") from exc
        if response.is_error:
            raise SourceError(f"Eurostat catalog returned HTTP {response.status_code}")
        reader = csv.reader(io.StringIO(response.text), delimiter="\t", quotechar='"')
        header = next(reader, None)
        items = []
        for row in reader:
            if len(row) < 7 or row[2].strip() not in {"dataset", "table"}:
                continue
            items.append(
                {
                    "code": row[1].strip(),
                    "title": row[0].strip(),
                    "start": row[5].strip(),
                    "end": row[6].strip(),
                    "updated": row[3].strip(),
                }
            )
        if header is None or not items:
            raise SourceError("Eurostat catalog has an unexpected shape")
        self.cache.save("eurostat_toc", items)
        return items

    async def search(self, query: str) -> list[Candidate]:
        items = await self.catalog()
        unique = list({e["code"]: e for e in items}.values())  # datasets repeat across folders
        found = rank(query, [(e["title"], e["code"], e) for e in unique])
        candidates = [
            Candidate(
                code=e["code"],
                title=e["title"],
                frequency=frequency_of(e["start"]),
                detail=f"data {e['start']} to {e['end']}, updated {e['updated']}",
            )
            for e in found
        ]
        self.seen_codes.update(c.code for c in candidates)
        return candidates

    async def _structure(self, code: str) -> dict[str, Any]:
        last_error: SourceError | None = None
        for geo in ("EU27_2020", "DE", None):
            params: dict[str, Any] = {"lastTimePeriod": 1, "lang": "en"}
            if geo:
                params["geo"] = geo
            try:
                body = await get_json(
                    self.http,
                    f"{BASE}/statistics/1.0/data/{code}",
                    params,
                    source=self.label,
                    retries=1,
                )
            except SourceError as exc:
                last_error = exc
                continue
            if isinstance(body, dict) and "dimension" in body:
                return body
        raise last_error or SourceError(f"Eurostat dataset {code} could not be described")

    async def inspect(self, code: str, keyword: str = "") -> dict[str, Any]:
        body = await self._structure(code)
        words = [w for w in re.findall(r"[a-z0-9]+", keyword.lower()) if len(w) > 1]
        dimensions: dict[str, Any] = {}
        allowed: dict[str, list[str]] = {}
        # Small dimensions first, so a long sector list can never push unit or
        # seasonal adjustment out of the scout's view.
        ordered = sorted(
            (d for d in body["id"] if d not in FIXED_DIMS),
            key=lambda d: len(body["dimension"][d]["category"].get("index", {})),
        )
        for dim in ordered:
            category = body["dimension"][dim]["category"]
            labels: dict[str, str] = category.get("label", {})
            codes = list(labels) or list(category.get("index", {}))
            allowed[dim] = codes

            def relevance(item: str, labels: dict[str, str] = labels) -> int:
                text = f"{item} {labels.get(item, '')}".lower()
                return -sum(word in text for word in words)

            shown = sorted(codes, key=relevance) if words else codes
            dimensions[dim] = {
                "label": body["dimension"][dim].get("label", dim),
                "categories": [
                    {"code": c, "label": labels.get(c, c)} for c in shown[:MAX_CATEGORIES]
                ],
                "truncated": len(codes) > MAX_CATEGORIES,
            }
        self.seen_codes.add(code)
        self.inspected[code] = {"allowed": allowed, "label": body.get("label", code)}
        return {
            "code": code,
            "title": body.get("label", code),
            "dimensions": dimensions,
            "instructions": (
                "Set EVERY listed dimension to exactly one category code via options "
                "(name=dimension id, value=category code). geo and time are set automatically. "
                "If a dimension was truncated, call inspect_series again with a keyword."
            ),
        }

    def validate(self, selection: Selection) -> str | None:
        base = super().validate(selection)
        if base:
            return base
        structure = self.inspected.get(selection.code)
        if structure is None:
            return f"dataset {selection.code} was never inspected, so its filters are unverified"
        chosen = {o.name: o.value for o in selection.options}
        for dim, codes in structure["allowed"].items():
            if dim not in chosen:
                if len(codes) == 1:
                    chosen[dim] = codes[0]
                    continue
                return f"dimension {dim!r} has no value; choose one of its categories"
            if chosen[dim] not in codes:
                return f"{chosen[dim]!r} is not a valid category of dimension {dim!r}"
        extra = set(chosen) - set(structure["allowed"])
        if extra:
            return f"unknown dimensions: {sorted(extra)}"
        return None

    def _filters(self, selection: Selection) -> list[tuple[str, str]]:
        structure = self.inspected.get(selection.code, {"allowed": {}})
        chosen = {o.name: o.value for o in selection.options if o.name not in FIXED_DIMS}
        for dim, codes in structure["allowed"].items():
            if dim not in chosen and len(codes) == 1:
                chosen[dim] = codes[0]
        return sorted(chosen.items())

    async def _query(
        self, selection: Selection, geo_code: str, since: str, until: str
    ) -> list[tuple[str, float]]:
        params = [("geo", geo_code), ("lang", "en"), *self._filters(selection)]
        if since:
            params.append(("sinceTimePeriod", since))
        if until:
            params.append(("untilTimePeriod", until))
        body = await get_json(
            self.http, f"{BASE}/statistics/1.0/data/{selection.code}", params, source=self.label
        )
        if not isinstance(body, dict) or "dimension" not in body:
            raise SourceError("Eurostat returned an unexpected response")
        output = []
        halves: dict[str, list[float]] = {}
        for coordinates, value in decode_jsonstat(body):
            time = coordinates.get("time", "")
            half = re.fullmatch(r"(\d{4})-?S([12])", time)
            if half:  # half-yearly data (energy prices) becomes the annual mean
                halves.setdefault(half[1], []).append(value)
                continue
            period = normalize_period(time)
            if period:
                output.append((period, value))
        for year, values in halves.items():
            if len(values) == 2:  # only complete years, never a single half
                output.append((year, sum(values) / 2))
        return sorted(output)

    async def fetch(
        self, selection: Selection, geos: list[str], start_year: int, end_year: int
    ) -> list[Observation]:
        observations = []
        for geo in geos:
            code = es_geo(geo)
            if code is None:
                continue
            try:
                rows = await self._query(selection, code, str(start_year), "")
            except SourceError:
                continue  # this geography is not in the dataset; coverage QA reports it
            for period, value in rows:
                if start_year <= int(period[:4]) <= end_year:
                    observations.append(
                        Observation(period=period, geo=geo, value=value, unit=selection.unit)
                    )
        return sorted(observations, key=lambda o: (o.geo, o.period))

    async def point(self, selection: Selection, geo: str, period: str) -> float | None:
        code = es_geo(geo)
        if code is None:
            return None
        rows = await self._query(selection, code, period, period)
        return next((value for p, value in rows if p == period), None)
