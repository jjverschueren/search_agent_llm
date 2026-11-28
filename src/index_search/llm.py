"""Provider adapter (Gemini or OpenRouter, OpenAI-compatible chat API).

Business logic never depends on provider message shapes beyond this module and
the agent loop. Every call reserves its worst-case cost in a run budget first.
"""

import asyncio
import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from index_search.config import Settings
from index_search.errors import BudgetExceeded, NotConfigured, UpstreamError, UpstreamTimeout
from index_search.security import redact

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


@dataclass
class Budget:
    limit_usd: float
    spent_usd: float = 0.0
    estimated: bool = False
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    by_model: dict[str, float] = field(default_factory=dict)

    def reserve(self, amount: float) -> None:
        if self.spent_usd + amount > self.limit_usd:
            raise BudgetExceeded("The next model call would exceed the run budget")
        self.spent_usd += amount

    def settle(self, reservation: float, actual: float, estimated: bool) -> None:
        self.spent_usd += actual - reservation
        self.estimated = self.estimated or estimated
        if self.spent_usd > self.limit_usd:
            raise BudgetExceeded("Reported usage exceeded the run budget; stopping")

    def summary(self) -> dict[str, Any]:
        return {
            "limit_usd": self.limit_usd,
            "spent_usd": round(self.spent_usd, 6),
            "estimated": self.estimated,
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "by_model": {name: round(cost, 6) for name, cost in self.by_model.items()},
        }


@dataclass(frozen=True)
class Completion:
    message: dict[str, Any]
    model: str
    cost_usd: float
    prompt_tokens: int
    completion_tokens: int


class ChatModel(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        budget: Budget,
        *,
        model: str,
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        schema_name: str = "result",
    ) -> Completion: ...


def provider_reason(response: httpx.Response, api_key: str) -> str:
    """Only the provider's short error message, with the key and secrets redacted."""
    try:
        detail: Any = response.json()
        if isinstance(detail, list):
            detail = detail[0]
        detail = detail["error"]["message"]
    except (ValueError, KeyError, TypeError, IndexError):
        return ""
    if not isinstance(detail, str) or not detail.strip():
        return ""
    if api_key:
        detail = detail.replace(api_key, "[REDACTED]")
    return f": {redact(' '.join(detail.split()))[:300]}"


def thought_signature(call: Any) -> str | None:
    """Gemini thinking models need each tool call's opaque signature echoed back."""
    try:
        value = call["extra_content"]["google"]["thought_signature"]
    except (KeyError, TypeError):
        return None
    if not isinstance(value, str) or not value or len(value) > 20_000:
        return None
    return value


class LLMClient:
    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self.client = client
        self.sleep = sleep

    async def complete(
        self,
        messages: list[dict[str, Any]],
        budget: Budget,
        *,
        model: str,
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        schema_name: str = "result",
    ) -> Completion:
        settings = self.settings
        gemini = settings.model_provider == "gemini"
        api_key = (
            settings.gemini_api_key if gemini else settings.openrouter_api_key
        ).get_secret_value()
        if not api_key or not model:
            raise NotConfigured(
                "Set GEMINI_API_KEY (and GEMINI_MODEL) in .env to run the AI agents"
                if gemini
                else "Set OPENROUTER_API_KEY and OPENROUTER_MODEL in .env"
            )
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": settings.max_output_tokens,
            "stream": False,
        }
        if gemini:
            payload["reasoning_effort"] = "low"
        else:
            payload["provider"] = {"require_parameters": True, "allow_fallbacks": False}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if response_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": response_schema},
            }
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(encoded) > 200_000:
            raise UpstreamError("Model context exceeded the application's size limit")
        # One token per UTF-8 byte is deliberately conservative for the reservation.
        reservation = (
            (len(encoded) + 1024) * settings.input_usd_per_million
            + settings.max_output_tokens * settings.output_usd_per_million
        ) / 1_000_000
        url = (GEMINI_URL if gemini else settings.openrouter_base_url) + "/chat/completions"

        for attempt in range(settings.max_retries + 1):
            budget.reserve(reservation)
            try:
                response = await self.client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        **({} if gemini else {"X-OpenRouter-Title": "Index Search"}),
                    },
                    json=payload,
                    timeout=settings.request_timeout_s,
                )
            except asyncio.CancelledError:
                budget.estimated = True
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                budget.estimated = True  # a timed-out call may still be billed
                if attempt == settings.max_retries:
                    raise UpstreamTimeout("Model provider did not respond in time") from exc
                await self.sleep(min(0.5 * 2**attempt, 4.0))
                continue
            if response.status_code == 429 or response.status_code >= 500:
                budget.estimated = True
                if attempt == settings.max_retries:
                    raise UpstreamError(
                        f"Model provider is unavailable (HTTP {response.status_code})"
                        + provider_reason(response, api_key)
                    )
                await self.sleep(min(0.5 * 2**attempt, 4.0))
                continue
            if response.is_error:
                budget.settle(reservation, 0, False)
                raise UpstreamError(
                    f"Model provider rejected the request (HTTP {response.status_code})"
                    + provider_reason(response, api_key)
                )
            try:
                body = response.json()
                message = body["choices"][0]["message"]
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    raise ValueError("Invalid assistant message")
                usage = body["usage"]
                prompt_tokens = int(usage["prompt_tokens"])
                completion_tokens = int(usage["completion_tokens"])
                if min(prompt_tokens, completion_tokens) < 0:
                    raise ValueError("Invalid token count")
                reported = usage.get("cost")
                cost = (
                    float(reported)
                    if reported is not None
                    else (
                        prompt_tokens * settings.input_usd_per_million
                        + completion_tokens * settings.output_usd_per_million
                    )
                    / 1_000_000
                )
                if not math.isfinite(cost) or cost < 0:
                    raise ValueError("Invalid cost")
            except (ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
                budget.estimated = True
                raise UpstreamError("Model provider returned an invalid response") from exc
            budget.settle(reservation, cost, reported is None)
            budget.calls += 1
            budget.prompt_tokens += prompt_tokens
            budget.completion_tokens += completion_tokens
            budget.by_model[model] = budget.by_model.get(model, 0.0) + cost
            return Completion(
                message=message,
                model=str(body.get("model", model)),
                cost_usd=cost,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        raise UpstreamError("Model provider did not return a completion")
