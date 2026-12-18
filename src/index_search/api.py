"""HTTP service and web page.

Local mode (default): loopback-only, no sign-in by design.
Public mode (PUBLIC_MODE=true): behind a proxy with a shared secret, access
codes, per-code run scoping, quotas and spending caps (see public.py).
"""

import asyncio
import hmac
import html
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, cast

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from index_search import __version__
from index_search.agents import make_plan, normalize_plan
from index_search.config import Settings
from index_search.errors import (
    AccessRequired,
    AppError,
    DemoLimit,
    NotConfigured,
    NotFound,
    PermissionDenied,
)
from index_search.llm import Budget, ChatModel, LLMClient
from index_search.pipeline import FILES, RUN_ID, Pipeline, RunStore, now, read_csv
from index_search.public import (
    CLIENT_IP_HEADER,
    COOKIE,
    FORWARDED_HOST_HEADER,
    PROXY_HEADER,
    CodeBook,
    Grant,
    Limits,
    keyed_hash,
    read_session,
    sign_session,
    verify_turnstile,
)
from index_search.schemas import Plan, RunState, StrictModel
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
USAGE_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization",
    "Access-Control-Max-Age": "86400",
    "Cache-Control": "no-store",
}
# The public demo loads Cloudflare Turnstile when it asks for an access code.
ACCESS_HEADERS = {
    **WEB_HEADERS,
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self' https://challenges.cloudflare.com; "
        "frame-src https://challenges.cloudflare.com; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}
MAX_ACTIVE_RUNS = 2
DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})

Captcha = Callable[[str, str], Awaitable[bool]]


class PlanRequest(StrictModel):
    request: str = Field(min_length=10, max_length=4000)


class RunRequest(StrictModel):
    request: str = Field(default="", max_length=4000)
    plan: Plan


class AccessRequest(StrictModel):
    code: str = Field(min_length=1, max_length=64)
    token: str = Field(default="", max_length=4096)
    require_runs: bool = False


class Runtime:
    def __init__(
        self,
        settings: Settings,
        http: httpx.AsyncClient,
        llm: ChatModel,
        sources: Callable[[], dict[str, Source]],
        captcha: Captcha | None = None,
    ) -> None:
        self.settings = settings
        self.http = http
        self.llm = llm
        self.make_sources = sources
        self.store = RunStore(settings)
        self.pipeline = Pipeline(settings, self.store, llm, sources)
        self.tasks: set[asyncio.Task[Any]] = set()
        self.codes = CodeBook(settings)
        self.limits = Limits(settings)
        self.captcha: Captcha = captcha or (
            lambda token, ip: verify_turnstile(http, settings, token, ip)
        )

    def active_runs(self) -> int:
        return sum(not task.done() for task in self.tasks)


def get_runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


def local_only(request: Request) -> None:
    if not same_origin_loopback(request.headers.get("host", ""), request.headers.get("origin")):
        raise PermissionDenied("This local service only accepts same-origin requests on 127.0.0.1")


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]


@dataclass(frozen=True)
class Caller:
    """Who is calling: the local user (grant None) or a demo access code."""

    grant: Grant | None
    ip: str = ""

    def can_see(self, runtime: Runtime, state: RunState) -> bool:
        if self.grant is None or state.example:
            return True
        return runtime.limits.owner(state.id) == self.grant.id


def raw_client_ip(request: Request) -> str:
    # Trusted only in public mode, where the proxy secret was already checked.
    forwarded = request.headers.get(CLIENT_IP_HEADER, "").strip()
    return forwarded or (request.client.host if request.client else "")


def ip_key(request: Request, settings: Settings) -> str:
    """Per-network counter key; the raw address is never stored."""
    return keyed_hash(settings.session_secret.get_secret_value(), "ip:" + raw_client_ip(request))


def public_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin != f"https://{settings.public_host}":
        raise PermissionDenied("Cross-site requests are not accepted")


def session_grant(request: Request, runtime: Runtime) -> Grant | None:
    s = runtime.settings
    grant_id = read_session(
        s.session_secret.get_secret_value(),
        request.cookies.get(COOKIE, ""),
        s.demo_session_days * 86400,
        int(time.time()),
    )
    return runtime.codes.get(grant_id) if grant_id else None


def get_caller(request: Request, runtime: RuntimeDep) -> Caller:
    s = runtime.settings
    if not s.public_mode:
        local_only(request)
        return Caller(grant=None)
    public_origin(request, s)
    grant = session_grant(request, runtime)
    if grant is None:
        raise AccessRequired("Enter an access code to use the live demo")
    return Caller(grant=grant, ip=ip_key(request, s))


CallerDep = Annotated[Caller, Depends(get_caller)]


async def execute(runtime: Runtime, state: RunState, ticket: str | None) -> None:
    """Run the pipeline, then settle the run's dollar reservation to its real cost."""
    try:
        await runtime.pipeline.run(state)
    finally:
        spent = state.budget.get("spent_usd")
        if ticket is not None and isinstance(spent, int | float):
            runtime.limits.settle(ticket, float(spent))


def examples(settings: Settings) -> list[dict[str, str]]:
    path = settings.examples_dir / "requests.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [i for i in items if isinstance(i, dict) and "title" in i and "request" in i]


def previews(run_dir: Path, state: RunState) -> dict[str, Any]:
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


def recorded_example(settings: Settings) -> tuple[Path, RunState]:
    """Select only a bundled, completed example; never consult the private run store."""
    root = settings.examples_dir / "runs"
    for folder in sorted(root.glob("*"), reverse=True):
        if not RUN_ID.fullmatch(folder.name) or not folder.is_dir():
            continue
        try:
            state = RunState.model_validate_json((folder / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if state.status == "completed" and state.id == folder.name:
            state.example = True
            state.files = [
                name for name in state.files if name in FILES and (folder / name).is_file()
            ]
            return folder, state
    raise NotFound("No recorded example is available")


def allow_readonly_demo(request: Request, settings: Settings) -> None:
    if settings.public_mode:
        public_origin(request, settings)
    else:
        local_only(request)


def create_app(
    settings: Settings | None = None,
    llm_factory: Callable[[Settings, httpx.AsyncClient], ChatModel] | None = None,
    sources_factory: Callable[[Settings, httpx.AsyncClient], dict[str, Source]] | None = None,
    captcha: Captcha | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configured = settings if settings is not None else Settings()
        async with httpx.AsyncClient(follow_redirects=True, trust_env=False) as http:
            llm = (llm_factory or LLMClient)(configured, http)
            make = sources_factory or build_sources
            runtime = Runtime(configured, http, llm, lambda: make(configured, http), captcha)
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
    async def root(runtime: RuntimeDep) -> Response:
        s = runtime.settings
        page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        site_key = s.turnstile_site_key if s.public_mode else ""
        page = page.replace("__DEMO_SITE_KEY__", html.escape(site_key, quote=True))
        return HTMLResponse(page, headers=ACCESS_HEADERS if s.public_mode else WEB_HEADERS)

    @application.get("/access", include_in_schema=False)
    async def access_page(request: Request, runtime: RuntimeDep) -> Response:
        s = runtime.settings
        if not s.public_mode or session_grant(request, runtime) is not None:
            return RedirectResponse("/", status_code=303, headers=WEB_HEADERS)
        page = (WEB_DIR / "access.html").read_text(encoding="utf-8")
        page = page.replace("__SITE_KEY__", html.escape(s.turnstile_site_key, quote=True))
        page = page.replace("__EXAMPLE_URL__", html.escape(s.public_example_url, quote=True))
        return HTMLResponse(page, headers=ACCESS_HEADERS)

    @application.post("/v1/access", include_in_schema=False)
    async def enter(body: AccessRequest, request: Request, runtime: RuntimeDep) -> JSONResponse:
        """Exchange an access code (plus a Turnstile token) for a signed session cookie."""
        s = runtime.settings
        if not s.public_mode:
            raise NotFound("Not found")
        if request.headers.get("origin") != f"https://{s.public_host}":
            raise PermissionDenied("Cross-site requests are not accepted")
        ip = ip_key(request, s)
        if runtime.limits.blocked(ip):
            raise DemoLimit("Too many failed attempts from this network today")
        if not await runtime.captcha(body.token, raw_client_ip(request)):
            runtime.limits.failed(ip)
            raise PermissionDenied("The anti-bot check failed; reload the page and try again")
        grant = runtime.codes.lookup(body.code)
        if grant is None:
            runtime.limits.failed(ip)
            raise PermissionDenied("Unknown or expired access code")
        # A failed switch must leave the current session and its downloads intact.
        # Regular sign-in still allows an exhausted code to open its history.
        if body.require_runs:
            usage = runtime.limits.usage(grant)
            if usage["runs_total"] >= grant.max_runs:
                raise DemoLimit("This code has no runs left. Try another code.")
            if usage["runs_today"] >= grant.runs_per_day:
                raise DemoLimit("This code has no runs left today. Try another code.")
        runtime.limits.seen(grant.id)
        response = JSONResponse({"label": grant.label})
        response.set_cookie(
            COOKIE,
            sign_session(s.session_secret.get_secret_value(), grant.id, int(time.time())),
            max_age=s.demo_session_days * 86400,
            path="/",
            secure=True,
            httponly=True,
            samesite="strict",
        )
        return response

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

    # Cloud Run's front end reserves paths ending in "z" (e.g. /healthz) and answers them
    # itself, so the web page uses /v1/health; /healthz stays for Docker and local use.
    @application.options("/v1/code-usage", include_in_schema=False)
    async def code_usage_preflight() -> Response:
        return Response(status_code=204, headers=USAGE_CORS_HEADERS)

    @application.get("/v1/code-usage", include_in_schema=False)
    async def code_usage(request: Request, runtime: RuntimeDep) -> JSONResponse:
        expected = runtime.settings.usage_read_token.get_secret_value()
        if not expected:
            raise NotFound("Not found")
        auth = request.headers.get("authorization", "").strip()
        provided = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        if not provided or not hmac.compare_digest(provided.encode(), expected.encode()):
            return JSONResponse(
                status_code=403,
                content={"error": {"code": "permission_denied", "message": "Forbidden"}},
                headers=USAGE_CORS_HEADERS,
            )
        return JSONResponse(
            {"updated_at": now(), "usage": runtime.limits.all_usage()},
            headers=USAGE_CORS_HEADERS,
        )

    @application.get("/v1/health")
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

    api = APIRouter(prefix="/v1", dependencies=[Depends(get_caller)])

    @api.get("/me")
    async def me(caller: CallerDep, runtime: RuntimeDep) -> dict[str, Any]:
        if caller.grant is None:
            return {"public": False}
        return {"public": True, **runtime.limits.usage(caller.grant)}

    @application.get("/v1/examples")
    async def list_examples(request: Request, runtime: RuntimeDep) -> list[dict[str, str]]:
        """Static prompt suggestions; opening them does not use the agents."""
        allow_readonly_demo(request, runtime.settings)
        return examples(runtime.settings)

    @application.get("/v1/example")
    async def example(request: Request, runtime: RuntimeDep) -> dict[str, Any]:
        allow_readonly_demo(request, runtime.settings)
        folder, state = recorded_example(runtime.settings)
        return {"state": state.model_dump(), "preview": previews(folder, state)}

    @application.get("/v1/example/files/{name}")
    async def example_file(name: str, request: Request, runtime: RuntimeDep) -> FileResponse:
        allow_readonly_demo(request, runtime.settings)
        if name not in FILES:
            raise NotFound("File not found")
        folder, state = recorded_example(runtime.settings)
        if name not in state.files:
            raise NotFound("File not found")
        return FileResponse(folder / name, media_type=FILES[name], filename=f"example-{name}")

    @api.post("/plan")
    async def plan(body: PlanRequest, runtime: RuntimeDep, caller: CallerDep) -> dict[str, Any]:
        if not runtime.settings.llm_configured:
            raise NotConfigured("Add GEMINI_API_KEY to .env and restart to use the AI agents")
        budget = Budget(runtime.settings.plan_budget_usd)
        ticket = None
        if caller.grant is not None:
            ticket = runtime.limits.admit("plan", caller.grant, caller.ip, budget.limit_usd)
        try:
            result = await make_plan(
                runtime.llm, runtime.settings, runtime.make_sources(), body.request, budget
            )
        finally:
            if ticket is not None:
                runtime.limits.settle(ticket, budget.spent_usd)
        return {
            "plan": result.model_dump(),
            "cost_usd": round(budget.spent_usd, 6),
            "model": runtime.settings.smart_model,
        }

    @api.post("/runs", status_code=202)
    async def start_run(body: RunRequest, runtime: RuntimeDep, caller: CallerDep) -> dict[str, str]:
        if not runtime.settings.llm_configured:
            raise NotConfigured("Add GEMINI_API_KEY to .env and restart to use the AI agents")
        if runtime.active_runs() >= MAX_ACTIVE_RUNS:
            raise AppError("Two runs are already in progress; wait for one to finish")
        checked = normalize_plan(body.plan, runtime.settings, runtime.make_sources())
        ticket = None
        if caller.grant is not None:
            ticket = runtime.limits.admit(
                "run", caller.grant, caller.ip, runtime.settings.run_budget_usd
            )
        try:
            state = runtime.store.create(checked, body.request)
            if caller.grant is not None:
                runtime.limits.own(state.id, caller.grant.id)
        except Exception:
            if ticket is not None:
                runtime.limits.settle(ticket, 0.0)
            raise
        task = asyncio.create_task(execute(runtime, state, ticket))
        runtime.tasks.add(task)
        task.add_done_callback(runtime.tasks.discard)
        return {"id": state.id}

    @api.get("/runs")
    async def list_runs(runtime: RuntimeDep, caller: CallerDep) -> list[dict[str, Any]]:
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
            if caller.can_see(runtime, s)
        ]

    @api.get("/runs/{run_id}")
    async def get_run(run_id: str, runtime: RuntimeDep, caller: CallerDep) -> dict[str, Any]:
        state = runtime.store.load(run_id)
        if not caller.can_see(runtime, state):
            raise NotFound("Run not found")
        return {
            "state": state.model_dump(),
            "preview": previews(runtime.store.directory(run_id), state),
        }

    @api.get("/runs/{run_id}/files/{name}")
    async def download(
        run_id: str, name: str, runtime: RuntimeDep, caller: CallerDep
    ) -> FileResponse:
        if not caller.can_see(runtime, runtime.store.load(run_id)):
            raise NotFound("Run not found")
        path = runtime.store.file(run_id, name)
        return FileResponse(path, media_type=FILES[name], filename=f"{run_id}-{name}")

    application.include_router(api)
    return application


app = create_app()
