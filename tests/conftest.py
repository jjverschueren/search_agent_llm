"""Tests are offline by construction, even when .env contains a real API key."""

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
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODEL",
        "APP_MODE",
        "READER_TOKEN",
        "REVIEWER_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
