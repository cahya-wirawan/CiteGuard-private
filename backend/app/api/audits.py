"""Audit runs (TDD §7.1): start one, and read its report.

`POST /projects/{project_id}/audits` takes the chapter to audit, a path relative
to the project directory that latex-mcp reads (`/data/projects/<project_id>/`
in Compose, mounted read-only). The API has no access to that directory, so it
checks the path's form only: relative, no `..`, a `.tex` or `.md` file. Whether
the file exists is checked by latex-mcp when the worker reads it, which ends the
run `FAILED` with the reason. The route creates the `audit_runs` row as `QUEUED`
and publishes `audit.chapter.requested` before committing, like the paper
upload: if publishing fails, nothing is kept and the client gets 503; if the
commit fails after publishing, the worker finds no row and drops the message.

Every run started here uses the `full` profile. The other ablation profiles turn
off safeguards (`unsanitized` hands the judge raw evidence), and their verdicts
would enter the same claim cache as the author's own runs, so they are not an
option of the API: the benchmark runner (W3-09) publishes its commands itself.

`GET /audits/{run_id}/report` answers `404 audit_not_found` alike for a run that
does not exist and for a run of another user's project.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Annotated, Any, cast

from citeguard_contracts import (
    AblationProfile,
    AuditChapterRequested,
    AuditReport,
    AuditRunStatus,
    CandidateCitation,
    ClaimVerificationVerdict,
    ReportClaim,
    ReportPatch,
    ReviewState,
    RunSummary,
)
from fastapi import APIRouter, Request, Response
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from app.api.deps import PublisherDep, SessionDep
from app.api.errors import ApiError
from app.auth.deps import CurrentUser, OwnedProject
from app.db.base import generate_uuidv7
from app.db.models import AuditRun, ClaimAudit, RevisionPatch
from app.db.repositories import AuditRunRepository, ClaimAuditRepository, RevisionPatchRepository
from app.messaging.broker import BrokerUnavailable

router = APIRouter(tags=["audits"])

CHAPTER_SUFFIXES = (".tex", ".md")
BIB_SUFFIXES = (".bib",)
MAX_PATH_LENGTH = 1024


def project_relative(value: str, suffixes: tuple[str, ...]) -> str:
    """The path in normal form (`chapters/x.tex`), checked as latex-mcp checks a
    tool argument (`latex_mcp.paths`) before it touches the file system."""
    path = PurePosixPath(value.strip().replace("\\", "/"))
    if not str(path).strip(".") or path.is_absolute() or value.strip().startswith("~"):
        raise ValueError("the path must be relative to the project directory")
    if "\x00" in value:
        raise ValueError("the path must not contain a NUL character")
    if ".." in path.parts:
        raise ValueError("the path must not contain '..'")
    if path.suffix.lower() not in suffixes:
        raise ValueError(f"the file must end in {' or '.join(suffixes)}")
    return str(PurePosixPath(*[part for part in path.parts if part != "."]))


def _chapter(value: str) -> str:
    return project_relative(value, CHAPTER_SUFFIXES)


def _bib(value: str | None) -> str | None:
    return project_relative(value, BIB_SUFFIXES) if value is not None and value.strip() else None


def _heading(value: str | None) -> str | None:
    return value.strip() or None if value is not None else None


class AuditCreate(BaseModel):
    # Unknown fields, `ablation_profile` among them, are rejected with 422.
    model_config = ConfigDict(extra="forbid")

    file_path: Annotated[
        str,
        Field(
            max_length=MAX_PATH_LENGTH, description="The chapter, e.g. chapters/related-work.tex"
        ),
        AfterValidator(_chapter),
    ]
    section_heading: Annotated[
        str | None,
        Field(default=None, max_length=300, description="Audit only this section"),
        AfterValidator(_heading),
    ]
    bib_path: Annotated[
        str | None,
        Field(default=None, max_length=MAX_PATH_LENGTH, description="e.g. references.bib"),
        AfterValidator(_bib),
    ]


class AuditRunOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    status: AuditRunStatus
    file_path: str
    section_heading: str | None
    bib_path: str | None
    ablation_profile: AblationProfile
    created_at: AwareDatetime


@router.post(
    "/projects/{project_id}/audits",
    status_code=202,
    responses={
        202: {"description": "The run is queued; `Location` is its report"},
        503: {"description": "RabbitMQ is unavailable; no run was created"},
    },
)
async def create_audit(
    body: AuditCreate,
    project: OwnedProject,
    user: CurrentUser,
    db: SessionDep,
    request: Request,
    response: Response,
    publisher: PublisherDep,
) -> AuditRunOut:
    run = AuditRun(
        id=generate_uuidv7(),
        project_id=project.id,
        triggered_by=user.id,
        status="QUEUED",
        file_path=body.file_path,
        section_heading=body.section_heading,
        bib_path=body.bib_path,
        ablation_profile=AblationProfile.FULL.value,
    )
    await AuditRunRepository(db).add(run)
    command = AuditChapterRequested(
        audit_run_id=run.id,
        project_id=project.id,
        file_path=run.file_path,
        section_heading=run.section_heading,
        bib_path=run.bib_path,
        ablation_profile=AblationProfile.FULL,
        requested_at=datetime.now(UTC),
    )
    try:
        await publisher.publish(command, message_id=str(run.id))
    except BrokerUnavailable:
        raise ApiError(
            503, "broker_unavailable", "The audit could not be queued; try again later."
        ) from None
    await db.commit()
    await db.refresh(run)
    response.headers["Location"] = request.url_for("get_audit_report", run_id=run.id).path
    return AuditRunOut(
        id=run.id,
        project_id=run.project_id,
        status=cast(AuditRunStatus, run.status),
        file_path=run.file_path,
        section_heading=run.section_heading,
        bib_path=run.bib_path,
        ablation_profile=AblationProfile(run.ablation_profile),
        created_at=run.created_at,
    )


@router.get(
    "/audits/{run_id}/report",
    responses={404: {"description": "No such run, or the run of another user's project"}},
)
async def get_audit_report(run_id: uuid.UUID, user: CurrentUser, db: SessionDep) -> AuditReport:
    run = await AuditRunRepository(db).get_for_owner(run_id, user.id)
    if run is None:
        raise ApiError(404, "audit_not_found", "No such audit.")
    claims = await ClaimAuditRepository(db).list_for_run(run.id)
    patches = {p.claim_audit_id: p for p in await RevisionPatchRepository(db).list_for_run(run.id)}
    return build_report(run, claims, patches)


def build_report(
    run: AuditRun, claims: Sequence[ClaimAudit], patches: dict[uuid.UUID, RevisionPatch]
) -> AuditReport:
    summary = run.metrics_summary or {}
    return AuditReport(
        run_id=run.id,
        project_id=run.project_id,
        status=cast(AuditRunStatus, run.status),
        file_path=run.file_path,
        section_heading=run.section_heading,
        ablation_profile=AblationProfile(run.ablation_profile),
        trace_id=run.otel_trace_id,
        created_at=run.created_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
        summary=_summary(summary) if run.status == "COMPLETED" else None,
        error=summary.get("error") if run.status == "FAILED" else None,
        claims=[_claim(claim, patches.get(claim.id)) for claim in claims],
    )


def _summary(metrics: dict[str, Any]) -> RunSummary:
    """The worker's `metrics_summary` holds more (the request, the profile); the
    report takes the counts."""
    return RunSummary.model_validate(
        {k: metrics[k] for k in RunSummary.model_fields if k in metrics}
    )


def _claim(row: ClaimAudit, patch: RevisionPatch | None) -> ReportClaim:
    payload = row.verdict_payload
    # The stored payload is a ClaimVerificationVerdict plus the worker's flags.
    verdict = ClaimVerificationVerdict.model_validate(
        {k: v for k, v in payload.items() if k in ClaimVerificationVerdict.model_fields}
    )
    return ReportClaim(
        claim_id=row.id,
        claim_text=row.claim_text,
        cite_key=row.cite_key,
        line_start=row.line_start,
        line_end=row.line_end,
        status=verdict.status,
        confidence=row.confidence,
        exact_source_quote=row.exact_source_quote,
        evidence_ref=verdict.evidence_ref,
        numeric_mismatch=row.numeric_mismatch,
        graph_conflict_detected=verdict.graph_conflict_detected,
        reasoning=verdict.reasoning,
        cache_hit=row.cache_hit,
        ungrounded=bool(payload.get("ungrounded", False)),
        ungrounded_reason=payload.get("ungrounded_reason"),
        patch=_patch(row, payload.get("patch") or {}, patch) if patch is not None else None,
    )


def _patch(claim: ClaimAudit, stored: dict[str, Any], row: RevisionPatch) -> ReportPatch:
    """The diff, the candidates and the review state have columns; the file, the
    lines and the rationale are in the claim's `verdict_payload["patch"]`."""
    return ReportPatch(
        patch_id=row.id,
        file_path=stored.get("file_path"),
        line_start=stored.get("line_start", claim.line_start),
        line_end=stored.get("line_end", claim.line_end),
        unified_diff=row.unified_diff or None,
        candidate_citations=[CandidateCitation.model_validate(c) for c in row.candidate_citations],
        rationale=stored.get("rationale", ""),
        review_state=cast(ReviewState, row.review_state),
    )
