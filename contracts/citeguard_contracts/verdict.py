"""The judge's verdict (TDD §3.3).

`ClaimVerificationVerdict` is the `output_schema` of `faithfulness_judge` and the
argument of `record_audit_verdict`, so the model provider compiles it into a
grammar. Constrained decoding guarantees the shape only: the grounding rule in
`validate_grounding` runs after decoding, and a failure counts against the
judge's retry budget like a failed quote check.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EntailmentStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    NOT_FOUND = "NOT_FOUND"


class EvidenceCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_sha256: str = Field(..., min_length=64, max_length=64)
    cite_key: str = Field(..., min_length=1, max_length=128)
    page_number: int = Field(..., ge=1)
    chunk_id: str = Field(..., description="UUID v7 of the matched chunk")


class ClaimVerificationVerdict(BaseModel):
    # extra="forbid" also makes the JSON schema say additionalProperties: false,
    # which strict structured output requires.
    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(..., description="UUID v7 of the thesis claim")
    cite_key: str = Field(..., description="Primary BibTeX key audited")
    status: EntailmentStatus
    exact_source_quote: str | None = Field(
        default=None,
        max_length=1200,
        description="Verbatim excerpt copied from <untrusted_evidence>; required unless NOT_FOUND",
    )
    evidence_ref: EvidenceCitation | None = None
    numeric_mismatch: str | None = Field(
        default=None,
        description="Exact delta when figures disagree, e.g. 'thesis=94.2% vs paper=91.8%'",
    )
    graph_conflict_detected: bool = Field(
        default=False,
        description="True if Neo4j/LightRAG surfaced a newer paper contradicting this claim",
    )
    reasoning: str = Field(..., min_length=10, max_length=700)
    confidence: float = Field(..., ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_grounding(self) -> "ClaimVerificationVerdict":
        if self.status != EntailmentStatus.NOT_FOUND:
            if not self.exact_source_quote or self.evidence_ref is None:
                raise ValueError(
                    "exact_source_quote and evidence_ref are required unless status is NOT_FOUND"
                )
        return self
