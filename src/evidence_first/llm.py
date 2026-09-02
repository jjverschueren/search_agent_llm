"""Small OpenRouter adapter; business logic never depends on provider messages."""

import asyncio
import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from evidence_first.config import Settings
from evidence_first.errors import BudgetExceeded, UpstreamError, UpstreamTimeout


@dataclass
class Budget:
    limit_usd: float
    spent_usd: float = 0.0
    estimated: bool = False

    def reserve(self, amount: float) -> None:
        if self.spent_usd + amount > self.limit_usd:
            raise BudgetExceeded("The next model call would exceed the request budget")
        self.spent_usd += amount

    def settle(self, reservation: float, actual: float, estimated: bool) -> None:
        self.spent_usd += actual - reservation
        self.estimated = self.estimated or estimated
        if self.spent_usd > self.limit_usd:
            raise BudgetExceeded("Reported usage exceeded the configured budget; stopping")


@dataclass(frozen=True)
class Completion:
    message: dict[str, Any]
    model: str
    cost_usd: float
    estimated: bool
    prompt_tokens: int
    completion_tokens: int


class OpenRouterClient:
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
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> Completion:
        if not self.settings.openrouter_api_key.get_secret_value():
            raise UpstreamError("Set OPENROUTER_API_KEY before making live requests")
        payload: dict[str, Any] = {
            "model": self.settings.openrouter_model,
            "messages": messages,
            "max_tokens": self.settings.max_output_tokens,
            "stream": False,
            "provider": {"require_parameters": True, "allow_fallbacks": False},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if response_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "evidence_answer",
                    "strict": True,
                    "schema": response_schema,
                },
            }
        # One token per UTF-8 byte plus overhead is deliberately conservative for text.
        # Rates are user-configured upper bounds, not a hard provider billing guarantee.
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(encoded) > 100_000:
            raise UpstreamError("Model context exceeded the application's size limit")
        reservation = (
            (len(encoded) + 1024) * self.settings.input_usd_per_million
            + self.settings.max_output_tokens * self.settings.output_usd_per_million
        ) / 1_000_000

        for attempt in range(self.settings.max_retries + 1):
            budget.reserve(reservation)
            try:
                response = await self.client.post(
                    f"{self.settings.openrouter_base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.settings.openrouter_api_key.get_secret_value()}",
                        "X-OpenRouter-Title": "Evidence First",
                    },
                    json=payload,
                    timeout=self.settings.request_timeout_s,
                )
            except asyncio.CancelledError:
                # The outer agent deadline may cancel an already billed request.
                budget.estimated = True
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                # A timeout can still be billed. Keep its reservation in the budget.
                budget.estimated = True
                if attempt == self.settings.max_retries:
                    raise UpstreamTimeout(
                        "Model provider did not respond within retry limits"
                    ) from exc
                await self.sleep(min(0.25 * 2**attempt, 2.0))
                continue
            if response.status_code == 429 or response.status_code >= 500:
                # Keep a conservative reservation for uncertain upstream execution.
                budget.estimated = True
                if attempt == self.settings.max_retries:
                    raise UpstreamError("Model provider is unavailable; retry later")
                await self.sleep(min(0.25 * 2**attempt, 2.0))
                continue
            if response.is_error:
                # Do not include upstream content: it may echo request secrets.
                budget.settle(reservation, 0, False)
                raise UpstreamError(
                    f"Model provider rejected the request (HTTP {response.status_code})"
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
                estimated = reported is None
                cost = (
                    float(reported)
                    if reported is not None
                    else (
                        prompt_tokens * self.settings.input_usd_per_million
                        + completion_tokens * self.settings.output_usd_per_million
                    )
                    / 1_000_000
                )
                if not math.isfinite(cost) or cost < 0:
                    raise ValueError("Invalid cost")
            except (ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
                budget.estimated = True
                raise UpstreamError("Model provider returned an invalid response") from exc
            budget.settle(reservation, cost, estimated)
            return Completion(
                message=message,
                model=str(body.get("model", self.settings.openrouter_model)),
                cost_usd=cost,
                estimated=estimated,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        raise UpstreamError("Model provider did not return a completion")
