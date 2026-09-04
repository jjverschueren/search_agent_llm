"""Offline retrieval evaluation. No model calls, answer grading, or paid usage."""

import hashlib
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from evidence_first.retrieval import DocumentIndex
from evidence_first.schemas import StrictModel


class RetrievalCase(StrictModel):
    id: str
    split: Literal["dev", "frozen"]
    category: str
    query: str = Field(min_length=1)
    relevant_ids: list[str]
    should_refuse: bool
    authorship: str

    @model_validator(mode="after")
    def consistent_labels(self) -> "RetrievalCase":
        if self.should_refuse != (len(self.relevant_ids) == 0):
            raise ValueError(
                "Refusal cases must have no relevant IDs; answerable cases need labels"
            )
        return self


def _metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    answerable = [row for row in rows if not row["should_refuse"]]
    refusal = [row for row in rows if row["should_refuse"]]
    return {
        "cases": len(rows),
        "answerable_cases": len(answerable),
        "refusal_cases": len(refusal),
        "hit_at_5": sum(row["hit"] for row in answerable) / len(answerable) if answerable else None,
        "mrr_at_5": sum(row["reciprocal_rank"] for row in answerable) / len(answerable)
        if answerable
        else None,
        "refusal_accuracy": sum(row["refused"] for row in refusal) / len(refusal)
        if refusal
        else None,
        "answerability_accuracy": sum(row["refused"] == row["should_refuse"] for row in rows)
        / len(rows)
        if rows
        else None,
        "false_refusals": sum(row["refused"] for row in answerable),
        "false_acceptances": sum(not row["refused"] for row in refusal),
    }


def evaluate(index: DocumentIndex, path: Path, mode: str = "bm25") -> dict[str, Any]:
    """Evaluate a fixed split, reporting results and hashes for reproducibility."""
    if not path.is_file():
        raise FileNotFoundError(f"Evaluation dataset not found: {path}")
    raw_data = path.read_bytes()
    cases = [
        RetrievalCase.model_validate_json(line)
        for line in raw_data.decode("utf-8").splitlines()
        if line.strip()
    ]
    if not cases:
        raise ValueError("Evaluation dataset is empty")
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("Duplicate case IDs in evaluation dataset")
    if len({case.split for case in cases}) != 1:
        raise ValueError("Evaluate dev and frozen splits separately")
    available_ids = {document.id for document in index.documents}
    for case in cases:
        if missing := set(case.relevant_ids) - available_ids:
            raise ValueError(f"Case {case.id} references missing corpus IDs: {sorted(missing)}")
    rows: list[dict[str, Any]] = []
    elapsed_ms = 0.0
    for case in cases:
        started = time.perf_counter()
        results = index.search(case.query, k=5, mode=mode)
        elapsed_ms += (time.perf_counter() - started) * 1000
        result_ids = [document.id for document in results]
        first_rank = next(
            (
                rank
                for rank, evidence_id in enumerate(result_ids, 1)
                if evidence_id in case.relevant_ids
            ),
            None,
        )
        rows.append(
            {
                "id": case.id,
                "category": case.category,
                "query": case.query,
                "relevant_ids": case.relevant_ids,
                "retrieved_ids": result_ids,
                "should_refuse": case.should_refuse,
                "refused": not result_ids,
                "hit": first_rank is not None,
                "reciprocal_rank": 1 / first_rank if first_rank else 0.0,
            }
        )
    return {
        "evaluation_kind": "offline_retrieval_only",
        "mode": mode,
        "split": cases[0].split,
        "dataset_sha256": hashlib.sha256(raw_data).hexdigest(),
        "corpus_sha256": hashlib.sha256(index.path.read_bytes()).hexdigest(),
        "corpus_documents": len(index.documents),
        **_metrics(rows),
        "elapsed_retrieval_ms": round(elapsed_ms, 3),
        "mean_retrieval_ms": round(elapsed_ms / len(rows), 3),
        "by_category": {
            category: _metrics([row for row in rows if row["category"] == category])
            for category in sorted({case.category for case in cases})
        },
        "caveats": [
            "AI-authored questions and labels; not human-reviewed or an independent test set.",
            "Small synthetic corpus and obvious off-topic negatives inflate apparent performance.",
            "Frozen means a checked-in split, not an unseen test for the authoring model.",
            "Retrieval only: no evidence of live LLM faithfulness, numerical accuracy, or agent quality.",
            "Latency excludes loading, network, PDF extraction, and model generation.",
            "Lexical refusal is not a calibrated answerability or semantic relevance assessment.",
        ],
        "cases_detail": rows,
    }
