"""ExtractedClaimBatch, the MCP tool return types (TDD §4) and revision_patcher's
output (TDD §3.5)."""

import uuid
from typing import Any

import pytest
from citeguard_contracts import (
    BibEntry,
    CandidateCitation,
    ChunkHit,
    ExternalPaperRecord,
    ExtractedClaim,
    ExtractedClaimBatch,
    GraphContext,
    IndexStatus,
    PageText,
    PatchDecision,
    RawSegment,
    RevisionPatch,
    SourceLines,
    UnifiedDiff,
)
from pydantic import BaseModel, ValidationError

SHA = "0123456789abcdef" * 4


def claim(**fields: Any) -> dict[str, Any]:
    return {
        "claim_text": "Accuracy reached 94.2%.",
        "cite_key": "smith2023",
        "line_start": 34,
        "line_end": 34,
        **fields,
    }


def test_a_batch_round_trips_through_json() -> None:
    batch = ExtractedClaimBatch(
        file_path="chapters/02.tex",
        claims=[ExtractedClaim.model_validate(claim(section="Related work"))],
    )
    assert ExtractedClaimBatch.model_validate_json(batch.model_dump_json()) == batch


@pytest.mark.parametrize(
    "fields",
    [
        {"line_start": 0},
        {"line_start": 35, "line_end": 34},
        {"cite_key": ""},
        {"claim_text": ""},
        {"cite_keys": ["a", "b"]},  # one key per claim
    ],
    ids=["line-zero", "reversed", "no-key", "no-text", "extra-field"],
)
def test_invalid_claims_are_rejected(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ExtractedClaim.model_validate(claim(**fields))


# One valid example per tool result. Every result is JSON on the wire.
EXAMPLES: list[BaseModel] = [
    RawSegment(text="As shown by Smith.", line_start=3, line_end=3, cite_keys=["smith2023"]),
    BibEntry(
        cite_key="smith2023", entry_type="article", title="T", authors=["A. Smith"], year=2023
    ),
    SourceLines(file_path="ch.tex", line_start=3, line_end=4, text="First line\nsecond line"),
    UnifiedDiff(file_path="ch.tex", line_start=3, line_end=3, diff="--- a/ch.tex\n+++ b/ch.tex\n"),
    ChunkHit(
        chunk_id=uuid.uuid4(),
        cite_key="smith2023",
        doc_sha256=SHA,
        page_number=7,
        text="91.8%",
        score=0.03,
    ),
    GraphContext(mode="hybrid", context="Doe 2024 reports 89.0% on the same split."),
    PageText(doc_sha256=SHA, page_number=7, text="…"),
    IndexStatus(cite_key="smith2023", status="PROCESSING"),
    ExternalPaperRecord(identifier="10.1000/xyz", source="openalex", title="T"),
    CandidateCitation(source="semantic_scholar", title="T", relevance=0.8, cite_key="doe2024"),
    PatchDecision(rationale="Restored the reported value.", recommended_citations=["10.1/x"]),
    RevisionPatch(
        file_path="ch.tex",
        line_start=3,
        line_end=3,
        unified_diff="--- a/ch.tex\n+++ b/ch.tex\n",
        candidate_citations=[CandidateCitation(source="arxiv", title="T", relevance=0.5)],
        rationale="Restored the reported value.",
    ),
]


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: type(e).__name__)
def test_tool_results_round_trip_through_json(example: BaseModel) -> None:
    assert type(example).model_validate_json(example.model_dump_json()) == example


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: type(e).__name__)
def test_tool_results_reject_unknown_fields(example: BaseModel) -> None:
    with pytest.raises(ValidationError):
        type(example).model_validate({**example.model_dump(), "unexpected": 1})


@pytest.mark.parametrize("bad", ["abc", "A" * 64, "g" * 64])
def test_document_hashes_are_lowercase_sha256(bad: str) -> None:
    with pytest.raises(ValidationError):
        PageText(doc_sha256=bad, page_number=1, text="")


def test_index_status_uses_the_agent_facing_states() -> None:
    with pytest.raises(ValidationError):
        IndexStatus(cite_key="smith2023", status="PENDING")  # type: ignore[arg-type]
