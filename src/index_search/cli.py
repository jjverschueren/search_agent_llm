"""Command line: plan, run, web, doctor."""

import argparse
import asyncio
import json
import os
import sys
import threading
import webbrowser
from pathlib import Path

import httpx

from index_search import __version__
from index_search.agents import make_plan, normalize_plan
from index_search.config import Settings
from index_search.errors import AppError
from index_search.llm import Budget, LLMClient
from index_search.pipeline import Pipeline, RunStore
from index_search.schemas import Plan, RunState
from index_search.sources import Source, build_sources


def read_request(text: str | None, file: Path | None) -> str:
    if file is not None:
        return file.read_text(encoding="utf-8")
    if text:
        return text
    raise SystemExit("Give a request as text or with --file")


def print_plan(plan: Plan) -> None:
    print(f"\n{plan.title}  ({plan.start_year}-{plan.end_year}, {plan.frequency})")
    print(plan.summary)
    for v in plan.variables:
        mark = "+" if v.status == "active" else "?"
        print(
            f"  {mark} {v.slug:<34} {v.source or '-':<10} {','.join(v.geos):<20} {v.aggregation:<5} {v.label}"
        )
    print()


class ConsolePipeline(Pipeline):
    def _event(self, state: RunState, stage: str, message: str, level: str = "info") -> None:
        super()._event(state, stage, message, level)
        marker = {"info": " ", "warn": "!", "error": "x"}[level]
        print(f" {marker} [{stage}] {message}", flush=True)


async def plan_command(request: str) -> Plan:
    settings = Settings()
    async with httpx.AsyncClient(follow_redirects=True, trust_env=False) as http:
        budget = Budget(settings.plan_budget_usd)
        plan = await make_plan(
            LLMClient(settings, http), settings, build_sources(settings, http), request, budget
        )
    print(f"(parser cost ${budget.spent_usd:.4f})")
    return plan


async def run_command(request: str, plan: Plan) -> RunState:
    settings = Settings()
    async with httpx.AsyncClient(follow_redirects=True, trust_env=False) as http:

        def sources() -> dict[str, Source]:
            return build_sources(settings, http)

        plan = normalize_plan(plan, settings, sources())
        store = RunStore(settings)
        state = store.create(plan, request)
        pipeline = ConsolePipeline(settings, store, LLMClient(settings, http), sources)
        state = await pipeline.run(state)
    print(f"\nRun {state.status}: {store.directory(state.id)}")
    for name in state.files:
        print(f"  {name}")
    print(f"Model cost: ${state.budget.get('spent_usd', 0)}")
    return state


def doctor() -> int:
    settings = Settings()
    checks = {
        "llm_configured": settings.llm_configured,
        "provider": settings.model_provider,
        "smart_model": settings.smart_model,
        "fast_model": settings.fast_model,
        "fred_enabled": bool(settings.fred_api_key.get_secret_value()),
        "run_budget_usd": settings.run_budget_usd,
        "data_dir": str(settings.data_dir),
    }
    print(json.dumps(checks, indent=2))
    print("Local checks only; nothing was sent anywhere.")
    return 0 if settings.llm_configured else 1


def serve(port: int, open_browser: bool) -> None:
    import uvicorn

    url = f"http://127.0.0.1:{port}/"
    print(f"Index Search is running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    uvicorn.run("index_search.api:app", host="127.0.0.1", port=port, access_log=False)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="index-search", description="Plain-English data requests to a validated panel dataset"
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser(
        "plan", help="Parse a request into plan.json (review before running)"
    )
    plan_parser.add_argument("request", nargs="?")
    plan_parser.add_argument("--file", type=Path)
    plan_parser.add_argument("--out", type=Path)
    run_parser = commands.add_parser("run", help="Plan (or load a plan) and run the full pipeline")
    run_parser.add_argument("request", nargs="?")
    run_parser.add_argument("--file", type=Path)
    run_parser.add_argument("--plan", type=Path, help="Use a reviewed plan.json instead of parsing")
    run_parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation")
    web = commands.add_parser("web", help="Serve the web page on 127.0.0.1")
    web.add_argument("--port", type=int, default=8000)
    web.add_argument("--open", action="store_true")
    commands.add_parser("doctor", help="Check configuration without network calls")
    args = parser.parse_args()
    try:
        if args.command == "plan":
            plan = asyncio.run(plan_command(read_request(args.request, args.file)))
            print_plan(plan)
            if args.out:
                args.out.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
                print(f"Saved {args.out}")
        elif args.command == "run":
            request = read_request(args.request, args.file) if (args.request or args.file) else ""
            if args.plan:
                plan = Plan.model_validate_json(args.plan.read_text(encoding="utf-8"))
            else:
                plan = asyncio.run(plan_command(request))
            print_plan(plan)
            if (
                not args.yes
                and input("Run this plan? It calls the AI agents and spends credits [y/N] ").lower()
                != "y"
            ):
                raise SystemExit("Cancelled")
            state = asyncio.run(run_command(request, plan))
            raise SystemExit(0 if state.status == "completed" else 2)
        elif args.command == "web":
            os.environ.setdefault("PYTHONUTF8", "1")
            serve(args.port, args.open)
        elif args.command == "doctor":
            raise SystemExit(doctor())
    except AppError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
