"""Reproducible offline demo, explicit live mode, evaluation and local setup."""

import argparse
import asyncio
import json
import math
import secrets
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from dotenv import dotenv_values, set_key

from evidence_first import __version__
from evidence_first.agent import ResearchAgent
from evidence_first.config import Settings
from evidence_first.errors import AppError
from evidence_first.evaluation import evaluate
from evidence_first.llm import OpenRouterClient
from evidence_first.retrieval import DocumentIndex, ingest_pdf
from evidence_first.schemas import Principal, ResearchResponse
from evidence_first.tools import IndicatorStore, ToolRegistry

DEMO_QUESTION = "Compare Chile and Peru inflation in 2023"


def render(response: ResearchResponse) -> str:
    """Render quantities from validated contracts, not model prose."""
    lines = [
        "EVIDENCE FIRST",
        f"Mode: {response.mode} | Status: {response.status}",
        "",
        response.answer.text,
    ]
    if response.answer.numbers:
        lines.extend(["", "VALIDATED OBSERVATIONS"])
        for claim in response.answer.numbers:
            lines.append(
                f"  {claim.country} | {claim.year} | {claim.indicator}: {claim.value:.4f} {claim.unit}"
            )
    cited = set(response.answer.citations)
    if cited:
        lines.extend(["", "SOURCES"])
        for evidence in response.evidence:
            if evidence.id in cited:
                lines.extend([f"  [{evidence.id}] {evidence.title}", f"  {evidence.url}"])
                if evidence.source_type == "document":
                    lines.append(f"  {evidence.text}")
                if evidence.published_at:
                    lines.append(f"  Published / data vintage: {evidence.published_at}")
    lines.extend(["", "EXECUTION TRACE"])
    for event in response.trace:
        lines.append(f"  {event.stage:12} {event.duration_ms:9.2f} ms  {json.dumps(event.details)}")
    lines.extend(
        [
            "",
            f"Model: {response.model}",
            f"Cost: ${response.cost_usd:.6f} ({response.cost_kind}) | End-to-end: {response.elapsed_ms:.2f} ms",
        ]
    )
    return "\n".join(lines)


async def ask(question: str, *, live: bool) -> ResearchResponse:
    settings = Settings(app_mode="live" if live else "fixture")
    index = DocumentIndex(settings.corpus_path)
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as http:
        store = IndicatorStore(settings.indicators_path, settings.app_mode, http)
        try:
            registry = ToolRegistry(store, index.search)
            return await ResearchAgent(settings, registry, OpenRouterClient(settings, http)).run(
                question,
                Principal(user_id="local-cli"),
            )
        finally:
            store.close()


def init_auth(path: Path = Path(".env")) -> None:
    """Fill blank local bearer secrets without printing them or replacing API keys."""
    if not path.exists():
        path.write_text("# Private local credentials; never commit this file.\n", encoding="utf-8")
    configured = dotenv_values(path)
    for name in ("READER_TOKEN", "REVIEWER_TOKEN"):
        if not configured.get(name):
            set_key(str(path), name, secrets.token_urlsafe(32))
    print("Local app tokens are configured in .env (values not printed).")


def doctor() -> int:
    settings = Settings(app_mode="fixture")
    reader = settings.reader_token.get_secret_value()
    reviewer = settings.reviewer_token.get_secret_value()
    checks = {
        "corpus_exists": settings.corpus_path.is_file(),
        "indicator_snapshot_exists": settings.indicators_path.is_file(),
        "openrouter_key_configured": bool(settings.openrouter_api_key.get_secret_value()),
        "model_selected": bool(settings.openrouter_model),
        "local_auth_configured": bool(reader and reviewer and reader != reviewer),
    }
    print(json.dumps(checks, indent=2))
    print("Local checks only; no credentials or credit balance were sent anywhere.")
    return 0 if checks["corpus_exists"] and checks["indicator_snapshot_exists"] else 1


def benchmark(runs: int) -> dict[str, Any]:
    if not 2 <= runs <= 100:
        raise ValueError("Choose between 2 and 100 fixture benchmark runs")
    responses = [asyncio.run(ask(DEMO_QUESTION, live=False)) for _ in range(runs)]
    timings = sorted(result.elapsed_ms for result in responses)
    return {
        "kind": "offline_fixture_end_to_end",
        "run_at": datetime.now(UTC).isoformat(),
        "model": "fixture/no-model",
        "runs": runs,
        "completed": sum(result.status == "completed" for result in responses),
        "p50_ms": statistics.median(timings),
        "p95_ms": timings[max(0, math.ceil(0.95 * runs) - 1)],
        "cost_usd": 0,
        "caveat": "No live model/network. Latency excludes setup and is NOT live AI performance.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evidence-first macro research assistant")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Offline deterministic example; never spends credits")
    demo.add_argument("--question", default=DEMO_QUESTION)
    demo.add_argument("--json", action="store_true")
    query = commands.add_parser(
        "ask", help="Research a question; --live explicitly permits paid calls"
    )
    query.add_argument("question")
    query.add_argument("--live", action="store_true")
    query.add_argument("--json", action="store_true")
    evaluation = commands.add_parser(
        "eval", help="Evaluate retrieval; defaults to development split"
    )
    evaluation.add_argument("--split", choices=["dev", "frozen"], default="dev")
    evaluation.add_argument("--mode", choices=["bm25", "overlap"], default="bm25")
    evaluation.add_argument("--output", type=Path)
    bench = commands.add_parser("benchmark", help="Offline timing only; no live quality claims")
    bench.add_argument("--runs", type=int, default=30)
    commands.add_parser(
        "init-auth", help="Fill blank local app tokens in .env without printing them"
    )
    commands.add_parser("doctor", help="Check configuration without making network calls")
    ingest = commands.add_parser("ingest", help="Chunk a local text PDF with provenance")
    ingest.add_argument("pdf", type=Path)
    ingest.add_argument("--source-url", required=True)
    ingest.add_argument("--title", required=True)
    ingest.add_argument("--published-at", required=True)
    ingest.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command in {"demo", "ask"}:
            result = asyncio.run(ask(args.question, live=args.command == "ask" and args.live))
            print(result.model_dump_json(indent=2) if args.json else render(result))
            if result.status not in {"completed", "refused"}:
                raise SystemExit(2)
        elif args.command == "eval":
            settings = Settings(app_mode="fixture")
            report = evaluate(
                DocumentIndex(settings.corpus_path),
                Path(f"evals/datasets/{args.split}.jsonl"),
                args.mode,
            )
            output = json.dumps(report, indent=2, ensure_ascii=False)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                with args.output.open("x", encoding="utf-8") as handle:
                    handle.write(output + "\n")
            print(output)
        elif args.command == "benchmark":
            print(json.dumps(benchmark(args.runs), indent=2))
        elif args.command == "init-auth":
            init_auth()
        elif args.command == "doctor":
            raise SystemExit(doctor())
        elif args.command == "ingest":
            count = ingest_pdf(
                args.pdf, args.source_url, args.title, args.published_at, args.output
            )
            print(f"Wrote {count} provenance-preserving chunks. Set CORPUS_PATH to {args.output}.")
    except AppError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        raise SystemExit(2) from None
    except (ValueError, OSError) as exc:
        # Pydantic validation messages can echo secrets, so never print their repr.
        print(
            f"Configuration or file error ({type(exc).__name__}). Check .env and paths; existing output files are never overwritten.",
            file=sys.stderr,
        )
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
