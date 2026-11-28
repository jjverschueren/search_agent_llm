"""Scripted model and in-memory source: the pipeline runs end to end with no network."""

import copy
import json
from pathlib import Path
from typing import Any

from index_search.config import Settings
from index_search.llm import Completion
from index_search.schemas import Candidate, Observation, Plan, PlanVariable, Selection
from index_search.sources.base import CatalogCache, Source


def settings(tmp_path, **overrides) -> Settings:
    values = {
        "data_dir": tmp_path / "var",
        "examples_dir": tmp_path / "examples",
        "gemini_api_key": "test-key",
        "gemini_model": "smart-model",
        "gemini_fast_model": "fast-model",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def tool_call(
    name: str, arguments: dict[str, Any], call_id: str = "call-1", signature: str | None = None
):
    call = {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }
    if signature:
        call["extra_content"] = {"google": {"thought_signature": signature}}
    return {"role": "assistant", "content": None, "tool_calls": [call]}


def text(content: Any) -> dict[str, Any]:
    body = content if isinstance(content, str) else json.dumps(content)
    return {"role": "assistant", "content": body}


def selection(code: str, title: str = "Series", unit: str = "index", options=None, status="found"):
    return {
        "status": status,
        "code": code,
        "title": title,
        "unit": unit,
        "options": options or [],
        "reason": "best match",
    }


class ScriptedLLM:
    """Replies in order, or via a routing function on (schema_name, tools, messages)."""

    def __init__(self, replies=None, route=None, cost=0.001):
        self.replies = list(replies or [])
        self.route = route
        self.cost = cost
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self, messages, budget, *, model, tools=None, response_schema=None, schema_name="result"
    ):
        self.calls.append(
            copy.deepcopy(
                {"messages": messages, "model": model, "tools": tools, "schema": schema_name}
            )
        )
        budget.reserve(self.cost)
        if self.route is not None:
            message = self.route(schema_name, tools, messages)
        elif self.replies:
            message = self.replies.pop(0)
        else:
            raise AssertionError("ScriptedLLM ran out of replies")
        budget.settle(self.cost, self.cost, False)
        budget.calls += 1
        return Completion(
            message=message, model=model, cost_usd=self.cost, prompt_tokens=10, completion_tokens=5
        )


class FakeSource(Source):
    name = "worldbank"
    label = "Fake Bank"
    coverage = "Fake annual data for tests."
    frequencies = ("annual",)

    def __init__(self, catalog=None, data=None, drift: float = 0.0, name: str = "worldbank"):
        super().__init__(None, CatalogCache(Path(".")))  # type: ignore[arg-type]
        self.name = name
        self.catalog = catalog or {
            "POP65": "Population ages 65 and above, total",
            "GDPG": "GDP growth",
        }
        self.data = data or {}
        self.drift = drift
        self.fetches = 0

    async def search(self, query: str) -> list[Candidate]:
        found = [Candidate(code=c, title=t, frequency="annual") for c, t in self.catalog.items()]
        self.seen_codes.update(c.code for c in found)
        return found

    async def inspect(self, code: str) -> dict[str, Any]:
        if code not in self.catalog:
            return {"error": "unknown"}
        self.seen_codes.add(code)
        return {"code": code, "title": self.catalog[code]}

    async def fetch(self, selection: Selection, geos, start_year, end_year) -> list[Observation]:
        self.fetches += 1
        rows = self.data.get(selection.code, {})
        return [
            Observation(period=str(year), geo=geo, value=value, unit=selection.unit)
            for geo, series in rows.items()
            if geo in geos
            for year, value in series.items()
            if start_year <= year <= end_year
        ]

    async def point(self, selection: Selection, geo: str, period: str) -> float | None:
        value = self.data.get(selection.code, {}).get(geo, {}).get(int(period))
        return None if value is None else value + self.drift


def plan(variables: list[PlanVariable] | None = None, **overrides) -> Plan:
    values = {
        "title": "Test panel",
        "summary": "A test",
        "start_year": 2015,
        "end_year": 2020,
        "frequency": "annual",
        "variables": variables
        or [
            PlanVariable(
                slug="wb_pop65",
                label="Population 65+",
                description="People aged 65 and over",
                source="worldbank",
                geos=["CHL", "JPN"],
                search_hint="population 65",
                unit_hint="people",
                aggregation="last",
                status="active",
                notes="",
            )
        ],
    }
    values.update(overrides)
    return Plan(**values)
