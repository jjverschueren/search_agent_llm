"""Shared plumbing for public data sources.

A source does four deterministic things: search its catalog, describe one
series, download observations, and re-download a single point for QA. The scout
agent only decides *which* code and filters to use; it never touches values.
"""

import asyncio
import json
import re
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import httpx

from index_search.errors import SourceError
from index_search.schemas import Candidate, Observation, Selection

STOPWORDS = frozenset(
    "a an and the of in on for to by with from at as or per total all data annual monthly "
    "quarterly series index rate value values".split()
)
CATALOG_MAX_AGE_S = 7 * 24 * 3600


def tokens(text: str) -> list[str]:
    return [word for word in re.findall(r"[a-z0-9]+", text.lower()) if word not in STOPWORDS]


def rank(query: str, items: list[tuple[str, str, Any]], limit: int = 12) -> list[Any]:
    """Keyword ranking over (title, description, payload); title matches weigh more.

    Deliberately simple and explainable: no embeddings. The scout agent can
    always refine its query and search again.
    """
    words = tokens(query)
    if not words:
        return []
    phrase = " ".join(words)
    scored: list[tuple[float, int, Any]] = []
    for position, (title, description, payload) in enumerate(items):
        title_text = title.lower()
        title_words = set(tokens(title))
        description_words = set(tokens(description))
        hits = sum(word in title_words for word in words)
        if hits == 0 and not any(word in description_words for word in words):
            continue
        score = 3.0 * hits + sum(word in description_words for word in words)
        if hits == len(words):
            score += 4
        if phrase and phrase in title_text:
            score += 6
        score -= len(title_words) * 0.05  # prefer concise, canonical titles
        scored.append((score, -position, payload))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [payload for _, _, payload in scored[:limit]]


def quota_message(source: str, response: httpx.Response) -> str | None:
    """Free public APIs (UN Comtrade) answer 403 when the call quota is used up."""
    text = response.text[:500]
    if "quota" not in text.lower():
        return None
    wait = re.search(r"(\d{2}:\d{2}:\d{2})", text)
    when = f"; it refills in {wait[1]}" if wait else ""
    return f"{source}: the free API call quota is used up{when}. Retry later (cached downloads are reused)."


async def get_json(
    http: httpx.AsyncClient,
    url: str,
    params: Any = None,
    *,
    source: str,
    retries: int = 2,
    backoff_s: float = 1.5,
    timeout_s: float = 60,
) -> Any:
    """GET with bounded retries on timeouts, 429 and 5xx. Errors never echo URLs (keys)."""
    for attempt in range(retries + 1):
        try:
            response = await http.get(url, params=params, timeout=timeout_s)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            if attempt == retries:
                raise SourceError(f"{source} did not respond") from exc
            await asyncio.sleep(backoff_s * (attempt + 1))
            continue
        if response.status_code == 429 or response.status_code >= 500:
            if attempt == retries:
                raise SourceError(f"{source} is unavailable (HTTP {response.status_code})")
            await asyncio.sleep(backoff_s * (attempt + 1) * 2)
            continue
        if response.is_error:
            raise SourceError(
                quota_message(source, response)
                or f"{source} rejected the query (HTTP {response.status_code})"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError(f"{source} returned invalid JSON") from exc
    raise SourceError(f"{source} did not return data")


class CatalogCache:
    """On-disk JSON cache: catalogs for a week, rate-limited downloads for a day."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def load(self, name: str, max_age_s: float = CATALOG_MAX_AGE_S) -> Any | None:
        path = self.directory / f"{name}.json"
        if not path.is_file() or time.time() - path.stat().st_mtime > max_age_s:
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, name: str, value: Any) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{name}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)


def option(selection: Selection, name: str, default: str = "") -> str:
    for item in selection.options:
        if item.name == name:
            return item.value
    return default


class Source(ABC):
    name: str
    label: str
    coverage: str  # one paragraph for the planner and scout prompts
    frequencies: tuple[str, ...]
    requires_key: bool = False

    def __init__(self, http: httpx.AsyncClient, cache: CatalogCache) -> None:
        self.http = http
        self.cache = cache
        # Codes and filter values the scout actually saw; a selection outside
        # this set is a hallucination and is rejected.
        self.seen_codes: set[str] = set()
        self.inspected: dict[str, dict[str, Any]] = {}

    @property
    def enabled(self) -> bool:
        return True

    @abstractmethod
    async def search(self, query: str) -> list[Candidate]: ...

    @abstractmethod
    async def inspect(self, code: str) -> dict[str, Any]: ...

    @abstractmethod
    async def fetch(
        self, selection: Selection, geos: list[str], start_year: int, end_year: int
    ) -> list[Observation]: ...

    @abstractmethod
    async def point(self, selection: Selection, geo: str, period: str) -> float | None:
        """Re-download one observation independently, for spot-check QA."""

    def validate(self, selection: Selection) -> str | None:
        """Return a reason when a selection is not grounded in what the tools showed."""
        if selection.code not in self.seen_codes:
            return f"code {selection.code!r} never appeared in a {self.label} search or inspection"
        return None
