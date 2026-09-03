"""Authenticated HTTP surface; approval is never a model tool."""

import asyncio
import time
from collections import OrderedDict, defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, cast
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field

from evidence_first import __version__
from evidence_first.agent import ResearchAgent
from evidence_first.config import Settings
from evidence_first.errors import AppError
from evidence_first.llm import OpenRouterClient
from evidence_first.reports import ReportNotFound, ReportStore
from evidence_first.retrieval import DocumentIndex
from evidence_first.schemas import Principal, ResearchRequest, ResearchResponse, StrictModel
from evidence_first.security import audit_event, authenticate
from evidence_first.tools import IndicatorStore, ToolRegistry


class RateLimited(AppError):
    code = "rate_limited"
    status_code = 429


class HealthResponse(StrictModel):
    status: str = "ok"
    version: str = __version__


class DraftRequest(StrictModel):
    request_id: str = Field(min_length=36, max_length=36)
    idempotency_key: str = Field(min_length=1, max_length=128)


class ApprovalRequest(StrictModel):
    expected_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class Runtime:
    """Single-process runtime, not a distributed identity or rate-limit store."""

    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self.settings = settings
        self.index = DocumentIndex(settings.corpus_path)
        self.indicators = IndicatorStore(settings.indicators_path, settings.app_mode, http)
        self.registry = ToolRegistry(self.indicators, self.index.search)
        self.agent = ResearchAgent(settings, self.registry, OpenRouterClient(settings, http))
        self.reports = ReportStore(settings.data_dir)
        self.results: OrderedDict[str, tuple[str, float, ResearchResponse]] = OrderedDict()
        self.calls: dict[str, deque[float]] = defaultdict(deque)
        self.semaphore = asyncio.Semaphore(2)

    async def research(self, question: str, principal: Principal) -> ResearchResponse:
        now = time.monotonic()
        history = self.calls[principal.user_id]
        while history and now - history[0] > 60:
            history.popleft()
        if len(history) >= 10:
            raise RateLimited("Limit of ten research requests per minute reached")
        if self.semaphore.locked():
            raise RateLimited("Both research slots are busy; retry shortly")
        history.append(now)
        async with self.semaphore:
            response = await self.agent.run(question, principal)
        self.results[response.request_id] = (principal.user_id, time.monotonic(), response)
        while len(self.results) > 128:
            self.results.popitem(last=False)
        audit_event(
            self.settings.data_dir / "audit.jsonl",
            {
                "event": "research_completed",
                "principal": principal.user_id,
                "request_id": response.request_id,
                "status": response.status,
                "model": response.model,
                "mode": response.mode,
                "cost_usd": response.cost_usd,
                "cost_kind": response.cost_kind,
                "elapsed_ms": response.elapsed_ms,
                "trace": [item.model_dump(mode="json") for item in response.trace],
            },
        )
        return response

    def result(self, request_id: str, principal: Principal) -> ResearchResponse:
        stored = self.results.get(request_id)
        if stored is None or stored[0] != principal.user_id or time.monotonic() - stored[1] > 900:
            raise ReportNotFound("Research result not found or expired; run the query again")
        return stored[2]


def get_runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


_bearer = HTTPBearer(auto_error=False)


def get_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    return authenticate(
        credentials.credentials if credentials else "", get_runtime(request).settings
    )


PrincipalDep = Annotated[Principal, Depends(get_principal)]
RuntimeDep = Annotated[Runtime, Depends(get_runtime)]


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configured = settings if settings is not None else Settings()
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as http:
            runtime = Runtime(configured, http)
            application.state.runtime = runtime
            try:
                yield
            finally:
                runtime.indicators.close()

    application = FastAPI(
        title="Evidence First",
        version=__version__,
        lifespan=lifespan,
        description="Public macro research with validated numbers, source provenance and explicit approval. Local portfolio service; not financial advice.",
    )

    @application.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {"code": exc.code, "message": exc.message},
                "request_id": str(uuid4()),
            },
        )

    @application.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": "Request does not match the API schema",
                    "fields": [
                        {"location": list(error["loc"]), "type": error["type"]}
                        for error in exc.errors()
                    ],
                }
            },
        )

    @application.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "The request failed; inspect local service health",
                }
            },
        )

    @application.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/docs")

    @application.get("/healthz", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse()

    @application.post("/v1/research", response_model=ResearchResponse)
    async def research(
        body: ResearchRequest, user: PrincipalDep, service: RuntimeDep
    ) -> ResearchResponse:
        return await service.research(body.question, user)

    @application.post("/v1/reports", status_code=201)
    def draft(body: DraftRequest, user: PrincipalDep, service: RuntimeDep) -> dict[str, Any]:
        report = service.reports.create(
            service.result(body.request_id, user), user, body.idempotency_key
        )
        audit_event(
            service.settings.data_dir / "audit.jsonl",
            {"event": "report_drafted", "principal": user.user_id, "report_id": report["id"]},
        )
        return report

    @application.get("/v1/reports/{report_id}")
    def get_report(report_id: str, user: PrincipalDep, service: RuntimeDep) -> dict[str, Any]:
        return service.reports.get(report_id, user)

    @application.post("/v1/reports/{report_id}/approve")
    def approve(
        report_id: str, body: ApprovalRequest, user: PrincipalDep, service: RuntimeDep
    ) -> dict[str, Any]:
        report = service.reports.approve(report_id, user, body.expected_digest)
        audit_event(
            service.settings.data_dir / "audit.jsonl",
            {
                "event": "report_approved",
                "principal": user.user_id,
                "report_id": report_id,
                "digest": report["digest"],
            },
        )
        return report

    @application.post("/v1/reports/{report_id}/publish")
    def publish(report_id: str, user: PrincipalDep, service: RuntimeDep) -> dict[str, Any]:
        report = service.reports.publish(report_id, user)
        audit_event(
            service.settings.data_dir / "audit.jsonl",
            {
                "event": "report_delivered_locally",
                "principal": user.user_id,
                "report_id": report_id,
            },
        )
        return report

    return application


app = create_app()
