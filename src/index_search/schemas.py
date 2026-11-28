"""Contracts between stages. Model output must pass these before anything uses it.

Models sent to the LLM as JSON schemas avoid validation keywords that some
providers reject in strict mode; their rules are enforced afterwards in code
(see plan.normalize_plan and agents.validate_selection).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Frequency = Literal["annual", "quarterly", "monthly"]
SourceName = Literal["worldbank", "eurostat", "comtrade", "imf", "fred"]
Aggregation = Literal["mean", "sum", "last"]
FREQUENCY_RANK = {"annual": 1, "quarterly": 4, "monthly": 12}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


# ---------- The plan: the contract every later stage reads ----------


class PlanVariable(StrictModel):
    slug: str = Field(description="snake_case id, e.g. pharma_production_eu")
    label: str = Field(description="Short human label")
    description: str = Field(description="What exactly should be measured")
    source: SourceName | None = Field(description="Best public source, or null if none fits")
    geos: list[str] = Field(description="Plan geography codes (ISO3 or WLD/EU27/EA)")
    search_hint: str = Field(description="Keywords or a known code to search the catalog with")
    unit_hint: str = Field(description="Expected unit, e.g. 'index 2021=100', 'USD', 'kg'")
    aggregation: Aggregation = Field(
        description="How to aggregate to a lower frequency: sum for flows, mean for rates/indices, last for stocks"
    )
    status: Literal["active", "unresolved"]
    notes: str = Field(description="Why this variable and source; caveats")


class Plan(StrictModel):
    title: str
    summary: str
    start_year: int
    end_year: int
    frequency: Frequency
    variables: list[PlanVariable]


# ---------- Scout agent output ----------


class Option(StrictModel):
    name: str
    value: str


class Selection(StrictModel):
    status: Literal["found", "unresolved"]
    code: str = Field(description="Series/dataset/commodity code exactly as returned by the tools")
    title: str
    unit: str
    options: list[Option] = Field(
        description="Source-specific filters: Eurostat dimension=category, Comtrade flow/measure"
    )
    reason: str


# ---------- QA and report agents ----------


class IdentityVerdict(StrictModel):
    slug: str
    verdict: Literal["match", "partial", "mismatch"]
    reason: str


class IdentityReport(StrictModel):
    verdicts: list[IdentityVerdict]


class ReportDraft(StrictModel):
    headline: str
    summary: str
    findings: list[str]
    caveats: list[str]
    next_steps: list[str]


# ---------- Data ----------


class Observation(StrictModel):
    """One tidy value. `period` is '2023', '2023-Q1' or '2023-01'."""

    period: str
    geo: str
    value: float
    unit: str


class Candidate(StrictModel):
    code: str
    title: str
    unit: str = ""
    frequency: str = ""
    detail: str = ""


# ---------- Run state, persisted as run.json ----------

StageStatus = Literal["pending", "running", "done", "failed", "skipped"]


class Stage(StrictModel):
    name: str
    label: str
    kind: Literal["agent", "script"]
    status: StageStatus = "pending"
    detail: str = ""
    started_at: str | None = None
    finished_at: str | None = None


class QAResult(StrictModel):
    identity: Literal["match", "partial", "mismatch", "not_run"] = "not_run"
    identity_reason: str = ""
    refetch: Literal["pass", "fail", "not_run"] = "not_run"
    refetch_detail: str = ""
    anomalies: list[str] = Field(default_factory=list)


class VariableState(StrictModel):
    slug: str
    label: str
    source: SourceName | None
    geos: list[str]
    status: Literal[
        "planned",
        "scouting",
        "selected",
        "unresolved",
        "downloaded",
        "failed",
        "accepted",
        "rejected",
    ] = "planned"
    selection: Selection | None = None
    searched: list[str] = Field(default_factory=list)
    rows: int = 0
    geos_found: list[str] = Field(default_factory=list)
    native_frequency: str = ""
    qa: QAResult = Field(default_factory=QAResult)
    message: str = ""


class Event(StrictModel):
    at: str
    stage: str
    level: Literal["info", "warn", "error"]
    message: str


class RunState(StrictModel):
    id: str
    title: str
    request: str
    created_at: str
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    example: bool = False
    plan: Plan
    stages: list[Stage]
    variables: list[VariableState]
    events: list[Event] = Field(default_factory=list)
    budget: dict[str, object] = Field(default_factory=dict)
    files: list[str] = Field(default_factory=list)
    error: str = ""
    finished_at: str | None = None
