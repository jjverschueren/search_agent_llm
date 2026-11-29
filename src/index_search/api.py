"""HTTP service and web page.

Local mode (default): loopback-only, no sign-in by design.
Public mode (PUBLIC_MODE=true): behind a proxy with a shared secret and host check.
"""

import asyncio
import hmac
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, cast

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from index_search import __version__
from index_search.agents import make_plan, normalize_plan
from index_search.config import Settings
from index_search.errors import AppError, NotConfigured, PermissionDenied
from index_search.llm import Budget, ChatModel, LLMClient
from index_search.pipeline import FILES, Pipeline, RunStore, now, read_csv
from index_search.public import FORWARDED_HOST_HEADER, PROXY_HEADER
from index_search.schemas import Plan, StrictModel
from index_search.security import same_origin_loopback
from index_search.sources import Source, build_sources

WEB_DIR = Path(__file__).resolve().parent / "web"
WEB_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
MAX_ACTIVE_RUNS = 2
DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})


class PlanRequest(StrictModel):
    request: str = Field(min_length=10, max_length=4000)


class RunRequest(StrictModel):
    request: str = Field(default="", max_length=4000)
    plan: Plan


class Runtime:
    def __init__(
        self,
        settings: Settings,
        http: httpx.AsyncClient,
        llm: ChatModel,
        sources: Callable[[], dict[str, Source]],
    ) -> None:
        self.settings = settings
        self.http = http
        self.llm = llm
        self.make_sources = sources
        self.store = RunStore(settings)
        self.pipeline = Pipeline(settings, self.store, llm, sources)
        self.tasks: set[asyncio.Task[Any]] = set()

    def active_runs(self) -> int:
        return sum(not task.done() for task in self.tasks)


def get_runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


def local_only(request: Request) -> None:
    if not same_origin_loopback(request.headers.get("host", ""), request.headers.get("origin")):
        raise PermissionDenied("This local service only accepts same-origin requests on 127.0.0.1")


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]


def public_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin != f"https://{settings.public_host}":
        raise PermissionDenied("Cross-site requests are not accepted")


def verify_origin(request: Request, runtime: RuntimeDep) -> None:
    if not runtime.settings.public_mode:
        local_only(request)
        return
    public_origin(request, runtime.settings)


def examples(settings: Settings) -> list[dict[str, str]]:
    path = settings.examples_dir / "requests.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [i for i in items if isinstance(i, dict) and "title" in i and "request" in i]


def previews(runtime: Runtime, run_id: str, state: Any) -> dict[str, Any]:
    run_dir = runtime.store.directory(run_id)
    header, rows = read_csv(run_dir / "panel.csv")
    dict_header, dict_rows = read_csv(run_dir / "dictionary.csv")
    raw = {}
    for variable in state.variables:
        raw_header, raw_rows = read_csv(run_dir / "raw" / f"{variable.slug}.csv")
        if raw_header:
            raw[variable.slug] = {
                "header": raw_header,
                "rows": raw_rows[:8],
                "total": len(raw_rows),
            }
    report = run_dir / "report.md"
    return {
        "panel": {"header": header, "rows": rows[:12], "total": len(rows)},
        "dictionary": {"header": dict_header, "rows": dict_rows},
        "raw": raw,
        "report": report.read_text(encoding="utf-8") if report.is_file() else "",
    }


def create_app(
    settings: Settings | None = None,
    llm_factory: Callable[[Settings, httpx.AsyncClient], ChatModel] | None = None,
    sources_factory: Callable[[Settings, httpx.AsyncClient], dict[str, Source]] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configured = settings if settings is not None else Settings()
        async with httpx.AsyncClient(follow_redirects=True, trust_env=False) as http:
            llm = (llm_factory or LLMClient)(configured, http)
            make = sources_factory or build_sources
            runtime = Runtime(configured, http, llm, lambda: make(configured, http))
            # A run interrupted by a restart is reported, not left "running" forever.
            for state in runtime.store.list():
                if state.status in ("queued", "running") and not state.example:
                    state.status, state.error, state.finished_at = (
                        "failed",
                        "Interrupted by a server restart",
                        now(),
                    )
                    runtime.store.save(state)
            application.state.runtime = runtime
            try:
                yield
            finally:
                for task in runtime.tasks:
                    task.cancel()

    application = FastAPI(
        title="Index Search",
        version=__version__,
        lifespan=lifespan,
        description="Plain-English data requests to a validated panel dataset. Local service.",
    )

    @application.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @application.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [{"location": list(error["loc"]), "type": error["type"]} for error in exc.errors()]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": "Request does not match the API schema",
                    "fields": fields,
                }
            },
        )

    @application.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "The request failed"}},
        )

    @application.get("/", include_in_schema=False)
    async def root() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers=WEB_HEADERS)

    application.mount("/ui", StaticFiles(directory=WEB_DIR), name="ui")

    @application.middleware("http")
    async def public_gate(request: Request, call_next: Any) -> Any:
        """Public mode: only the proxy (shared secret) for the configured host gets in."""
        runtime: Runtime | None = getattr(request.app.state, "runtime", None)
        if runtime is None or not runtime.settings.public_mode:
            return await call_next(request)
        s = runtime.settings
        secret = request.headers.get(PROXY_HEADER, "").encode()
        trusted = hmac.compare_digest(secret, s.proxy_secret.get_secret_value().encode())
        if not trusted or request.headers.get(FORWARDED_HOST_HEADER) != s.public_host:
            return JSONResponse(
                status_code=403,
                content={"error": {"code": "permission_denied", "message": "Forbidden"}},
            )
        if request.url.path in DOCS_PATHS:
            return JSONResponse(
                status_code=404, content={"error": {"code": "not_found", "message": "Not found"}}
            )
        return await call_next(request)

    @application.middleware("http")
    async def web_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        if request.url.path.startswith("/ui/"):
            response.headers.update(WEB_HEADERS)
        return response

    @application.get("/healthz")
    async def health(request: Request) -> dict[str, Any]:
        runtime: Runtime | None = getattr(request.app.state, "runtime", None)
        if runtime is None:
            return {"status": "ok", "version": __version__}
        s = runtime.settings
        sources = runtime.make_sources()
        return {
            "status": "ok",
            "version": __version__,
            "llm_configured": s.llm_configured,
            "provider": s.model_provider,
            "smart_model": s.smart_model,
            "fast_model": s.fast_model,
            "run_budget_usd": s.run_budget_usd,
            "public": s.public_mode,
            "example_url": s.public_example_url if s.public_mode else "",
            "sources": [
                {
                    "name": x.name,
                    "label": x.label,
                    "enabled": x.enabled,
                    "frequencies": list(x.frequencies),
                    "coverage": x.coverage,
                }
                for x in sources.values()
            ],
        }

    api = APIRouter(prefix="/v1", dependencies=[Depends(verify_origin)])

    @api.get("/examples")
    async def list_examples(runtime: RuntimeDep) -> list[dict[str, str]]:
        return examples(runtime.settings)

    @api.post("/plan")
    async def plan(body: PlanRequest, runtime: RuntimeDep) -> dict[str, Any]:
        if not runtime.settings.llm_configured:
            raise NotConfigured("Add GEMINI_API_KEY to .env and restart to use the AI agents")
        budget = Budget(runtime.settings.plan_budget_usd)
        result = await make_plan(
            runtime.llm, runtime.settings, runtime.make_sources(), body.request, budget
        )
        return {
            "plan": result.model_dump(),
            "cost_usd": round(budget.spent_usd, 6),
            "model": runtime.settings.smart_model,
        }

    @api.post("/runs", status_code=202)
    async def start_run(body: RunRequest, runtime: RuntimeDep) -> dict[str, str]:
        if not runtime.settings.llm_configured:
            raise NotConfigured("Add GEMINI_API_KEY to .env and restart to use the AI agents")
        if runtime.active_runs() >= MAX_ACTIVE_RUNS:
            raise AppError("Two runs are already in progress; wait for one to finish")
        checked = normalize_plan(body.plan, runtime.settings, runtime.make_sources())
        state = runtime.store.create(checked, body.request)
        task = asyncio.create_task(runtime.pipeline.run(state))
        runtime.tasks.add(task)
        task.add_done_callback(runtime.tasks.discard)
        return {"id": state.id}

    @api.get("/runs")
    async def list_runs(runtime: RuntimeDep) -> list[dict[str, Any]]:
        return [
            {
                "id": s.id,
                "title": s.title,
                "status": s.status,
                "created_at": s.created_at,
                "example": s.example,
                "variables": len(s.variables),
                "accepted": sum(v.status == "accepted" for v in s.variables),
                "spent_usd": s.budget.get("spent_usd"),
            }
            for s in runtime.store.list()
        ]

    @api.get("/runs/{run_id}")
    async def get_run(run_id: str, runtime: RuntimeDep) -> dict[str, Any]:
        state = runtime.store.load(run_id)
        return {"state": state.model_dump(), "preview": previews(runtime, run_id, state)}

    @api.get("/runs/{run_id}/files/{name}")
    async def download(run_id: str, name: str, runtime: RuntimeDep) -> FileResponse:
        path = runtime.store.file(run_id, name)
        return FileResponse(path, media_type=FILES[name], filename=f"{run_id}-{name}")

    application.include_router(api)
    return application


app = create_app()
