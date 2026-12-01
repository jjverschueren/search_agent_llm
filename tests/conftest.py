"""Tests are offline by construction, even when .env contains real API keys."""

import httpx
import pytest


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    async def blocked_async(*args, **kwargs):
        pytest.fail("Unmocked network request in an offline test")

    def blocked_sync(*args, **kwargs):
        pytest.fail("Unmocked network request in an offline test")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked_sync)


@pytest.fixture(autouse=True)
def isolate_developer_secrets(monkeypatch):
    # Explicit test settings still work; inherited shell credentials never do.
    for name in (
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "GEMINI_FAST_MODEL",
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODEL",
        "MODEL_PROVIDER",
        "FRED_API_KEY",
        "DATA_DIR",
        "EXAMPLES_DIR",
        "PUBLIC_MODE",
        "PUBLIC_HOST",
        "PROXY_SECRET",
        "SESSION_SECRET",
        "TURNSTILE_SITE_KEY",
        "TURNSTILE_SECRET",
        "ACCESS_CODES",
        "PUBLIC_EXAMPLE_URL",
        "RUN_BUDGET_USD",
        "PLAN_BUDGET_USD",
        "MAX_VARIABLES",
    ):
        monkeypatch.delenv(name, raising=False)
