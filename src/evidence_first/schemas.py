"""Shared contracts. Untrusted model and tool inputs must pass these schemas."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Principal(StrictModel):
    user_id: str
    scopes: frozenset[str] = frozenset({"research:read"})


class Evidence(StrictModel):
    id: str
    title: str
    url: str
    text: str
    source_type: Literal["document", "indicator"]
    page: int | None = None
    country: str | None = None
    indicator: str | None = None
    year: int | None = None
    unit: str | None = None
    value: float | None = None
    published_at: str | None = None
    retrieved_at: str | None = None


class NumericClaim(StrictModel):
    evidence_id: str
    value: float
    country: str
    indicator: str
    year: int
    unit: str


class Answer(StrictModel):
    text: str = Field(min_length=1, max_length=12000)
    citations: list[str] = Field(max_length=20)
    numbers: list[NumericClaim] = Field(max_length=30)
    abstained: bool
    refusal_reason: str | None


class ToolResult(StrictModel):
    name: str
    data: dict[str, Any] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)
    error: str | None = None


class TraceEvent(StrictModel):
    stage: str
    duration_ms: float = 0
    details: dict[str, Any] = Field(default_factory=dict)


class ResearchRequest(StrictModel):
    question: str = Field(min_length=3, max_length=2000)


class ResearchResponse(StrictModel):
    request_id: str
    mode: Literal["fixture", "live"]
    status: Literal[
        "completed", "refused", "budget_exhausted", "turn_limit", "timeout", "validation_failed"
    ]
    answer: Answer
    evidence: list[Evidence]
    trace: list[TraceEvent]
    model: str
    cost_usd: float
    cost_kind: Literal["reported", "estimated", "fixture"]
    elapsed_ms: float
