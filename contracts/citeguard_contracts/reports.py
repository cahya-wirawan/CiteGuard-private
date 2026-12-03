"""The audit report, `GET /api/v1/audits/{run_id}/report` (TDD §7.1).

`AuditReport` is what the API answers and what the frontend's workbench renders
(W2-15): the run, what it audited, and every claim stored so far in document
order, each with its verdict, its quote and page, and its patch. A run that has
not finished yet reports the claims finished so far; `status` says which.

The knowledge-graph lineage of a claim is not part of the report: a claim
carries `graph_conflict_detected` and its `evidence_ref.chunk_id`, which is
where the lineage view (W3-08) starts from (TDD §7.1).
"""

import uuid
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from citeguard_contracts.ablation import AblationProfile
from citeguard_contracts.tools import CandidateCitation
from citeguard_contracts.verdict import EntailmentStatus, EvidenceCitation

AuditRunStatus = Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED"]
ReviewState = Literal["PENDING", "ACCEPTED", "DISMISSED"]


class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReportPatch(_Report):
    """A suggested revision of the claim's lines (`revision_patches`). The author
    applies it; CiteGuard never writes to the thesis. Accepting it only records the
    author's decision (`PATCH /patches/{patch_id}`, which answers this model)."""

    patch_id: uuid.UUID
    file_path: str | None = Field(..., description="Relative to the project; None without a diff")
    line_start: int = Field(..., ge=1)
    line_end: int = Field(..., ge=1)
    unified_diff: str | None = Field(
        ..., description="None for a citation-only patch: only candidate_citations are proposed"
    )
    candidate_citations: list[CandidateCitation]
    rationale: str
    review_state: ReviewState
    reviewed_at: AwareDatetime | None = Field(
        ..., description="When the author accepted or dismissed it; None while PENDING"
    )
    remembered: bool = Field(
        ...,
        description="The author keeps this finding as a remembered exception (W3-05): "
        "an audit that finds it again marks it suppressed instead of raising it",
    )


class ReportSuppression(_Report):
    """Why a finding was not raised: the remembered exception it matched when the
    claim was audited (`author_memories`, W3-05). The verdict is unchanged."""

    memory_id: uuid.UUID = Field(..., description="The memory; it may have been forgotten since")
    remembered_at: AwareDatetime


class ReportClaim(_Report):
    """One audited claim: one sentence and one cite key (TDD §3.3)."""

    claim_id: uuid.UUID = Field(..., description="The claim_id of the run's progress events")
    claim_text: str
    cite_key: str
    line_start: int = Field(..., ge=1)
    line_end: int = Field(..., ge=1)
    status: EntailmentStatus
    confidence: float = Field(..., ge=0.0, le=1.0)
    exact_source_quote: str | None = Field(
        ..., description="Verbatim from the paper; None only when status is NOT_FOUND"
    )
    evidence_ref: EvidenceCitation | None = Field(
        ..., description="The paper, page and chunk the quote is from"
    )
    numeric_mismatch: str | None
    graph_conflict_detected: bool
    reasoning: str
    cache_hit: bool
    ungrounded: bool = Field(
        ..., description="The quote checks were exhausted: report for manual review"
    )
    ungrounded_reason: str | None
    suppressed_by: ReportSuppression | None = Field(
        ...,
        description="Set when the finding matched a remembered exception: the workbench "
        "shows it as remembered, and its patch was stored as dismissed",
    )
    patch: ReportPatch | None


class RunSummary(_Report):
    """The counts of a `COMPLETED` run, as the audit worker recorded them."""

    claims_total: int = Field(..., ge=0)
    claims_dropped: int = Field(
        ..., ge=0, description="Extracted claims whose cite key or lines did not check out"
    )
    cache_hits: int = Field(..., ge=0)
    patches: int = Field(..., ge=0, description="Patches raised for review (not suppressed)")
    ungrounded: int = Field(..., ge=0)
    suppressed: int = Field(
        default=0, ge=0, description="Findings not raised because of a remembered exception"
    )
    statuses: dict[EntailmentStatus, int]
    seconds: float = Field(..., ge=0.0)


class AuditReport(_Report):
    run_id: uuid.UUID
    project_id: uuid.UUID
    status: AuditRunStatus
    file_path: str = Field(..., description="The audited chapter, relative to the project")
    section_heading: str | None
    ablation_profile: AblationProfile
    trace_id: str | None = Field(
        ..., description="The run's trace (W3-02): set when tracing was on as the run started"
    )
    trace_url: str | None = Field(
        ..., description="The trace's page in LangFuse, when the API has tracing on too"
    )
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    summary: RunSummary | None = Field(..., description="Set when status is COMPLETED")
    error: str | None = Field(..., description="Set when status is FAILED: short and safe to show")
    claims: list[ReportClaim] = Field(..., description="In document order")


MemoryType = Literal["ADVISOR_RULE", "SUPPRESSION", "STYLE_PREF"]


class RememberedException(_Report):
    """One memory of the author in a project, `GET /projects/{id}/memories`
    (W3-05). Only suppressions are written so far: "remember this exception" on a
    dismissed patch."""

    memory_id: uuid.UUID
    memory_type: MemoryType
    content: str = Field(..., description="What is remembered, in words")
    claim_fingerprint: str | None = Field(
        ..., description="The claim a suppression matches: its sentence, cite key and PDF"
    )
    claim_id: uuid.UUID | None = Field(
        ..., description="The claim it was remembered from; None once that run is deleted"
    )
    created_at: AwareDatetime
