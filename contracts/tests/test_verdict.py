"""ClaimVerificationVerdict and its grounding rule (TDD §3.3)."""

from typing import Any

import pytest
from citeguard_contracts import ClaimVerificationVerdict, EntailmentStatus
from pydantic import ValidationError

GROUNDED_STATUSES = ["SUPPORTED", "PARTIALLY_SUPPORTED", "CONTRADICTED"]

EVIDENCE = {
    "doc_sha256": "a" * 64,
    "cite_key": "smith2023",
    "page_number": 7,
    "chunk_id": "01a237a9-44d7-7617-9126-843bdbc5e5a8",
}


def verdict(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "claim_id": "01a237a9-44dc-72f9-a8cf-86900876f846",
        "cite_key": "smith2023",
        "status": "CONTRADICTED",
        "exact_source_quote": "an accuracy of 91.8%",
        "evidence_ref": EVIDENCE,
        "numeric_mismatch": "thesis=94.2% vs paper=91.8%",
        "reasoning": "The paper reports 91.8%, not 94.2%.",
        "confidence": 0.9,
    }
    return {**base, **fields}


@pytest.mark.parametrize("status", GROUNDED_STATUSES)
def test_a_grounded_verdict_is_accepted(status: str) -> None:
    parsed = ClaimVerificationVerdict.model_validate(verdict(status=status))
    assert parsed.status == EntailmentStatus(status)
    assert parsed.evidence_ref is not None and parsed.evidence_ref.page_number == 7


@pytest.mark.parametrize("status", GROUNDED_STATUSES)
@pytest.mark.parametrize(
    "missing",
    [
        {"exact_source_quote": None},
        {"exact_source_quote": ""},
        {"evidence_ref": None},
        {"exact_source_quote": None, "evidence_ref": None},
    ],
    ids=["no-quote", "empty-quote", "no-evidence", "neither"],
)
def test_only_not_found_may_lack_grounding(status: str, missing: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="required unless status is NOT_FOUND"):
        ClaimVerificationVerdict.model_validate(verdict(status=status, **missing))


def test_not_found_needs_no_quote() -> None:
    parsed = ClaimVerificationVerdict.model_validate(
        verdict(
            status="NOT_FOUND",
            exact_source_quote=None,
            evidence_ref=None,
            numeric_mismatch=None,
            confidence=0.0,
        )
    )
    assert parsed.exact_source_quote is None
    assert parsed.graph_conflict_detected is False


def test_the_grounding_rule_also_applies_to_json_from_the_model() -> None:
    raw = (
        '{"claim_id": "c", "cite_key": "k", "status": "SUPPORTED",'
        ' "reasoning": "It says so.", "confidence": 1}'
    )
    with pytest.raises(ValidationError, match="required unless status is NOT_FOUND"):
        ClaimVerificationVerdict.model_validate_json(raw)


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "UNGROUNDED"},
        {"confidence": 1.01},
        {"confidence": -0.1},
        {"reasoning": "short"},
        {"reasoning": "x" * 701},
        {"exact_source_quote": "x" * 1201},
        {"evidence_ref": {**EVIDENCE, "doc_sha256": "abc"}},
        {"evidence_ref": {**EVIDENCE, "page_number": 0}},
        {"evidence_ref": {**EVIDENCE, "cite_key": ""}},
        {"unexpected": "field"},
        {"evidence_ref": {**EVIDENCE, "unexpected": "field"}},
    ],
    ids=lambda f: next(iter(f)),
)
def test_field_limits(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ClaimVerificationVerdict.model_validate(verdict(**fields))


def test_json_schema_is_closed_for_constrained_decoding() -> None:
    schema = ClaimVerificationVerdict.model_json_schema()
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["EvidenceCitation"]["additionalProperties"] is False
    assert set(schema["$defs"]["EntailmentStatus"]["enum"]) == {s.value for s in EntailmentStatus}
