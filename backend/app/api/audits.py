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
does not exist and for a run of another user's project, and so does
`GET /audits/{run_id}/stream`, the run's progress events as server-sent events
(W3-01): the stored ones first, then live ones from RabbitMQ (`app/audit/stream.py`).
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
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
    ReportSuppression,
    ReviewState,
    RunSummary,
)
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from app.api.deps import PublisherDep, SessionDep, SettingsDep
from app.api.errors import ApiError
from app.api.files import chapter_exists
from app.api.paths import BIB_SUFFIXES, CHAPTER_SUFFIXES, MAX_PATH_LENGTH, project_relative
from app.audit.stream import TERMINAL_STATUSES, relay
from app.auth.deps import CurrentUser, OwnedProject
from app.db.base import generate_uuidv7
from app.db.models import AuditRun, ClaimAudit, RevisionPatch
from app.db.repositories import (
    AuditEventRepository,
    AuditRunRepository,
    AuthorMemoryRepository,
    ClaimAuditRepository,
    RevisionPatchRepository,
)
from app.messaging.broker import Broker, BrokerUnavailable
from app.messaging.progress import ProgressInbox, subscribe_progress
from app.tracing import Tracing, current_trace_id, trace_attributes

router = APIRouter(tags=["audits"])
logger = logging.getLogger(__name__)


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


class AuditRunListItem(AuditRunOut):
    """A run in the project's list (W3-03): its request and how it ended."""

    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    claims_total: int | None = Field(description="Once COMPLETED")
    error: str | None = Field(description="Once FAILED; short, safe to show")


class AuditRunList(BaseModel):
    items: list[AuditRunListItem]


def run_out(run: AuditRun) -> AuditRunOut:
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


def run_list_item(run: AuditRun) -> AuditRunListItem:
    summary = run.metrics_summary or {}
    total = summary.get("claims_total") if run.status == "COMPLETED" else None
    return AuditRunListItem(
        **run_out(run).model_dump(),
        started_at=run.started_at,
        completed_at=run.completed_at,
        claims_total=total if isinstance(total, int) else None,
        error=summary.get("error") if run.status == "FAILED" else None,
    )


# The project page lists at most this many runs, newest first.
MAX_LISTED_RUNS = 50


@router.get("/projects/{project_id}/audits")
async def list_audits(project: OwnedProject, db: SessionDep) -> AuditRunList:
    """The project's audit runs, newest first (at most 50)."""
    runs = await AuditRunRepository(db).list_for_project(project.id, MAX_LISTED_RUNS)
    return AuditRunList(items=[run_list_item(run) for run in runs])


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
    settings: SettingsDep,
) -> AuditRunOut:
    # With the project directory mounted (W3-03), a missing chapter is refused
    # here rather than failing the run in the worker.
    if await chapter_exists(settings, str(project.id), body.file_path) is False:
        raise ApiError(422, "chapter_not_found", f"No such file in the project: {body.file_path}")
    run = AuditRun(
        id=generate_uuidv7(),
        project_id=project.id,
        triggered_by=user.id,
        status="QUEUED",
        file_path=body.file_path,
        section_heading=body.section_heading,
        bib_path=body.bib_path,
        ablation_profile=AblationProfile.FULL.value,
        # This request's span is the root of the audit's trace (W3-02).
        otel_trace_id=current_trace_id(),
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
    # The trace's attributes go on this span and, as baggage in the message's
    # headers, to the worker (TDD §10.2).
    with trace_attributes(
        user_id=str(user.id),
        session_id=str(project.id),
        metadata={
            "audit_run_id": str(run.id),
            "project_id": str(project.id),
            "ablation_profile": AblationProfile.FULL.value,
        },
        tags=[f"profile:{AblationProfile.FULL.value}"],
    ):
        try:
            await publisher.publish(command, message_id=str(run.id))
        except BrokerUnavailable:
            raise ApiError(
                503, "broker_unavailable", "The audit could not be queued; try again later."
            ) from None
    await db.commit()
    await db.refresh(run)
    response.headers["Location"] = request.url_for("get_audit_report", run_id=run.id).path
    return run_out(run)


@router.get(
    "/audits/{run_id}/report",
    responses={404: {"description": "No such run, or the run of another user's project"}},
)
async def get_audit_report(
    run_id: uuid.UUID, user: CurrentUser, db: SessionDep, request: Request
) -> AuditReport:
    run = await AuditRunRepository(db).get_for_owner(run_id, user.id)
    if run is None:
        raise ApiError(404, "audit_not_found", "No such audit.")
    claims = await ClaimAuditRepository(db).list_for_run(run.id)
    patches = {p.claim_audit_id: p for p in await RevisionPatchRepository(db).list_for_run(run.id)}
    remembered = await AuthorMemoryRepository(db).suppressions(
        run.project_id, user.id, [c.claim_fingerprint for c in claims]
    )
    tracing: Tracing | None = getattr(request.app.state, "tracing", None)
    trace_url = None
    if tracing is not None and run.otel_trace_id:
        trace_url = await asyncio.to_thread(tracing.trace_url, run.otel_trace_id)
    return build_report(run, claims, patches, trace_url, set(remembered))


def build_report(
    run: AuditRun,
    claims: Sequence[ClaimAudit],
    patches: dict[uuid.UUID, RevisionPatch],
    trace_url: str | None = None,
    remembered: set[str] | None = None,
) -> AuditReport:
    """`remembered`: the fingerprints of the claims the author keeps as remembered
    exceptions now (W3-05), which marks their patches `remembered`."""
    kept = remembered or set()
    summary = run.metrics_summary or {}
    return AuditReport(
        run_id=run.id,
        project_id=run.project_id,
        status=cast(AuditRunStatus, run.status),
        file_path=run.file_path,
        section_heading=run.section_heading,
        ablation_profile=AblationProfile(run.ablation_profile),
        trace_id=run.otel_trace_id,
        trace_url=trace_url,
        created_at=run.created_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
        summary=_summary(summary) if run.status == "COMPLETED" else None,
        error=summary.get("error") if run.status == "FAILED" else None,
        claims=[
            _claim(claim, patches.get(claim.id), claim.claim_fingerprint in kept)
            for claim in claims
        ],
    )


def _summary(metrics: dict[str, Any]) -> RunSummary:
    """The worker's `metrics_summary` holds more (the request, the profile); the
    report takes the counts."""
    return RunSummary.model_validate(
        {k: metrics[k] for k in RunSummary.model_fields if k in metrics}
    )


def _claim(row: ClaimAudit, patch: RevisionPatch | None, remembered: bool) -> ReportClaim:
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
        suppressed_by=_suppression(payload.get("suppressed")),
        patch=report_patch(row, patch, remembered) if patch is not None else None,
    )


def _suppression(stored: Any) -> ReportSuppression | None:
    """The remembered exception the audit applied, as the worker stored it."""
    return ReportSuppression.model_validate(stored) if stored else None


def report_patch(claim: ClaimAudit, row: RevisionPatch, remembered: bool) -> ReportPatch:
    """The diff, the candidates and the review have columns; the file, the lines
    and the rationale are in the claim's `verdict_payload["patch"]`."""
    stored: dict[str, Any] = claim.verdict_payload.get("patch") or {}
    return ReportPatch(
        patch_id=row.id,
        file_path=stored.get("file_path"),
        line_start=stored.get("line_start", claim.line_start),
        line_end=stored.get("line_end", claim.line_end),
        unified_diff=row.unified_diff or None,
        candidate_citations=[CandidateCitation.model_validate(c) for c in row.candidate_citations],
        rationale=stored.get("rationale", ""),
        review_state=cast(ReviewState, row.review_state),
        reviewed_at=row.reviewed_at,
        remembered=remembered,
    )


# --- the progress stream (W3-01) -----------------------------------------------------

# How long a browser waits before reconnecting after the connection drops.
RECONNECT_MILLISECONDS = 3000


@dataclass(frozen=True)
class StreamStart:
    run_id: uuid.UUID
    ended: bool
    after: int


def _seq(value: str | None) -> int:
    """The `seq` in a `Last-Event-ID` header; anything else counts as none."""
    return int(value) if value is not None and value.strip().isdigit() else -1


async def stream_start(
    run_id: uuid.UUID,
    user: CurrentUser,
    db: SessionDep,
    last_event_id: Annotated[str | None, Header()] = None,
    after: Annotated[
        int | None,
        Query(ge=0, description="Send only events after this seq (for a new EventSource)"),
    ] = None,
) -> StreamStart:
    """Checked before the stream starts, so that these errors are real responses."""
    run = await AuditRunRepository(db).get_for_owner(run_id, user.id)
    if run is None:
        raise ApiError(404, "audit_not_found", "No such audit.")
    resume = max(_seq(last_event_id), after if after is not None else -1)
    ended = run.status in TERMINAL_STATUSES
    if ended and await AuditEventRepository(db).next_seq(run.id) <= resume + 1:
        # The run is over and the client has every event: 204 tells an
        # EventSource to stop reconnecting.
        raise HTTPException(204)
    # The request's session would otherwise hold a connection for as long as the
    # stream lasts; the stream opens short sessions of its own.
    await db.close()
    return StreamStart(run_id=run.id, ended=ended, after=resume)


@router.get(
    "/audits/{run_id}/stream",
    response_class=EventSourceResponse,
    responses={
        200: {"description": "`event:` the event type, `id:` its seq, `data:` the event JSON"},
        204: {"description": "The run has ended and the client has every event"},
        404: {"description": "No such run, or the run of another user's project"},
    },
)
async def stream_audit_progress(
    start: Annotated[StreamStart, Depends(stream_start)], request: Request
) -> AsyncIterator[ServerSentEvent]:
    broker: Broker = request.app.state.broker
    async with contextlib.AsyncExitStack() as stack:
        inbox: ProgressInbox | None = None
        if not start.ended:
            try:
                inbox = await stack.enter_async_context(subscribe_progress(broker, start.run_id))
            except BrokerUnavailable:
                logger.warning("streaming run %s from the database alone", start.run_id)
        # Sent at once, so the client knows it is connected; sets the retry delay.
        yield ServerSentEvent(comment="audit progress", retry=RECONNECT_MILLISECONDS)
        async for event in relay(start.run_id, request.app.state.sessions, inbox, start.after):
            yield ServerSentEvent(
                raw_data=event.model_dump_json(), event=event.type, id=str(event.seq)
            )
