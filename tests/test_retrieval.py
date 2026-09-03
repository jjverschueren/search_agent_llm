import json
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from evidence_first.retrieval import DocumentIndex, ingest_pdf
from evidence_first.schemas import Evidence


def write_corpus(path: Path, rows: list[Evidence]) -> Path:
    path.write_text("\n".join(row.model_dump_json() for row in rows) + "\n", encoding="utf-8")
    return path


def document(evidence_id: str, text: str, **kwargs: object) -> Evidence:
    return Evidence.model_validate(
        {
            "id": evidence_id,
            "title": "A reference",
            "url": "https://example.org/reference",
            "text": text,
            "source_type": "document",
            **kwargs,
        }
    )


@pytest.mark.parametrize("mode", ["bm25", "overlap"])
def test_ranks_relevant_text_and_refuses_unrelated(tmp_path: Path, mode: str) -> None:
    index = DocumentIndex(
        write_corpus(
            tmp_path / "corpus.jsonl",
            [
                document("inflation", "consumer inflation basket price index"),
                document("growth", "real GDP growth constant output"),
            ],
        )
    )
    assert index.search("consumer inflation basket", mode=mode)[0].id == "inflation"
    assert index.search("quantum superconducting qubits", mode=mode) == []
    assert index.search("the and of", mode=mode) == []


def test_metadata_cannot_create_a_lexical_match(tmp_path: Path) -> None:
    index = DocumentIndex(
        write_corpus(
            tmp_path / "corpus.jsonl",
            [
                document("secret-narwhal-label", "GDP growth", url="https://example.org/narwhal"),
            ],
        )
    )
    assert index.search("narwhal") == []


def test_country_year_filters_are_exact_and_results_are_copies(tmp_path: Path) -> None:
    index = DocumentIndex(
        write_corpus(
            tmp_path / "corpus.jsonl",
            [
                document("chile-2023", "inflation target", country="CHL", year=2023),
                document("peru-2023", "inflation target", country="PER", year=2023),
                document("chile-2022", "inflation target", country="CHL", year=2022),
            ],
        )
    )
    result = index.search("inflation country:CHL year:2023")
    assert [row.id for row in result] == ["chile-2023"]
    result[0].text = "changed"
    assert index.search("inflation country:CHL year:2023")[0].text == "inflation target"
    assert index.search("inflation country:ARG") == []
    assert index.search("country:CHL") == []


def test_bm25_ranking_is_independent_of_input_order(tmp_path: Path) -> None:
    rows = [document("b", "growth output"), document("a", "growth output")]
    first = DocumentIndex(write_corpus(tmp_path / "first.jsonl", rows))
    second = DocumentIndex(write_corpus(tmp_path / "second.jsonl", list(reversed(rows))))
    assert [row.id for row in first.search("growth")] == ["a", "b"]
    assert first.search("growth") == second.search("growth")


def test_rejects_missing_empty_duplicate_and_invalid_corpus(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="CORPUS_PATH"):
        DocumentIndex(tmp_path / "missing.jsonl")
    with pytest.raises(ValueError, match="empty"):
        DocumentIndex(write_corpus(tmp_path / "empty.jsonl", []))
    repeated = document("duplicate", "growth")
    with pytest.raises(ValueError, match="Duplicate evidence ID"):
        DocumentIndex(write_corpus(tmp_path / "duplicates.jsonl", [repeated, repeated]))
    invalid = tmp_path / "invalid.jsonl"
    invalid.write_text(json.dumps({"id": "missing-fields"}), encoding="utf-8")
    with pytest.raises(ValueError, match="row 1"):
        DocumentIndex(invalid)


def test_search_input_validation(tmp_path: Path) -> None:
    index = DocumentIndex(write_corpus(tmp_path / "corpus.jsonl", [document("a", "growth")]))
    for k in (0, 21):
        with pytest.raises(ValueError, match="k must"):
            index.search("growth", k=k)
    with pytest.raises(ValueError, match="mode"):
        index.search("growth", mode="label-oracle")
    with pytest.raises(ValueError, match="three-letter"):
        index.search("growth country:Chile")
    with pytest.raises(ValueError, match="four digits"):
        index.search("growth year:now")
    with pytest.raises(ValueError, match="Conflicting"):
        index.search("growth country:PER country:CHL")


def make_pdf(path: Path, page_texts: list[str]) -> None:
    writer = PdfWriter()
    for text in page_texts:
        page = writer.add_blank_page(width=400, height=400)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            }
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)


def test_pdf_ingestion_preserves_pages_and_stable_ids(tmp_path: Path) -> None:
    path = tmp_path / "report.pdf"
    make_pdf(path, ["GDP output growth", "Consumer inflation basket"])
    arguments = (path, "https://example.org/report.pdf", "Test report", "2024-01-01")
    first, second = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    assert ingest_pdf(*arguments, first) == 2
    assert ingest_pdf(*arguments, second) == 2
    rows = DocumentIndex(first).documents
    assert [row.page for row in rows] == [1, 2]
    assert [row.id for row in rows] == [row.id for row in DocumentIndex(second).documents]
    assert all(row.published_at == "2024-01-01" for row in rows)
    original_bytes = first.read_bytes()
    with pytest.raises(FileExistsError, match="already exists"):
        ingest_pdf(*arguments, first)
    assert first.read_bytes() == original_bytes


def test_pdf_ingestion_rejects_empty_text_and_bad_provenance(tmp_path: Path) -> None:
    path = tmp_path / "empty.pdf"
    make_pdf(path, [""])
    with pytest.raises(ValueError, match="OCR"):
        ingest_pdf(path, "https://example.org/a.pdf", "Title", "2024-01-01", tmp_path / "a.jsonl")
    with pytest.raises(ValueError, match="source_url"):
        ingest_pdf(path, "file:///secret", "Title", "2024-01-01", tmp_path / "a.jsonl")
    assert not (tmp_path / "a.jsonl").exists()
