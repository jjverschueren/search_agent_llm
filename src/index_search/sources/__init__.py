"""Public data sources. Each run gets fresh instances so 'seen codes' never leak across runs."""

import httpx

from index_search.config import Settings
from index_search.sources.base import CatalogCache, Source
from index_search.sources.comtrade import Comtrade
from index_search.sources.eurostat import Eurostat
from index_search.sources.fred import FRED
from index_search.sources.imf import IMF
from index_search.sources.worldbank import WorldBank


def build_sources(settings: Settings, http: httpx.AsyncClient) -> dict[str, Source]:
    cache = CatalogCache(settings.cache_dir)
    sources: list[Source] = [
        WorldBank(http, cache),
        Eurostat(http, cache),
        Comtrade(http, cache),
        IMF(http, cache),
        FRED(http, cache, settings.fred_api_key.get_secret_value()),
    ]
    return {source.name: source for source in sources}


__all__ = ["Source", "build_sources"]
