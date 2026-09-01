import httpx
import pytest
from pydantic import ValidationError

from evidence_first.api import create_app
from evidence_first.config import Settings
from evidence_first.errors import BudgetExceeded, UpstreamError, UpstreamTimeout
from evidence_first.llm import Budget, OpenRouterClient


def settings(**kwargs):
    return Settings(
        _env_file=None, openrouter_api_key="test-only", openrouter_model="test/model", **kwargs
    )


async def no_sleep(seconds):
    pass


async def test_health_needs_no_key():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_live_mode_requires_credentials():
    with pytest.raises(ValidationError, match="Live mode requires"):
        Settings(_env_file=None, app_mode="live", openrouter_api_key="", openrouter_model="")


def test_rejects_credential_exfiltration_endpoint():
    with pytest.raises(ValidationError, match="official"):
        settings(openrouter_base_url="https://attacker.example")


def test_settings_repr_hides_key():
    assert "test-only" not in repr(settings())


async def test_success_uses_reported_cost_and_required_features():
    def handler(request):
        import json

        payload = json.loads(request.content)
        assert payload["provider"] == {"require_parameters": True, "allow_fallbacks": False}
        assert payload["response_format"]["json_schema"]["strict"] is True
        return httpx.Response(
            200,
            json={
                "model": "test/model",
                "choices": [{"message": {"role": "assistant", "content": "{}"}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5, "cost": 0.002},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        budget = Budget(1)
        result = await OpenRouterClient(settings(), http).complete(
            [{"role": "user", "content": "test"}],
            budget,
            response_schema={"type": "object"},
        )
    assert budget.spent_usd == pytest.approx(0.002)
    assert result.estimated is False


async def test_budget_prevents_network_call():
    def handler(request):
        pytest.fail("Must not call provider when reservation cannot fit")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(BudgetExceeded):
            await OpenRouterClient(settings(), http).complete([], Budget(0.00001))


async def test_timeout_is_bounded_and_reservations_are_retained():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("private upstream message")

    budget = Budget(1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(UpstreamTimeout, match="retry limits"):
            await OpenRouterClient(settings(), http, no_sleep).complete([], budget)
    assert calls == 3
    assert budget.spent_usd > 0
    assert budget.estimated


async def test_400_is_not_retried_and_does_not_leak_response():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(400, text="secret-token-in-raw-response")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(UpstreamError) as captured:
            await OpenRouterClient(settings(), http, no_sleep).complete([], Budget(1))
    assert calls == 1
    assert "secret-token" not in str(captured.value)


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_transient_http_errors_are_bounded(status):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(status)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(UpstreamError):
            await OpenRouterClient(settings(), http, no_sleep).complete([], Budget(1))
    assert calls == 3


async def test_invalid_usage_fails_closed():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": -1},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(UpstreamError, match="invalid response"):
            await OpenRouterClient(settings(), http).complete([], Budget(1))


async def test_outer_cancellation_keeps_reservation_marked_as_estimated():
    import asyncio

    async def handler(request):
        await asyncio.Event().wait()

    budget = Budget(1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.02):
                await OpenRouterClient(settings(), http).complete([], budget)
    assert budget.spent_usd > 0
    assert budget.estimated
