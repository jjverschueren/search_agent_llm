"""Orchestrator: a fixed DAG enforced in code, with AI agents inside some stages.

    plan.json (reviewed) -> scout agents (parallel) -> download -> QA identity (agent)
    -> QA spot re-download -> QA anomaly screen -> panel formatter -> report agent

Every stage writes to the run folder; run.json is the single source of truth
that the web page polls. A variable that fails QA is excluded from the panel,
with the reason recorded, rather than silently kept or silently dropped.
"""

import asyncio
import csv
import hashlib
import json
import random
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from index_search import agents, checks
from index_search.config import Settings
from index_search.errors import AppError, BudgetExceeded, NotFound
from index_search.llm import Budget, ChatModel
from index_search.panel import build_panel, frequency_of, write_csv, write_xlsx
from index_search.schemas import (
    Event,
    Observation,
    Plan,
    RunState,
    Stage,
    VariableState,
)
from index_search.sources.base import Source

STAGES = [
    ("scout", "Scout agents select series", "agent"),
    ("download", "Download from sources", "script"),
    ("qa_identity", "QA A: identity check", "agent"),
    ("qa_refetch", "QA B: spot re-download", "script"),
    ("qa_anomaly", "QA C: anomaly screen", "script"),
    ("format", "Build panel and spreadsheet", "script"),
    ("report", "Report agent", "agent"),
]
RUN_ID = re.compile(r"^[a-z0-9][a-z0-9-]{6,80}$")
FILES = {
    "panel.xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "panel.csv": "text/csv",
    "dictionary.csv": "text/csv",
    "raw_long.csv": "text/csv",
    "plan.json": "application/json",
    "qa_report.json": "application/json",
    "report.md": "text/markdown",
}
REFETCH_TOLERANCE = 1e-6


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class RunStore:
    """Run folders on disk: var/runs/<id>/ for new runs, examples/runs/<id>/ read-only."""

    def __init__(self, settings: Settings) -> None:
        self.root = settings.runs_dir
        self.examples = settings.examples_dir / "runs"

    def create(self, plan: Plan, request: str) -> RunState:
        words = re.sub(r"[^a-z0-9]+", "-", plan.title.lower()).strip("-")[:32].strip("-") or "run"
        run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{words}-{secrets.token_hex(2)}"
        state = RunState(
            id=run_id,
            title=plan.title,
            request=request,
            created_at=now(),
            plan=plan,
            stages=[Stage(name=n, label=label, kind=kind) for n, label, kind in STAGES],  # type: ignore[arg-type]
            variables=[
                VariableState(
                    slug=v.slug,
                    label=v.label,
                    source=v.source,
                    geos=v.geos,
                    status="planned" if v.status == "active" else "unresolved",
                    message="" if v.status == "active" else v.notes,
                )
                for v in plan.variables
            ],
        )
        self.directory(run_id, create=True)
        self.save(state)
        return state

    def directory(self, run_id: str, create: bool = False) -> Path:
        if not RUN_ID.fullmatch(run_id):
            raise NotFound("Run not found")
        for base in (self.root, self.examples):
            path = base / run_id
            if path.is_dir():
                return path
        if create:
            path = self.root / run_id
            (path / "raw").mkdir(parents=True, exist_ok=True)
            return path
        raise NotFound("Run not found")

    def save(self, state: RunState) -> None:
        path = self.directory(state.id) / "run.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(state.model_dump_json(indent=1), encoding="utf-8")
        temporary.replace(path)

    def load(self, run_id: str) -> RunState:
        path = self.directory(run_id) / "run.json"
        state = RunState.model_validate_json(path.read_text(encoding="utf-8"))
        if path.parent.parent == self.examples:
            state.example = True
        return state

    def list(self) -> list[RunState]:
        states = []
        for base in (self.root, self.examples):
            if not base.is_dir():
                continue
            for path in base.iterdir():
                if (path / "run.json").is_file() and RUN_ID.fullmatch(path.name):
                    try:
                        states.append(self.load(path.name))
                    except (OSError, ValueError):
                        continue
        return sorted(states, key=lambda s: s.created_at, reverse=True)

    def file(self, run_id: str, name: str) -> Path:
        if name not in FILES:
            raise NotFound("File not found")
        path = self.directory(run_id) / name
        if not path.is_file():
            raise NotFound("File not found")
        return path

    def raw_path(self, run_id: str, slug: str) -> Path:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", slug):
            raise NotFound("File not found")
        return self.directory(run_id) / "raw" / f"{slug}.csv"


def read_csv(path: Path, limit: int | None = None) -> tuple[list[str], list[list[str]]]:
    if not path.is_file():
        return [], []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        rows = []
        for row in reader:
            rows.append(row)
            if limit is not None and len(rows) >= limit:
                break
    return header, rows


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        store: RunStore,
        llm: ChatModel,
        sources: Callable[[], dict[str, Source]],
    ) -> None:
        self.settings = settings
        self.store = store
        self.llm = llm
        self.make_sources = sources

    # ---- bookkeeping -------------------------------------------------------

    def _event(self, state: RunState, stage: str, message: str, level: str = "info") -> None:
        state.events.append(Event(at=now(), stage=stage, level=level, message=message))  # type: ignore[arg-type]
        state.events = state.events[-400:]
        self.store.save(state)

    def _stage(self, state: RunState, name: str, status: str, detail: str = "") -> None:
        stage = next(s for s in state.stages if s.name == name)
        stage.status = status  # type: ignore[assignment]
        if detail:
            stage.detail = detail
        if status == "running":
            stage.started_at = now()
        elif status in ("done", "failed", "skipped"):
            stage.finished_at = now()
        self.store.save(state)

    def _var(self, state: RunState, slug: str) -> VariableState:
        return next(v for v in state.variables if v.slug == slug)

    # ---- run ---------------------------------------------------------------

    async def run(self, state: RunState) -> RunState:
        budget = Budget(self.settings.run_budget_usd)
        sources = self.make_sources()
        data: dict[str, list[Observation]] = {}
        state.status = "running"
        self._event(
            state,
            "run",
            f"Run started: {len(state.plan.variables)} variables, budget ${budget.limit_usd:.2f}",
        )
        try:
            async with asyncio.timeout(self.settings.run_timeout_s):
                await self._scout(state, sources, budget)
                await self._download(state, sources, data)
                await self._identity(state, budget, data)
                await self._refetch(state, sources, data)
                self._anomalies(state, data)
                self._format(state, data)
                await self._report(state, budget, data)
            state.status = "completed"
            self._event(state, "run", "Run completed")
        except TimeoutError:
            state.status = "failed"
            state.error = "The run exceeded its time limit"
            self._event(state, "run", state.error, "error")
        except Exception as exc:  # keep the run inspectable whatever failed
            state.status = "failed"
            state.error = getattr(exc, "message", None) or f"{type(exc).__name__}"
            self._event(state, "run", f"Run failed: {state.error}", "error")
        finally:
            for stage in state.stages:
                if stage.status == "running":
                    stage.status = "failed"
            state.budget = budget.summary()
            state.finished_at = now()
            self.store.save(state)
        return state

    async def _scout(self, state: RunState, sources: dict[str, Source], budget: Budget) -> None:
        self._stage(state, "scout", "running")
        active = [v for v in state.plan.variables if v.status == "active" and v.source]
        semaphore = asyncio.Semaphore(self.settings.parallel_scouts)

        async def one(variable: Any) -> None:
            source = sources[variable.source]
            record = self._var(state, variable.slug)
            async with semaphore:
                record.status = "scouting"
                self._event(state, "scout", f"{variable.slug}: {source.label} scout started")

                async def emit(message: str) -> None:
                    self._event(state, "scout", f"{variable.slug}: {message}")

                try:
                    selection, searched = await agents.scout(
                        self.llm, self.settings, budget, source, variable, state.plan, emit
                    )
                except BudgetExceeded:
                    record.status, record.message = (
                        "unresolved",
                        "Run budget exhausted before this scout finished",
                    )
                    self._event(state, "scout", f"{variable.slug}: budget exhausted", "warn")
                    return
                except AppError as exc:
                    record.status, record.message = "unresolved", exc.message
                    self._event(state, "scout", f"{variable.slug}: {exc.message}", "warn")
                    return
            record.searched = searched
            record.selection = selection
            if selection.status == "found":
                record.status = "selected"
                record.message = selection.reason
                self._event(
                    state,
                    "scout",
                    f"{variable.slug}: selected {selection.code} ({selection.title})",
                )
            else:
                record.status, record.message = "unresolved", selection.reason
                self._event(
                    state, "scout", f"{variable.slug}: unresolved: {selection.reason}", "warn"
                )

        await asyncio.gather(*(one(v) for v in active))
        found = sum(v.status == "selected" for v in state.variables)
        self._stage(
            state,
            "scout",
            "done",
            f"{found} of {len(state.variables)} variables matched to a series",
        )

    async def _download(
        self, state: RunState, sources: dict[str, Source], data: dict[str, list[Observation]]
    ) -> None:
        self._stage(state, "download", "running")
        run_dir = self.store.directory(state.id)

        async def one(record: VariableState) -> None:
            assert record.selection is not None and record.source is not None
            source = sources[record.source]
            years = state.plan.end_year - state.plan.start_year + 1
            pace = f" (one request per year, ~{years * 2}s)" if record.source == "comtrade" else ""
            self._event(
                state,
                "download",
                f"{record.slug}: downloading {record.selection.code} from {source.label}{pace}",
            )
            try:
                rows = await source.fetch(
                    record.selection, record.geos, state.plan.start_year, state.plan.end_year
                )
            except AppError as exc:
                record.status, record.message = "failed", exc.message
                self._event(state, "download", f"{record.slug}: {exc.message}", "error")
                return
            if not rows:
                record.status, record.message = (
                    "failed",
                    "The source returned no observations for this window",
                )
                self._event(state, "download", f"{record.slug}: no observations", "warn")
                return
            data[record.slug] = rows
            record.rows = len(rows)
            record.geos_found = sorted({o.geo for o in rows})
            record.native_frequency = frequency_of(rows[0].period)
            record.status = "downloaded"
            with (run_dir / "raw" / f"{record.slug}.csv").open(
                "w", newline="", encoding="utf-8"
            ) as handle:
                writer = csv.writer(handle)
                writer.writerow(["period", "geo", "value", "unit", "source", "code"])
                for o in rows:
                    writer.writerow(
                        [o.period, o.geo, o.value, o.unit, record.source, record.selection.code]
                    )
            self._event(
                state,
                "download",
                f"{record.slug}: {len(rows)} rows, {', '.join(record.geos_found)} ({record.native_frequency})",
            )

        selected = [v for v in state.variables if v.status == "selected"]
        await asyncio.gather(*(one(v) for v in selected))
        ok = sum(v.status == "downloaded" for v in state.variables)
        self._stage(
            state,
            "download",
            "done",
            f"{ok} series downloaded, {sum(v.rows for v in state.variables)} rows",
        )

    async def _identity(
        self, state: RunState, budget: Budget, data: dict[str, list[Observation]]
    ) -> None:
        records = [v for v in state.variables if v.status == "downloaded"]
        if not records:
            self._stage(state, "qa_identity", "skipped", "nothing downloaded")
            return
        self._stage(state, "qa_identity", "running")
        plan_vars = {v.slug: v for v in state.plan.variables}
        items = []
        for record in records:
            assert record.selection is not None
            requested = plan_vars[record.slug]
            samples = []
            for geo in record.geos_found[:3]:
                series = [o for o in data[record.slug] if o.geo == geo]
                samples.append(
                    {
                        "geo": geo,
                        "first": [series[0].period, series[0].value],
                        "last": [series[-1].period, series[-1].value],
                    }
                )
            items.append(
                {
                    "slug": record.slug,
                    "requested": {
                        "label": requested.label,
                        "description": requested.description,
                        "unit_hint": requested.unit_hint,
                    },
                    "downloaded": {
                        "source": record.source,
                        "code": record.selection.code,
                        "title": record.selection.title,
                        "unit": record.selection.unit,
                        "filters": {o.name: o.value for o in record.selection.options},
                        "samples": samples,
                    },
                }
            )
        try:
            report = await agents.judge_identity(self.llm, self.settings, budget, items)
        except AppError as exc:
            self._stage(state, "qa_identity", "failed", exc.message)
            self._event(state, "qa_identity", f"Identity check unavailable: {exc.message}", "warn")
            return
        verdicts = {v.slug: v for v in report.verdicts}
        for record in records:
            verdict = verdicts.get(record.slug)
            record.qa.identity = verdict.verdict if verdict else "partial"
            record.qa.identity_reason = (
                verdict.reason if verdict else "The judge returned no verdict"
            )
            level = {"match": "info", "partial": "warn", "mismatch": "error"}[record.qa.identity]
            self._event(
                state,
                "qa_identity",
                f"{record.slug}: {record.qa.identity}: {record.qa.identity_reason}",
                level,
            )
        counts = {
            k: sum(r.qa.identity == k for r in records) for k in ("match", "partial", "mismatch")
        }
        self._stage(
            state,
            "qa_identity",
            "done",
            f"{counts['match']} match, {counts['partial']} partial, {counts['mismatch']} mismatch",
        )

    async def _refetch(
        self, state: RunState, sources: dict[str, Source], data: dict[str, list[Observation]]
    ) -> None:
        records = [v for v in state.variables if v.status == "downloaded"]
        if not records:
            self._stage(state, "qa_refetch", "skipped", "nothing downloaded")
            return
        self._stage(state, "qa_refetch", "running")

        async def one(record: VariableState) -> None:
            assert record.selection is not None and record.source is not None
            seed = int(hashlib.sha256(f"{state.id}:{record.slug}".encode()).hexdigest()[:12], 16)
            stored = data[record.slug]
            count = 1 if record.source == "comtrade" else 3
            picks = random.Random(seed).sample(stored, min(count, len(stored)))
            details = []
            try:
                for pick in picks:
                    fresh = await sources[record.source].point(
                        record.selection, pick.geo, pick.period
                    )
                    same = fresh is not None and abs(fresh - pick.value) <= REFETCH_TOLERANCE * max(
                        1.0, abs(pick.value)
                    )
                    details.append(
                        f"{pick.geo} {pick.period}: stored {pick.value:g}, refetched {fresh if fresh is None else f'{fresh:g}'}"
                    )
                    if not same:
                        record.qa.refetch = "fail"
            except AppError as exc:
                record.qa.refetch_detail = f"Re-download unavailable: {exc.message}"
                self._event(
                    state, "qa_refetch", f"{record.slug}: {record.qa.refetch_detail}", "warn"
                )
                return
            if record.qa.refetch != "fail":
                record.qa.refetch = "pass"
            record.qa.refetch_detail = "; ".join(details)
            level = "info" if record.qa.refetch == "pass" else "error"
            self._event(
                state,
                "qa_refetch",
                f"{record.slug}: {record.qa.refetch} ({record.qa.refetch_detail})",
                level,
            )

        await asyncio.gather(*(one(r) for r in records))
        passed = sum(r.qa.refetch == "pass" for r in records)
        self._stage(
            state,
            "qa_refetch",
            "done",
            f"{passed} of {len(records)} series re-downloaded identically",
        )

    def _anomalies(self, state: RunState, data: dict[str, list[Observation]]) -> None:
        records = [v for v in state.variables if v.status == "downloaded"]
        self._stage(state, "qa_anomaly", "running")
        total = 0
        for record in records:
            record.qa.anomalies = checks.screen(
                data[record.slug], record.geos, state.plan.start_year, state.plan.end_year
            )
            total += len(record.qa.anomalies)
            if record.qa.anomalies:
                self._event(
                    state,
                    "qa_anomaly",
                    f"{record.slug}: {len(record.qa.anomalies)} flag(s): {record.qa.anomalies[0]}",
                    "warn",
                )
        # Acceptance: identity mismatch or a failed re-download excludes the series.
        for record in records:
            if record.qa.identity == "mismatch":
                record.status, record.message = (
                    "rejected",
                    f"Identity mismatch: {record.qa.identity_reason}",
                )
            elif record.qa.refetch == "fail":
                record.status, record.message = (
                    "rejected",
                    "Re-downloaded values differ from stored values",
                )
            else:
                record.status = "accepted"
        self._stage(
            state,
            "qa_anomaly",
            "done",
            f"{total} flag(s) for review; {sum(r.status == 'accepted' for r in records)} series accepted",
        )

    def _format(self, state: RunState, data: dict[str, list[Observation]]) -> None:
        self._stage(state, "format", "running")
        run_dir = self.store.directory(state.id)
        plan_vars = {v.slug: v for v in state.plan.variables}
        accepted = [r for r in state.variables if r.status == "accepted"]
        specs: list[dict[str, Any]] = [
            {
                "slug": r.slug,
                "label": r.label,
                "aggregation": plan_vars[r.slug].aggregation,
                "source": r.source,
                "code": r.selection.code if r.selection else "",
                "qa": f"identity={r.qa.identity}; refetch={r.qa.refetch}; flags={len(r.qa.anomalies)}",
            }
            for r in accepted
        ]
        header, rows, dictionary = build_panel(
            specs, data, state.plan.start_year, state.plan.end_year, state.plan.frequency
        )
        write_csv(run_dir / "panel.csv", header, rows)
        dict_header = list(dictionary[0]) if dictionary else ["column"]
        dict_rows = [[d[k] for k in dict_header] for d in dictionary]
        write_csv(run_dir / "dictionary.csv", dict_header, dict_rows)
        long_header = ["variable", "period", "geo", "value", "unit", "source", "code"]
        long_rows = [
            [s["slug"], o.period, o.geo, o.value, o.unit, s["source"], s["code"]]
            for s in specs
            for o in data[s["slug"]]
        ]
        write_csv(run_dir / "raw_long.csv", long_header, long_rows)
        qa_header = [
            "variable",
            "label",
            "source",
            "code",
            "status",
            "identity",
            "identity_reason",
            "refetch",
            "refetch_detail",
            "anomalies",
            "message",
        ]
        qa_rows = [
            [
                r.slug,
                r.label,
                r.source or "",
                r.selection.code if r.selection else "",
                r.status,
                r.qa.identity,
                r.qa.identity_reason,
                r.qa.refetch,
                r.qa.refetch_detail,
                " | ".join(r.qa.anomalies),
                r.message,
            ]
            for r in state.variables
        ]
        plan_header = [
            "slug",
            "label",
            "source",
            "geos",
            "aggregation",
            "status",
            "search_hint",
            "notes",
        ]
        plan_rows = [
            [
                v.slug,
                v.label,
                v.source or "",
                ", ".join(v.geos),
                v.aggregation,
                v.status,
                v.search_hint,
                v.notes,
            ]
            for v in state.plan.variables
        ]
        write_xlsx(
            run_dir / "panel.xlsx",
            [
                ("panel", header, rows),
                ("dictionary", dict_header, dict_rows),
                ("qa", qa_header, qa_rows),
                ("raw_long", long_header, long_rows),
                ("plan", plan_header, plan_rows),
            ],
        )
        (run_dir / "plan.json").write_text(state.plan.model_dump_json(indent=2), encoding="utf-8")
        (run_dir / "qa_report.json").write_text(
            json.dumps([dict(zip(qa_header, row, strict=True)) for row in qa_rows], indent=2),
            encoding="utf-8",
        )
        state.files = [name for name in FILES if (run_dir / name).is_file()]
        self._stage(
            state,
            "format",
            "done",
            f"{len(rows)} periods x {len(header) - 1} columns ({state.plan.frequency})",
        )
        self._event(state, "format", f"Panel ready: {len(rows)} rows x {len(header) - 1} columns")

    async def _report(
        self, state: RunState, budget: Budget, data: dict[str, list[Observation]]
    ) -> None:
        self._stage(state, "report", "running")
        run_dir = self.store.directory(state.id)
        _, dictionary = read_csv(run_dir / "dictionary.csv")
        facts = {
            "title": state.plan.title,
            "request": state.request,
            "window": f"{state.plan.start_year}-{state.plan.end_year}",
            "frequency": state.plan.frequency,
            "variables": [
                {
                    "slug": r.slug,
                    "label": r.label,
                    "status": r.status,
                    "source": r.source,
                    "series": r.selection.title if r.selection else None,
                    "code": r.selection.code if r.selection else None,
                    "geos_found": r.geos_found,
                    "missing_geos": sorted(set(r.geos) - set(r.geos_found)) if r.rows else r.geos,
                    "identity": r.qa.identity,
                    "identity_reason": r.qa.identity_reason,
                    "refetch": r.qa.refetch,
                    "anomaly_flags": r.qa.anomalies[:5],
                    "message": r.message,
                }
                for r in state.variables
            ],
            "coverage": [{"column": row[0], "coverage_pct": row[8]} for row in dictionary],
        }
        draft = None
        try:
            draft = await agents.write_report(self.llm, self.settings, budget, facts)
            self._stage(state, "report", "done", "report written")
        except AppError as exc:
            self._stage(state, "report", "failed", exc.message)
            self._event(
                state,
                "report",
                f"Report agent unavailable ({exc.message}); writing the factual report only",
                "warn",
            )
        (run_dir / "report.md").write_text(render_report(state, draft, budget), encoding="utf-8")
        if "report.md" not in state.files:
            state.files.append("report.md")


def render_report(state: RunState, draft: Any, budget: Budget) -> str:
    lines = [f"# {state.plan.title}", ""]
    if draft is not None:
        lines += [f"**{draft.headline}**", "", draft.summary, ""]
    lines += [
        "## Request",
        "",
        f"> {state.request.strip()}" if state.request.strip() else "> (plan provided directly)",
        "",
        f"Window {state.plan.start_year}-{state.plan.end_year}, {state.plan.frequency} panel.",
        "",
        "## Variables",
        "",
        "| Variable | Source | Series | Status | Identity | Re-download | Flags |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in state.variables:
        series = (
            f"`{r.selection.code}` {r.selection.title}" if r.selection and r.selection.code else "-"
        )
        lines.append(
            f"| {r.label} | {r.source or '-'} | {series} | {r.status} | {r.qa.identity} | {r.qa.refetch} | {len(r.qa.anomalies)} |"
        )
    if draft is not None:
        for heading, items in (
            ("Findings", draft.findings),
            ("Caveats", draft.caveats),
            ("Next steps", draft.next_steps),
        ):
            if items:
                lines += ["", f"## {heading}", "", *[f"- {item}" for item in items]]
    issues = [r for r in state.variables if r.status in ("rejected", "unresolved", "failed")]
    if issues:
        lines += ["", "## Not in the panel", ""]
        lines += [f"- **{r.label}** ({r.status}): {r.message}" for r in issues]
    lines += [
        "",
        "## Method",
        "",
        "A request parser agent turned the request into plan.json. One scout agent per variable "
        "searched its source's catalog and selected a series; selections were rejected unless every "
        "code and filter came from a real catalog result. Values were downloaded by deterministic "
        "code, never by the model. QA: (A) an AI identity check of each series against the request, "
        "(B) independent re-download of sample points, (C) a statistical anomaly screen. Series "
        "failing A or B were excluded. The panel was resampled with explicit aggregation rules "
        "(see the dictionary sheet).",
        "",
        f"Model usage: {budget.calls} calls, ${budget.spent_usd:.4f}"
        + (" (estimated)" if budget.estimated else ""),
        "",
    ]
    return "\n".join(lines)
