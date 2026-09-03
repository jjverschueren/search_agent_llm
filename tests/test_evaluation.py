import json
from pathlib import Path

import pytest

from evidence_first.evaluation import evaluate
from evidence_first.retrieval import DocumentIndex

ROOT = Path(__file__).resolve().parents[1]


def read_cases(name: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in (ROOT / "evals/datasets" / name).read_text().splitlines()]


def test_checked_in_splits_are_disjoint_and_labeled_honestly() -> None:
    dev, frozen = read_cases("dev.jsonl"), read_cases("frozen.jsonl")
    assert len(dev) + len(frozen) >= 40
    assert {row["id"] for row in dev}.isdisjoint(row["id"] for row in frozen)
    assert {row["query"] for row in dev}.isdisjoint(row["query"] for row in frozen)
    assert all(row["split"] == "dev" for row in dev)
    assert all(row["split"] == "frozen" for row in frozen)
    assert all(row["authorship"] == "AI-authored; not human-reviewed" for row in dev + frozen)


def test_report_denominators_and_no_paid_calls() -> None:
    index = DocumentIndex(ROOT / "data/corpus.jsonl")
    report = evaluate(index, ROOT / "evals/datasets/dev.jsonl")
    assert report["evaluation_kind"] == "offline_retrieval_only"
    assert report["cases"] == 24
    assert report["answerable_cases"] == 20
    assert report["refusal_cases"] == 4
    assert 0 <= report["hit_at_5"] <= 1
    assert 0 <= report["mrr_at_5"] <= 1
    assert len(report["dataset_sha256"]) == 64
    assert report["by_category"]["out_of_scope"]["hit_at_5"] is None


def test_labels_do_not_leak_into_ranking(tmp_path: Path) -> None:
    index = DocumentIndex(ROOT / "data/corpus.jsonl")
    first_case = {
        "id": "case",
        "split": "dev",
        "category": "definition",
        "query": "consumer inflation basket",
        "relevant_ids": ["wb-cpi-definition"],
        "should_refuse": False,
        "authorship": "AI-authored; not human-reviewed",
    }
    first, second = tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    first.write_text(json.dumps(first_case), encoding="utf-8")
    second.write_text(
        json.dumps({**first_case, "relevant_ids": ["wb-api-country-metadata"]}), encoding="utf-8"
    )
    result_one, result_two = evaluate(index, first), evaluate(index, second)
    assert (
        result_one["cases_detail"][0]["retrieved_ids"]
        == result_two["cases_detail"][0]["retrieved_ids"]
    )
    assert result_one["dataset_sha256"] != result_two["dataset_sha256"]


def test_missing_corpus_label_is_an_error(tmp_path: Path) -> None:
    case = read_cases("dev.jsonl")[0]
    case["relevant_ids"] = ["does-not-exist"]
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps(case), encoding="utf-8")
    with pytest.raises(ValueError, match="missing corpus IDs"):
        evaluate(DocumentIndex(ROOT / "data/corpus.jsonl"), path)
