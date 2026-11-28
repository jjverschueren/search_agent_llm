import json

import httpx
import pytest
from fakes import settings

from index_search.errors import BudgetExceeded, NotConfigured, UpstreamError
from index_search.llm import Budget, LLMClient, thought_signature
from index_search.security import redact, same_origin_loopback


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_gemini_call_uses_requested_model_and_estimates_cost(tmp_path):
    def handler(request):
        payload = json.loads(request.content)
        assert request.url.host == "generativelanguage.googleapis.com"
        assert payload["model"] == "fast-model"
        assert payload["response_format"]["json_schema"]["name"] == "selection"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "{}"}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            },
        )

    budget = Budget(1)
    async with client(handler) as http:
        result = await LLMClient(settings(tmp_path), http).complete(
            [{"role": "user", "content": "x"}],
            budget,
            model="fast-model",
            response_schema={"type": "object"},
            schema_name="selection",
        )
    assert result.cost_usd == pytest.approx((1000 * 2 + 100 * 10) / 1e6)
    assert budget.estimated is True and budget.calls == 1
    assert budget.by_model == {"fast-model": pytest.approx(result.cost_usd)}


async def test_provider_error_is_readable_but_never_leaks_the_key(tmp_path):
    def handler(request):
        return httpx.Response(400, json={"error": {"message": "Bad request for key test-key"}})

    async with client(handler) as http:
        with pytest.raises(UpstreamError) as caught:
            await LLMClient(settings(tmp_path), http).complete([], Budget(1), model="m")
    assert "HTTP 400" in caught.value.message and "test-key" not in caught.value.message


async def test_budget_blocks_the_call_before_any_request(tmp_path):
    def handler(request):
        pytest.fail("must not call the provider")

    async with client(handler) as http:
        with pytest.raises(BudgetExceeded):
            await LLMClient(settings(tmp_path), http).complete([], Budget(0.000001), model="m")


async def test_missing_key_is_a_configuration_error(tmp_path):
    async with client(lambda r: pytest.fail("no call")) as http:
        with pytest.raises(NotConfigured):
            await LLMClient(settings(tmp_path, gemini_api_key=""), http).complete(
                [], Budget(1), model="m"
            )


def test_thought_signature_is_bounded():
    assert thought_signature({"extra_content": {"google": {"thought_signature": "abc"}}}) == "abc"
    assert (
        thought_signature({"extra_content": {"google": {"thought_signature": "x" * 30000}}}) is None
    )
    assert thought_signature({}) is None


def test_redaction_and_loopback_rules():
    assert "abc123" not in redact("api_key=abc123 and me@example.com")
    assert same_origin_loopback("127.0.0.1:8000", None)
    assert same_origin_loopback("localhost:8000", "http://localhost:8000")
    assert not same_origin_loopback("127.0.0.1:8000", "https://evil.example")
    assert not same_origin_loopback("evil.example", None)
