"""Small deterministic lexical index; ranking never reads evaluation labels.

BM25 is deliberately a transparent baseline. A lexical hit is not proof that
the passage answers a question; the agent must still validate its answer.
"""

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from pydantic import ValidationError

from evidence_first.schemas import Evidence

_STOPWORDS = frozenset(
    "a an and are as at be been by can do does for from had has have how i if in into is it "
    "its may of on or our should than that the their them these they this to was we were what "
    "when where which who why will with would you your explain describe find tell me".split()
)
_FILTER = re.compile(r"\b(country|year):([^\s]+)", flags=re.IGNORECASE)


def tokenize(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKD", text.casefold())
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    return [word for word in re.findall(r"[a-z0-9]+", normalized) if word not in _STOPWORDS]


class DocumentIndex:
    """Read a trusted local JSONL corpus of Evidence records.

    Only title and passage text contribute to ranking. IDs, URLs, timestamps,
    and external labels cannot become ranking features. Explicit query filters
    ``country:CHL`` and ``year:2023`` match metadata exactly, when supplied.
    """

    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise FileNotFoundError(f"Corpus not found: {path}. Set CORPUS_PATH to a JSONL file.")
        self.path = path
        self.documents: list[Evidence] = []
        seen: set[str] = set()
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                document = Evidence.model_validate_json(line)
            except ValidationError as exc:
                raise ValueError(f"Invalid corpus row {line_number} in {path}") from exc
            if document.source_type != "document" or not document.text.strip():
                raise ValueError(f"Corpus row {line_number} must contain nonempty document text")
            if document.id in seen:
                raise ValueError(f"Duplicate evidence ID in corpus: {document.id}")
            seen.add(document.id)
            self.documents.append(document)
        if not self.documents:
            raise ValueError(f"Corpus is empty: {path}")
        self._terms = [Counter(tokenize(f"{d.title} {d.text}")) for d in self.documents]
        self._lengths = [sum(terms.values()) for terms in self._terms]
        self._average_length = sum(self._lengths) / len(self._lengths) or 1.0
        self._document_frequency: Counter[str] = Counter()
        for terms in self._terms:
            self._document_frequency.update(terms.keys())

    def search(self, query: str, k: int = 5, mode: str = "bm25") -> list[Evidence]:
        """Return positive lexical matches, with deterministic ID tie breaking.

        Both modes share a modest lexical gate: at least one matching term and
        at least 25% coverage of distinct non-stopword query terms. This is not
        a calibrated confidence score and cannot detect every in-domain refusal.
        """
        if mode not in {"bm25", "overlap"}:
            raise ValueError("Retrieval mode must be 'bm25' or 'overlap'")
        if not 1 <= k <= 20:
            raise ValueError("k must be between 1 and 20")
        if len(query) > 4000:
            raise ValueError("Search query must be at most 4000 characters")
        filters: dict[str, str] = {}
        for match in _FILTER.finditer(query):
            field, value = match.group(1).lower(), match.group(2).upper()
            if field in filters and filters[field] != value:
                raise ValueError(f"Conflicting {field} filters")
            if field == "country" and not re.fullmatch(r"[A-Z]{3}", value):
                raise ValueError("country filter must use a three-letter code")
            if field == "year" and not re.fullmatch(r"\d{4}", value):
                raise ValueError("year filter must contain four digits")
            filters[field] = value
        query_terms = set(tokenize(_FILTER.sub(" ", query)))
        if not query_terms:
            return []
        ranked: list[tuple[float, Evidence]] = []
        n_documents = len(self.documents)
        for document, terms, length in zip(self.documents, self._terms, self._lengths, strict=True):
            if "country" in filters and document.country != filters["country"]:
                continue
            if "year" in filters and str(document.year) != filters["year"]:
                continue
            coverage = len(query_terms.intersection(terms)) / len(query_terms)
            if coverage < 0.25:
                continue
            if mode == "overlap":
                score = coverage
            else:
                score = 0.0
                for term in sorted(query_terms):
                    frequency = terms[term]
                    if not frequency:
                        continue
                    df = self._document_frequency[term]
                    inverse_frequency = math.log(1 + (n_documents - df + 0.5) / (df + 0.5))
                    denominator = frequency + 1.2 * (0.25 + 0.75 * length / self._average_length)
                    score += inverse_frequency * frequency * 2.2 / denominator
            if score > 0:
                ranked.append((score, document))
        ranked.sort(key=lambda item: (-item[0], item[1].id))
        return [document.model_copy(deep=True) for _, document in ranked[:k]]


def ingest_pdf(path: Path, source_url: str, title: str, published_at: str, output: Path) -> int:
    """Extract local text PDFs into page-aware chunks without fetching any URL.

    Writes a new JSONL corpus; refuses to overwrite an existing file. Text-only:
    no OCR, layout/table reconstruction, or authenticity verification is implied.
    """
    from pypdf import PdfReader

    parsed = urlparse(source_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        raise ValueError("source_url must be a public HTTP(S) provenance URL without credentials")
    if not title.strip():
        raise ValueError("A nonempty source title is required")
    try:
        datetime.strptime(published_at, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(
            "published_at must be a known publication date in YYYY-MM-DD format"
        ) from exc
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}. Choose a new corpus path.")
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")
    if path.stat().st_size > 25 * 1024 * 1024:
        raise ValueError("PDF exceeds the 25 MiB ingestion limit")
    reader = PdfReader(path)
    if reader.is_encrypted:
        raise ValueError("Encrypted PDFs are not supported")
    if len(reader.pages) > 250:
        raise ValueError("PDF exceeds the 250-page ingestion limit")
    chunks: list[Evidence] = []
    retrieved_at = datetime.now(UTC).isoformat()
    for page_number, page in enumerate(reader.pages, 1):
        words = (page.extract_text() or "").split()
        if len(words) > 100_000:
            raise ValueError(f"Page {page_number} exceeds the extracted text limit")
        for start in range(0, len(words), 150):
            passage = " ".join(words[start : start + 180])
            identity = json.dumps([source_url, page_number, start, passage], ensure_ascii=False)
            evidence_id = "pdf-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
            chunks.append(
                Evidence(
                    id=evidence_id,
                    title=title.strip(),
                    url=source_url,
                    text=passage,
                    source_type="document",
                    page=page_number,
                    published_at=published_at,
                    retrieved_at=retrieved_at,
                )
            )
            if start + 180 >= len(words):
                break
    if not chunks:
        raise ValueError("PDF contains no extractable text. Scanned documents need OCR first.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        for chunk in chunks:
            handle.write(chunk.model_dump_json(exclude_none=True) + "\n")
    return len(chunks)
