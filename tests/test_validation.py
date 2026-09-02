import pytest

from evidence_first.schemas import Answer, Evidence, NumericClaim
from evidence_first.validation import validate_answer


@pytest.fixture
def evidence():
    return Evidence(
        id="wb-chile",
        title="Chile GDP growth",
        url="https://api.worldbank.org/v2/country/CHL/indicator/NY.GDP.MKTP.KD.ZG",
        text="World Bank observation",
        source_type="indicator",
        country="CHL",
        indicator="NY.GDP.MKTP.KD.ZG",
        year=2023,
        unit="annual %",
        value=0.677024831595858,
    )


def answer_for(item, **updates):
    claim = NumericClaim(
        evidence_id=item.id,
        value=0.68,
        country="CHL",
        indicator="NY.GDP.MKTP.KD.ZG",
        year=2023,
        unit="annual %",
    )
    fields = dict(
        text="GDP growth was 0.68% in 2023.",
        citations=[item.id],
        numbers=[claim],
        abstained=False,
        refusal_reason=None,
    )
    fields.update(updates)
    return Answer(**fields)


def test_supported_rounded_claim(evidence):
    assert validate_answer(answer_for(evidence), [evidence]) == []


@pytest.mark.parametrize(
    "field,value",
    [("country", "PER"), ("indicator", "FP.CPI.TOTL.ZG"), ("year", 2022), ("unit", "USD")],
)
def test_numeric_identity_must_match_every_dimension(evidence, field, value):
    answer = answer_for(evidence)
    answer.numbers[0] = answer.numbers[0].model_copy(update={field: value})
    assert any(
        "numeric_identity_mismatch" in error for error in validate_answer(answer, [evidence])
    )


def test_wrong_value_rejected(evidence):
    answer = answer_for(evidence)
    answer.numbers[0].value = 68.0
    assert any("numeric_value_mismatch" in error for error in validate_answer(answer, [evidence]))


def test_free_text_cannot_omit_numeric_claims(evidence):
    errors = validate_answer(answer_for(evidence, numbers=[]), [evidence])
    assert "unstructured_number_in_text:0.68" in errors


def test_free_text_cannot_add_an_extra_number(evidence):
    errors = validate_answer(
        answer_for(evidence, text="GDP grew 0.68% in 2023, versus a forecast of 99%."), [evidence]
    )
    assert "unstructured_number_in_text:99" in errors


@pytest.mark.parametrize("number", ["99", ".99", "-.99", "9.9e1", "1,999"])
def test_unsupported_prose_numbers_with_sentence_punctuation_are_rejected(evidence, number):
    errors = validate_answer(answer_for(evidence, text=f"GDP growth was {number}."), [evidence])
    assert f"unstructured_number_in_text:{number}" in errors


def test_unknown_and_missing_citations(evidence):
    assert "unknown_citation:fake" in validate_answer(
        answer_for(evidence, citations=["fake"]), [evidence]
    )
    assert "answer_requires_citations" in validate_answer(
        answer_for(evidence, citations=[]), [evidence]
    )


def test_claim_requires_numeric_evidence(evidence):
    document = evidence.model_copy(update={"source_type": "document", "value": None})
    assert any(
        "evidence_has_no_numeric_value" in error
        for error in validate_answer(answer_for(evidence), [document])
    )


def test_abstention_requires_reason_and_no_assertions():
    answer = Answer(
        text="There is insufficient evidence.",
        citations=[],
        numbers=[],
        abstained=True,
        refusal_reason="No matching source",
    )
    assert validate_answer(answer, []) == []
    answer.refusal_reason = " "
    assert "abstention_requires_reason" in validate_answer(answer, [])


def test_abstention_must_not_assert_supported_numbers(evidence):
    answer = answer_for(evidence, abstained=True, refusal_reason="Insufficient support")
    assert "abstention_must_not_assert_numbers" in validate_answer(answer, [evidence])


def test_abstention_must_not_retain_citations(evidence):
    answer = answer_for(
        evidence,
        text="Insufficient evidence.",
        numbers=[],
        abstained=True,
        refusal_reason="Insufficient support",
    )
    assert "abstention_must_not_have_citations" in validate_answer(answer, [evidence])


def test_explicit_mean_interval_is_supported_without_citing_each_input(evidence):
    item = evidence.model_copy(
        update={
            "id": "mean-2019-2023",
            "unit": "annual % (mean 2019-2023)",
            "value": 1.7165746353,
        }
    )
    answer = answer_for(item, text="The arithmetic mean over 2019-2023 was 1.72%.")
    answer.numbers[0] = answer.numbers[0].model_copy(update={"unit": item.unit, "value": 1.72})
    assert validate_answer(answer, [item]) == []
    answer.text = "The arithmetic mean over 2018-2023 was 1.72%."
    assert "unstructured_number_in_text:2018" in validate_answer(answer, [item])


def test_mean_cannot_be_presented_as_a_single_year_rate(evidence):
    item = evidence.model_copy(update={"unit": "annual % (mean 2019-2023)"})
    assert any(
        "numeric_identity_mismatch" in error for error in validate_answer(answer_for(item), [item])
    )


def test_non_abstention_cannot_have_refusal_reason(evidence):
    assert "non_abstention_must_not_have_refusal_reason" in validate_answer(
        answer_for(evidence, refusal_reason="No"), [evidence]
    )


def test_exact_inline_citation_ids_do_not_count_as_prose_numbers(evidence):
    item = evidence.model_copy(update={"id": "wb-CHL-GDP-2023-2026-07-13"})
    answer = answer_for(item, text=f"GDP growth was 0.68%. [{item.id}]")
    assert validate_answer(answer, [item]) == []


def test_duplicate_evidence_is_ambiguous(evidence):
    assert "duplicate_evidence_ids" in validate_answer(answer_for(evidence), [evidence, evidence])
