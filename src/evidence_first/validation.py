"""Deterministic evidence checks, not a claim of full semantic entailment."""

import math
import re

from evidence_first.schemas import Answer, Evidence

# Both supported indicators use percentage points, so a fixed absolute tolerance
# permits rounding to two decimal places without hiding large relative errors.
ROUNDING_TOLERANCE = 0.005000001
NUMBER = re.compile(
    r"(?<![\w.])[+\-−]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+\-]?\d+)?(?!\w|\.\d)"
)
MEAN_UNIT = re.compile(r"annual % \(mean (\d{4})-(\d{4})\)")


def _same_number(left: float, right: float) -> bool:
    return math.isfinite(left) and math.isfinite(right) and abs(left - right) <= ROUNDING_TOLERANCE


def validate_answer(answer: Answer, evidence: list[Evidence]) -> list[str]:
    """Reject unsupported identities, arithmetic, citations, and obvious prose numbers.

    Numeric prose must map to structured claims or years in cited evidence. This
    catches omitted claim metadata, but it does not establish linguistic entailment
    or detect every number written in words. Clients should render numeric facts
    from validated structured claims; free-form synthesis remains model output.
    """
    errors: list[str] = []
    by_id = {item.id: item for item in evidence}
    if len(by_id) != len(evidence):
        errors.append("duplicate_evidence_ids")
    if len(set(answer.citations)) != len(answer.citations):
        errors.append("duplicate_citations")
    for citation in answer.citations:
        if citation not in by_id:
            errors.append(f"unknown_citation:{citation}")
    if answer.abstained:
        if not answer.refusal_reason or not answer.refusal_reason.strip():
            errors.append("abstention_requires_reason")
        if answer.numbers:
            errors.append("abstention_must_not_assert_numbers")
        if answer.citations:
            errors.append("abstention_must_not_have_citations")
    else:
        if not answer.citations:
            errors.append("answer_requires_citations")
        if answer.refusal_reason is not None:
            errors.append("non_abstention_must_not_have_refusal_reason")

    valid_values: list[float] = []
    for claim in answer.numbers:
        item = by_id.get(claim.evidence_id)
        if item is None:
            errors.append(f"unknown_numeric_evidence:{claim.evidence_id}")
            continue
        if claim.evidence_id not in answer.citations:
            errors.append(f"uncited_numeric_evidence:{claim.evidence_id}")
        mismatches = [
            field
            for field in ("country", "indicator", "year", "unit")
            if getattr(claim, field) != getattr(item, field)
        ]
        if mismatches:
            errors.append(f"numeric_identity_mismatch:{claim.evidence_id}:{','.join(mismatches)}")
        if item.source_type != "indicator" or item.value is None:
            errors.append(f"evidence_has_no_numeric_value:{claim.evidence_id}")
        elif not _same_number(claim.value, item.value):
            errors.append(f"numeric_value_mismatch:{claim.evidence_id}")
        elif not mismatches and claim.evidence_id in answer.citations:
            valid_values.append(claim.value)

    # Remove only exact validated inline citations, never arbitrary bracketed text.
    prose = answer.text
    for citation in answer.citations:
        if citation in by_id:
            prose = prose.replace(f"[{citation}]", "")
    cited_years: set[float] = set()
    for citation in answer.citations:
        item = by_id.get(citation)
        if item is None:
            continue
        if item.year is not None:
            cited_years.add(float(item.year))
        # Aggregate evidence has an end-year field and an explicit range-bearing
        # unit. Permit that range in prose, not arbitrary years from document text.
        mean_interval = MEAN_UNIT.fullmatch(item.unit or "")
        if item.source_type == "indicator" and mean_interval is not None:
            start_year, end_year = map(int, mean_interval.groups())
            if item.year == end_year and 0 <= end_year - start_year < 10:
                cited_years.update(float(year) for year in range(start_year, end_year + 1))
    for match in NUMBER.finditer(prose):
        value = float(match.group().replace(",", "").replace("−", "-"))
        if value in cited_years or any(_same_number(value, known) for known in valid_values):
            continue
        errors.append(f"unstructured_number_in_text:{match.group()}")
    return errors
