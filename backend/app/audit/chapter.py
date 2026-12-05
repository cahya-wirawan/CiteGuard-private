"""One chapter audit, as the audit worker runs it for an `AuditChapterRequested`
(TDD §3.1, §7.2; W2-11).

`ChapterAuditor.audit` takes a run from `QUEUED` to `COMPLETED` or `FAILED`:

1. wait up to 10 s for the `audit_runs` row (the API may publish before it
   commits), and leave a run alone that is already finished;
2. mark it `RUNNING`, extract the chapter's claims with `claim_extractor`
   and emit one `CLAIM_EXTRACTED` per claim, in document order;
3. run the per-claim workflow for every claim, at most `concurrency` at a
   time; as each claim finishes, store its `claim_audits` row (the row's ID
   is the claim's) and its patch in one transaction, then emit `CACHE_HIT`
   (for a cached verdict), `VERDICT_READY` and `PATCH_READY`;
4. mark the run `COMPLETED` with a summary and emit `RUN_COMPLETED`.

Remembered exceptions (long-term memory, W3-05; `app.memory.service`): before
the claims run, the author's suppressions among the run's claim fingerprints are
read once. A claim that matches one and whose verdict is a finding (anything but
a grounded `SUPPORTED`) is stored with its verdict unchanged and
`verdict_payload["suppressed"]` naming the memory; its patch is stored already
`DISMISSED`, and `VERDICT_READY` says `suppressed` instead of a `PATCH_READY`
following. The profile's `author_memory` switch turns this off (`no-cache`).

Any exception from step 2 on fails the run: the claims still running are
cancelled, the run is marked `FAILED` with the error in `metrics_summary`,
and `RUN_FAILED` is emitted. The claims finished before the failure stay
stored. A run that is already `RUNNING` when its message arrives was left by
a worker that stopped mid-run (the message is redelivered after the worker's
channel closes); it is marked `FAILED` the same way and not started again.
Nothing is retried within a run: starting a new audit is cheap, because the
verified claims are served from the claim cache.
"""

import asyncio
import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final, Protocol

from citeguard_contracts import (
    AblationProfile,
    AgentStep,
    AuditChapterRequested,
    CacheHit,
    ClaimExtracted,
    PatchReady,
    PipelineStep,
    RevisionPatch,
    RunCompleted,
    RunFailed,
    VerdictReady,
)
from citeguard_contracts.ablation import switches
from opentelemetry.context import Context
from opentelemetry.trace import Span
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.claim_extractor import ExtractionError, ExtractionRequest, GroundedClaims
from app.audit.events import EventPublisher, RunEvents
from app.audit.pipeline import ClaimRunError, cited_paper_hash
from app.audit.steps import listening_to_steps
from app.db import models
from app.db.base import generate_uuidv7
from app.db.repositories import AuditRunRepository
from app.memory.service import CiteGuardMemoryService, Suppression, is_finding
from app.pipeline.state import ClaimResult, ClaimTask
from app.tracing import audit_span, claim_span, current_trace_id

logger = logging.getLogger(__name__)

ROW_WAIT_SECONDS: Final = 10.0
ROW_POLL_SECONDS: Final = 0.25
MAX_ERROR_LENGTH: Final = 300
INTERRUPTED_ERROR: Final = "the worker stopped during the run; start a new audit"


class Extractor(Protocol):
    async def extract(self, request: ExtractionRequest) -> GroundedClaims: ...


class ClaimRunner(Protocol):
    async def run(self, task: ClaimTask) -> ClaimResult: ...


class SuppressionMemory(Protocol):
    async def suppressions(
        self, project_id: uuid.UUID, user_id: uuid.UUID, claim_fingerprints: list[str]
    ) -> dict[str, Suppression]: ...


# The per-claim workflow for a profile; raises ValueError for one it cannot run.
PipelineFactory = Callable[[AblationProfile], ClaimRunner]


class Outcome(StrEnum):
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    INTERRUPTED = "INTERRUPTED"  # found RUNNING, marked FAILED
    FINISHED_BEFORE = "FINISHED_BEFORE"  # already COMPLETED or FAILED: a duplicate
    NO_ROW = "NO_ROW"


@dataclass
class _Tally:
    claims: int = 0
    done: int = 0
    cache_hits: int = 0
    patches: int = 0
    ungrounded: int = 0
    suppressed: int = 0
    statuses: Counter[str] = field(default_factory=Counter)


def safe_error(error: BaseException) -> str:
    """What the run reports: the message of the errors this code raises with a
    message meant for the author, and only the type of any other one."""
    if isinstance(error, ExtractionError | ClaimRunError | ValueError):
        text = f"{type(error).__name__}: {error}"
    else:
        text = f"{type(error).__name__} (details in the worker log)"
    return text[:MAX_ERROR_LENGTH]


def stored_fingerprint(task: ClaimTask, result: ClaimResult) -> str:
    """`claim_audits.claim_fingerprint`: the cache key."""
    return result.claim_fingerprint or task.fingerprint()


def claim_attributes(task: ClaimTask) -> dict[str, str | int | bool]:
    """The `citeguard.claim` span's attributes known before the claim runs."""
    return {
        "claim_id": str(task.claim_id),
        "cite_key": task.cite_key,
        "file_path": task.file_path or "",
        "line_start": task.claim.line_start,
        "line_end": task.claim.line_end,
        "ablation_profile": task.ablation_profile.value,
        "citeguard.constrained_schema": switches(task.ablation_profile).constrained_output,
    }


def record_outcome(span: Span, result: ClaimResult) -> None:
    """The §10.2 attributes of a claim's outcome; no claim text or quote (those
    are in the agents' spans already)."""
    span.set_attributes(
        {
            "citeguard.cache_hit": result.cache_hit,
            "citeguard.verdict": result.verdict.status.value,
            "citeguard.ungrounded": result.ungrounded,
            "citeguard.quote_retry_count": result.quote_retry_count,
            "citeguard.schema_failure_count": result.schema_failure_count,
            "citeguard.patch": result.patch is not None,
        }
    )


class ChapterAuditor:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        extractor: Extractor,
        pipelines: PipelineFactory,
        publisher: EventPublisher,
        concurrency: int = 4,
        row_wait_seconds: float = ROW_WAIT_SECONDS,
        memory: SuppressionMemory | None = None,
        trace_tags: Sequence[str] = (),
    ) -> None:
        """`trace_tags` are added to every run's trace besides `profile:<name>`;
        the ablation runner tags the traces of one benchmark run with them."""
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        self.sessions = sessions
        self.extractor = extractor
        self.pipelines = pipelines
        self.publisher = publisher
        self.concurrency = concurrency
        self.row_wait_seconds = row_wait_seconds
        self.memory: SuppressionMemory = memory or CiteGuardMemoryService(sessions)
        self.trace_tags = tuple(trace_tags)

    async def audit(
        self, request: AuditChapterRequested, trace_parent: Context | None = None
    ) -> Outcome:
        """Raises only before the run is `RUNNING` (the database is unreachable,
        say), or when marking it `FAILED` fails; the message is then retried.

        A run that is started is one `citeguard.audit_chapter` span, a child of
        `trace_parent` (the API's span, from the message's headers) if given."""
        run_id = request.audit_run_id
        row = await self._wait_for_run(run_id)
        if row is None:
            logger.warning("audit run %s has no row; dropping the message", run_id)
            return Outcome.NO_ROW
        if row.status in ("COMPLETED", "FAILED"):
            logger.info("audit run %s is already %s", run_id, row.status)
            return Outcome.FINISHED_BEFORE
        with audit_span(
            audit_run_id=str(run_id),
            project_id=str(request.project_id),
            ablation_profile=request.ablation_profile.value,
            user_id=str(row.triggered_by),
            parent=trace_parent,
            extra_tags=self.trace_tags,
        ) as span:
            outcome = await self._audit(request, row.status, str(row.triggered_by))
            span.set_attribute("citeguard.outcome", outcome.value)
            return outcome

    async def _audit(self, request: AuditChapterRequested, status: str, user_id: str) -> Outcome:
        run_id = request.audit_run_id
        events = await RunEvents.open(run_id, self.sessions, self.publisher)
        if status == "RUNNING":
            logger.error("audit run %s was left RUNNING by a stopped worker", run_id)
            await self._fail(events, INTERRUPTED_ERROR, {"stage": "interrupted"})
            return Outcome.INTERRUPTED
        async with self.sessions() as session, session.begin():
            started = await AuditRunRepository(session).mark_running(run_id, current_trace_id())
        if not started:  # taken by another delivery between the read and the update
            logger.info("audit run %s was started elsewhere", run_id)
            return Outcome.FINISHED_BEFORE
        tally = _Tally()
        stage = "setup"
        started_at = time.monotonic()
        try:
            run = await self._run_row(run_id)
            if run.project_id != request.project_id:
                raise ValueError("the request names another project than the run")
            runner = self.pipelines(request.ablation_profile)
            stage = "extraction"
            grounded = await self.extractor.extract(
                ExtractionRequest(
                    project_id=request.project_id,
                    file_path=request.file_path,
                    section_heading=request.section_heading,
                    bib_path=request.bib_path,
                    ablation_profile=request.ablation_profile,
                    user_id=user_id,
                )
            )
            tasks = await self._tasks(request, grounded, user_id)
            tally.claims = len(tasks)
            remembered = await self._suppressions(request, run.triggered_by, tasks)
            for task in tasks:
                await events.emit(
                    ClaimExtracted,
                    claim_id=task.claim_id,
                    file_path=grounded.batch.file_path,
                    line_start=task.claim.line_start,
                    line_end=task.claim.line_end,
                    cite_key=task.cite_key,
                )
            stage = "claims"
            await self._run_claims(runner, tasks, events, tally, remembered)
        except Exception as error:
            logger.exception("audit run %s failed during %s", run_id, stage)
            details = {"stage": stage, "claims_total": tally.claims, "claims_done": tally.done}
            await self._fail(events, safe_error(error), details)
            return Outcome.FAILED
        summary = self._summary(request, grounded, tally, time.monotonic() - started_at)
        async with self.sessions() as session, session.begin():
            completed = await AuditRunRepository(session).mark_completed(run_id, summary)
        if not completed:
            logger.warning("audit run %s was marked FAILED while it ran", run_id)
            return Outcome.FAILED
        await events.emit(RunCompleted, claims_total=tally.claims, cache_hits=tally.cache_hits)
        logger.info("audit run %s completed: %d claims", run_id, tally.claims)
        return Outcome.COMPLETED

    async def fail(self, request: AuditChapterRequested, error: str) -> bool:
        """Marks a run `FAILED` from outside a run (the last delivery of a message
        that kept failing before the run started) and emits `RUN_FAILED`."""
        events = await RunEvents.open(request.audit_run_id, self.sessions, self.publisher)
        return await self._fail(events, error, {"stage": "delivery"})

    # --- steps --------------------------------------------------------------------

    async def _wait_for_run(self, run_id: uuid.UUID) -> models.AuditRun | None:
        deadline = time.monotonic() + self.row_wait_seconds
        while True:
            async with self.sessions() as session:
                run = await AuditRunRepository(session).get(run_id)
            if run is not None:
                return run
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(ROW_POLL_SECONDS)

    async def _run_row(self, run_id: uuid.UUID) -> models.AuditRun:
        async with self.sessions() as session:
            run = await AuditRunRepository(session).get(run_id)
        if run is None:
            raise RuntimeError(f"audit run {run_id} disappeared")
        return run

    async def _tasks(
        self, request: AuditChapterRequested, grounded: GroundedClaims, user_id: str
    ) -> list[ClaimTask]:
        if grounded.dropped:
            logger.info(
                "run %s: %d extracted claims match no sentence and were dropped",
                request.audit_run_id,
                len(grounded.dropped),
            )
        hashes: dict[str, str | None] = {}
        tasks: list[ClaimTask] = []
        for claim in grounded.batch.claims:
            if claim.cite_key not in hashes:
                hashes[claim.cite_key] = await cited_paper_hash(
                    self.sessions, request.project_id, claim.cite_key
                )
            tasks.append(
                ClaimTask(
                    claim_id=generate_uuidv7(),
                    project_id=request.project_id,
                    audit_run_id=request.audit_run_id,
                    claim=claim,
                    doc_sha256=hashes[claim.cite_key],
                    ablation_profile=request.ablation_profile,
                    file_path=grounded.batch.file_path,
                    user_id=user_id,
                )
            )
        return tasks

    async def _suppressions(
        self, request: AuditChapterRequested, author: uuid.UUID, tasks: list[ClaimTask]
    ) -> dict[str, Suppression]:
        """The author's remembered exceptions among the run's claims, read once so
        that the whole run applies the same ones."""
        if not tasks or not switches(request.ablation_profile).author_memory:
            return {}
        return await self.memory.suppressions(
            request.project_id, author, [task.fingerprint() for task in tasks]
        )

    async def _run_claims(
        self,
        runner: ClaimRunner,
        tasks: list[ClaimTask],
        events: RunEvents,
        tally: _Tally,
        remembered: dict[str, Suppression],
    ) -> None:
        slots = asyncio.Semaphore(self.concurrency)

        async def one(task: ClaimTask) -> None:
            async def step(agent: PipelineStep, tokens: int) -> None:
                await events.emit(AgentStep, claim_id=task.claim_id, agent=agent, tokens=tokens)

            async with slots:
                with claim_span(claim_attributes(task)) as span, listening_to_steps(step):
                    result = await runner.run(task)
                    record_outcome(span, result)
            await self._record(task, result, events, tally, remembered)

        try:
            async with asyncio.TaskGroup() as group:
                for task in tasks:
                    group.create_task(one(task))
        except BaseExceptionGroup as failures:
            # The first failure cancelled the other claims; report it.
            raise failures.exceptions[0] from None

    async def _record(
        self,
        task: ClaimTask,
        result: ClaimResult,
        events: RunEvents,
        tally: _Tally,
        remembered: dict[str, Suppression],
    ) -> None:
        suppression = remembered.get(stored_fingerprint(task, result))
        if suppression is not None and not is_finding(
            result.verdict.status.value, result.ungrounded
        ):
            suppression = None  # nothing to suppress: the claim checks out now
        patch_id = await self._store(task, result, suppression)
        tally.done += 1
        tally.statuses[result.verdict.status.value] += 1
        tally.ungrounded += result.ungrounded
        tally.suppressed += suppression is not None
        if result.cache_hit:
            tally.cache_hits += 1
            await events.emit(CacheHit, claim_id=task.claim_id)
        await events.emit(
            VerdictReady,
            claim_id=task.claim_id,
            status=result.verdict.status,
            confidence=result.verdict.confidence,
            cache_hit=result.cache_hit,
            ungrounded=result.ungrounded,
            suppressed=suppression is not None,
        )
        if patch_id is not None and suppression is None:
            tally.patches += 1
            await events.emit(PatchReady, claim_id=task.claim_id, patch_id=patch_id)

    async def _store(
        self, task: ClaimTask, result: ClaimResult, suppression: Suppression | None = None
    ) -> uuid.UUID | None:
        """Writes the claim and its patch once: a claim already stored is left
        as it is. Returns the new patch's ID. A suppressed finding's patch is
        stored already dismissed."""
        verdict = result.verdict
        patch = RevisionPatch.model_validate(result.patch) if result.patch is not None else None
        payload = result.verdict_payload()
        if patch is not None:
            # The patch's file, lines and rationale have no column of their own.
            payload["patch"] = patch.model_dump(mode="json")
        if suppression is not None:
            payload["suppressed"] = {
                "memory_id": str(suppression.memory_id),
                "remembered_at": suppression.remembered_at.isoformat(),
            }
        statement = (
            insert(models.ClaimAudit)
            .values(
                id=task.claim_id,
                audit_run_id=task.audit_run_id,
                claim_text=task.claim.claim_text,
                claim_fingerprint=stored_fingerprint(task, result),
                cite_key=task.cite_key,
                line_start=task.claim.line_start,
                line_end=task.claim.line_end,
                status=verdict.status.value,
                exact_source_quote=verdict.exact_source_quote,
                page_number=verdict.evidence_ref.page_number if verdict.evidence_ref else None,
                numeric_mismatch=verdict.numeric_mismatch,
                cache_hit=result.cache_hit,
                confidence=verdict.confidence,
                verdict_payload=payload,
            )
            .on_conflict_do_nothing(index_elements=["id"])
            .returning(models.ClaimAudit.id)
        )
        async with self.sessions() as session, session.begin():
            inserted = await session.scalar(statement)
            if inserted is None or patch is None:
                return None
            row = models.RevisionPatch(
                claim_audit_id=task.claim_id,
                # A citation-only patch has no diff; the column is NOT NULL.
                unified_diff=patch.unified_diff or "",
                candidate_citations=[c.model_dump(mode="json") for c in patch.candidate_citations],
            )
            if suppression is not None:
                row.review_state = "DISMISSED"
                row.reviewed_at = datetime.now(UTC)
            session.add(row)
            await session.flush()
            return row.id

    async def _fail(self, events: RunEvents, error: str, details: dict[str, Any]) -> bool:
        async with self.sessions() as session, session.begin():
            failed = await AuditRunRepository(session).mark_failed(events.run_id, error, details)
        if failed:
            await events.emit(RunFailed, error=error)
        return failed

    @staticmethod
    def _summary(
        request: AuditChapterRequested, grounded: GroundedClaims, tally: _Tally, seconds: float
    ) -> dict[str, Any]:
        return {
            "file_path": grounded.batch.file_path,
            "section_heading": request.section_heading,
            "ablation_profile": request.ablation_profile.value,
            "claims_total": tally.claims,
            "claims_dropped": len(grounded.dropped),
            "cache_hits": tally.cache_hits,
            "patches": tally.patches,
            "ungrounded": tally.ungrounded,
            "suppressed": tally.suppressed,
            "statuses": dict(sorted(tally.statuses.items())),
            "seconds": round(seconds, 1),
        }
