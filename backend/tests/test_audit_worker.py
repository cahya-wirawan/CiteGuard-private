"""The audit worker (W2-11): a chapter audit from `audit.chapter.requested` to a
finished `audit_runs` row, against a real PostgreSQL and RabbitMQ.

The agents are replaced here by a fake extractor and a fake per-claim runner,
so the tests can choose each claim's outcome, hold claims in flight and fail
them; `test_audit_one.py` runs a whole chapter through the real agents.

"Done when" of W2-11: a full chapter audit completes
(`test_a_chapter_is_audited_stored_and_reported_in_order`, and the real
agents in `test_audit_one.py`); a crash mid-run leaves the run `FAILED`, not
`RUNNING` (`test_a_worker_killed_mid_run_leaves_the_run_failed`).
"""

import asyncio
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import aio_pika
import pytest
from aio_pika.abc import AbstractIncomingMessage
from app.agents.claim_extractor import ExtractionError, ExtractionRequest, GroundedClaims
from app.agents.mcp import McpEndpoint
from app.agents.models import litellm_model
from app.audit.chapter import INTERRUPTED_ERROR, ChapterAuditor, Outcome, safe_error
from app.audit.events import AmqpEventPublisher, RunEvents
from app.audit.pipeline import AgentConfig
from app.audit.settings import AuditSettings
from app.db.models import AuditEvent, AuditRun, ClaimAudit, Paper, Project, RevisionPatch, User
from app.messaging.consumer import delivery_count
from app.messaging.topology import (
    AUDIT_CHAPTER,
    DEAD_LETTER_QUEUE,
    EVENTS,
    declare_topology,
    progress_routing_key,
)
from app.pipeline.cache import MemoryClaimCache
from app.pipeline.state import ClaimResult, ClaimTask
from app.workers import audit_worker
from app.workers.audit_worker import Pipelines, handle
from citeguard_contracts import (
    AblationProfile,
    AuditChapterRequested,
    CandidateCitation,
    ClaimExtracted,
    ClaimVerificationVerdict,
    EvidenceCitation,
    ExtractedClaim,
    ExtractedClaimBatch,
    ProgressEvent,
    parse_progress_event,
)
from citeguard_contracts import (
    RevisionPatch as PatchContract,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

Sessions = async_sessionmaker[AsyncSession]

CHAPTER = "chapters/related-work.tex"
DOC = "ab" * 32
INDEXED = "lindqvist2021"


# --- fakes ---------------------------------------------------------------------


def claim(key: str, line: int) -> ExtractedClaim:
    return ExtractedClaim(
        claim_text=f"A claim citing {key} on line {line}.", cite_key=key,
        line_start=line, line_end=line,
    )  # fmt: skip


class FakeExtractor:
    def __init__(self, claims: list[ExtractedClaim], error: Exception | None = None) -> None:
        self.claims = claims
        self.error = error
        self.requests: list[ExtractionRequest] = []

    async def extract(self, request: ExtractionRequest) -> GroundedClaims:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        dropped = [claim("ghost2020", 99)]
        return GroundedClaims(ExtractedClaimBatch(file_path=CHAPTER, claims=self.claims), dropped)


def verdict(task: ClaimTask, status: str, quote: bool = True) -> ClaimVerificationVerdict:
    grounded = quote
    return ClaimVerificationVerdict(
        claim_id=str(task.claim_id),
        cite_key=task.cite_key,
        status=status,  # type: ignore[arg-type]
        exact_source_quote="Dense retrieval reaches 71.3% recall@10." if grounded else None,
        evidence_ref=EvidenceCitation(doc_sha256=DOC, cite_key=task.cite_key, page_number=4,
                                      chunk_id=str(uuid.uuid4())) if grounded else None,
        numeric_mismatch="thesis=77.3% vs paper=71.3%" if status == "CONTRADICTED" else None,
        reasoning="The scripted outcome of this claim.",
        confidence=0.8,
    )  # fmt: skip


CANDIDATE = CandidateCitation(source="openalex", title="Auditing Citations", year=2022,
                              doi="10.5555/fictional.2022.17", relevance=0.8)  # fmt: skip

Behaviour = Callable[[ClaimTask], ClaimResult]


def supported(task: ClaimTask) -> ClaimResult:
    return ClaimResult(
        claim_id=task.claim_id,
        cite_key=task.cite_key,
        claim_fingerprint=task.fingerprint(),
        verdict=verdict(task, "SUPPORTED"),
    )


def cached(task: ClaimTask) -> ClaimResult:
    return supported(task).model_copy(update={"cache_hit": True})


def contradicted(task: ClaimTask) -> ClaimResult:
    patch = PatchContract(file_path=CHAPTER, line_start=task.claim.line_start,
                          line_end=task.claim.line_end, unified_diff="--- a\n+++ b\n",
                          rationale="Restored the paper's number.")  # fmt: skip
    return ClaimResult(
        claim_id=task.claim_id,
        cite_key=task.cite_key,
        claim_fingerprint=task.fingerprint(),
        verdict=verdict(task, "CONTRADICTED"),
        patch=patch.model_dump(mode="json"),
    )


def not_found(task: ClaimTask) -> ClaimResult:
    """The paper is not indexed: a citation-only patch."""
    patch = PatchContract(file_path=None, line_start=task.claim.line_start,
                          line_end=task.claim.line_end, candidate_citations=[CANDIDATE],
                          rationale="Cite an indexed paper instead.")  # fmt: skip
    return ClaimResult(
        claim_id=task.claim_id,
        cite_key=task.cite_key,
        claim_fingerprint=None,
        verdict=verdict(task, "NOT_FOUND", quote=False),
        ungrounded=True,
        ungrounded_reason="no evidence",
        patch=patch.model_dump(mode="json"),
    )


def broken(task: ClaimTask) -> ClaimResult:
    raise RuntimeError("the model server answered 503 with secret details")


@dataclass
class FakeRunner:
    """Answers by cite key; keys in `hold` wait until `release` is set."""

    behaviours: dict[str, Behaviour]
    delay: float = 0.05
    hold: set[str] = field(default_factory=set)
    slow: set[str] = field(default_factory=set)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: list[ClaimTask] = field(default_factory=list)
    in_flight: int = 0
    most_in_flight: int = 0
    cancelled: int = 0

    async def run(self, task: ClaimTask) -> ClaimResult:
        self.tasks.append(task)
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay * (5 if task.cite_key in self.slow else 1))
            if task.cite_key in self.hold:
                await self.release.wait()
            return self.behaviours[task.cite_key](task)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.in_flight -= 1


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    async def publish(self, event: ProgressEvent) -> None:
        self.events.append(event)


class FailingPublisher:
    async def publish(self, event: ProgressEvent) -> None:
        raise ConnectionError("RabbitMQ went away")


# --- database --------------------------------------------------------------------


@dataclass
class Seeded:
    project: uuid.UUID
    user: uuid.UUID


async def seed(sessions: Sessions) -> Seeded:
    async with sessions() as session, session.begin():
        user = User(email="author@example.test", auth_provider="dev_local")
        session.add(user)
        await session.flush()
        project = Project(owner_id=user.id, title="Fictional thesis",
                          lightrag_workspace=f"p{uuid.uuid4().hex}")  # fmt: skip
        session.add(project)
        await session.flush()
        session.add(Paper(project_id=project.id, cite_key=INDEXED, doc_sha256=DOC,
                          ingest_status="INDEXED"))  # fmt: skip
        session.add(Paper(project_id=project.id, cite_key="novak2020", doc_sha256="cd" * 32,
                          ingest_status="PENDING"))  # fmt: skip
        return Seeded(project.id, user.id)


async def new_run(sessions: Sessions, seeded: Seeded, status: str = "QUEUED") -> uuid.UUID:
    async with sessions() as session, session.begin():
        run = AuditRun(project_id=seeded.project, triggered_by=seeded.user, status=status,
                       file_path=CHAPTER)  # fmt: skip
        session.add(run)
        await session.flush()
        return run.id


def request_for(run_id: uuid.UUID, seeded: Seeded, **overrides: Any) -> AuditChapterRequested:
    fields: dict[str, Any] = {
        "audit_run_id": run_id, "project_id": seeded.project, "file_path": CHAPTER,
        "section_heading": "Retrieval for Verification", "bib_path": "references.bib",
        "requested_at": datetime.now(UTC),
    }  # fmt: skip
    return AuditChapterRequested(**(fields | overrides))


async def run_row(sessions: Sessions, run_id: uuid.UUID) -> AuditRun:
    async with sessions() as session:
        run = await session.get(AuditRun, run_id)
    assert run is not None
    return run


async def claims_of(sessions: Sessions, run_id: uuid.UUID) -> list[ClaimAudit]:
    async with sessions() as session:
        rows = await session.scalars(
            select(ClaimAudit).where(ClaimAudit.audit_run_id == run_id)
            .order_by(ClaimAudit.line_start)
        )  # fmt: skip
        return list(rows.all())


async def patches_of(sessions: Sessions, run_id: uuid.UUID) -> list[RevisionPatch]:
    async with sessions() as session:
        rows = await session.scalars(
            select(RevisionPatch).join(ClaimAudit)
            .where(ClaimAudit.audit_run_id == run_id).order_by(ClaimAudit.line_start)
        )  # fmt: skip
        return list(rows.all())


async def stored_events(sessions: Sessions, run_id: uuid.UUID) -> list[AuditEvent]:
    async with sessions() as session:
        rows = await session.scalars(
            select(AuditEvent).where(AuditEvent.audit_run_id == run_id).order_by(AuditEvent.seq)
        )
        return list(rows.all())


def auditor(
    sessions: Sessions,
    extractor: FakeExtractor,
    runner: FakeRunner,
    publisher: Any = None,
    concurrency: int = 2,
    row_wait_seconds: float = 0.5,
) -> ChapterAuditor:
    return ChapterAuditor(sessions, extractor, lambda profile: runner,
                          publisher or RecordingPublisher(), concurrency=concurrency,
                          row_wait_seconds=row_wait_seconds)  # fmt: skip


def types_of(events: list[ProgressEvent]) -> list[str]:
    return [e.type for e in events]


# --- a chapter audit ---------------------------------------------------------------

CHAPTER_CLAIMS = [
    claim(INDEXED, 6),
    claim("marsh2022", 14),
    claim(INDEXED, 17),
    claim("novak2020", 22),
    claim("okafor2019", 40),
]
BEHAVIOURS: dict[str, Behaviour] = {
    INDEXED: supported,
    "marsh2022": cached,
    "novak2020": contradicted,
    "okafor2019": not_found,
}


async def test_a_chapter_is_audited_stored_and_reported_in_order(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    extractor = FakeExtractor(CHAPTER_CLAIMS)
    runner = FakeRunner(BEHAVIOURS)
    publisher = RecordingPublisher()
    request = request_for(run_id, seeded, ablation_profile="dense-only")

    outcome = await auditor(sessions, extractor, runner, publisher).audit(request)

    assert outcome is Outcome.COMPLETED
    (asked,) = extractor.requests
    assert asked == ExtractionRequest(
        project_id=seeded.project, file_path=CHAPTER, section_heading="Retrieval for Verification",
        bib_path="references.bib", ablation_profile=AblationProfile.DENSE_ONLY,
        user_id=str(seeded.user),
    )  # fmt: skip
    # The agents run as the author who started the run (their ADK sessions and spans).
    assert {t.user_id for t in runner.tasks} == {str(seeded.user)}
    # Bounded fan-out: five claims, never more than two in flight.
    assert len(runner.tasks) == 5 and runner.most_in_flight == 2
    hashes = {t.cite_key: t.doc_sha256 for t in runner.tasks}
    assert hashes == {INDEXED: DOC, "marsh2022": None, "novak2020": None, "okafor2019": None}
    assert {t.audit_run_id for t in runner.tasks} == {run_id}
    assert {t.ablation_profile for t in runner.tasks} == {AblationProfile.DENSE_ONLY}
    assert {t.file_path for t in runner.tasks} == {CHAPTER}

    run = await run_row(sessions, run_id)
    assert run.status == "COMPLETED" and run.started_at and run.completed_at
    assert run.metrics_summary is not None
    summary = dict(run.metrics_summary)
    assert summary.pop("seconds") >= 0
    assert summary == {
        "file_path": CHAPTER, "section_heading": "Retrieval for Verification",
        "ablation_profile": "dense-only", "claims_total": 5, "claims_dropped": 1,
        "cache_hits": 1, "patches": 2, "ungrounded": 1, "suppressed": 0,
        "statuses": {"CONTRADICTED": 1, "NOT_FOUND": 1, "SUPPORTED": 3},
    }  # fmt: skip

    rows = await claims_of(sessions, run_id)
    assert [(r.line_start, r.cite_key, r.status, r.cache_hit) for r in rows] == [
        (6, INDEXED, "SUPPORTED", False),
        (14, "marsh2022", "SUPPORTED", True),
        (17, INDEXED, "SUPPORTED", False),
        (22, "novak2020", "CONTRADICTED", False),
        (40, "okafor2019", "NOT_FOUND", False),
    ]
    supported_row, contradicted_row, missing_row = rows[0], rows[3], rows[4]
    assert {r.id for r in rows} == {t.claim_id for t in runner.tasks}, "a row's ID is its claim's"
    assert supported_row.exact_source_quote and supported_row.page_number == 4
    assert supported_row.claim_fingerprint == next(
        t.fingerprint() for t in runner.tasks if t.claim_id == supported_row.id
    )
    assert len(missing_row.claim_fingerprint) == 64, "a key even without a paper"
    assert contradicted_row.numeric_mismatch == "thesis=77.3% vs paper=71.3%"
    assert missing_row.verdict_payload["ungrounded"] is True
    assert missing_row.exact_source_quote is None and missing_row.page_number is None
    assert contradicted_row.verdict_payload["patch"]["rationale"] == "Restored the paper's number."

    diff_patch, citation_patch = await patches_of(sessions, run_id)
    assert (diff_patch.claim_audit_id, diff_patch.unified_diff) == (
        contradicted_row.id, "--- a\n+++ b\n",
    )  # fmt: skip
    assert citation_patch.claim_audit_id == missing_row.id
    assert citation_patch.unified_diff == "", "a citation-only patch has no diff"
    assert citation_patch.candidate_citations[0]["doi"] == "10.5555/fictional.2022.17"
    assert citation_patch.review_state == "PENDING"

    events = publisher.events
    assert [e.seq for e in events] == list(range(len(events))), "published in seq order"
    assert {e.run_id for e in events} == {run_id}
    assert types_of(events)[:5] == ["CLAIM_EXTRACTED"] * 5
    assert [e.line_start for e in events[:5]] == [6, 14, 17, 22, 40]  # type: ignore[union-attr]
    assert [e.claim_id for e in events[:5]] == [t.claim_id for t in runner.tasks]  # type: ignore[union-attr]
    assert types_of(events).count("VERDICT_READY") == 5
    assert types_of(events).count("PATCH_READY") == 2
    assert types_of(events).count("CACHE_HIT") == 1
    by_claim: dict[uuid.UUID, list[str]] = {}
    for event in events[5:-1]:
        by_claim.setdefault(event.claim_id, []).append(event.type)  # type: ignore[union-attr]
    marsh = next(t.claim_id for t in runner.tasks if t.cite_key == "marsh2022")
    novak = next(t.claim_id for t in runner.tasks if t.cite_key == "novak2020")
    assert by_claim[marsh] == ["CACHE_HIT", "VERDICT_READY"]
    assert by_claim[novak] == ["VERDICT_READY", "PATCH_READY"]
    patch_event = next(e for e in events if e.type == "PATCH_READY" and e.claim_id == novak)
    assert patch_event.patch_id == diff_patch.id
    verdict_event = next(e for e in events if e.type == "VERDICT_READY" and e.claim_id == novak)
    assert verdict_event.status == "CONTRADICTED" and verdict_event.confidence == 0.8
    last = events[-1]
    assert last.type == "RUN_COMPLETED"
    assert (last.claims_total, last.cache_hits) == (5, 1)

    stored = await stored_events(sessions, run_id)
    assert [parse_progress_event_from(row) for row in stored] == events


def parse_progress_event_from(row: AuditEvent) -> ProgressEvent:
    assert row.event_type == row.payload["type"]
    return parse_progress_event(json.dumps(row.payload))


async def test_a_chapter_without_claims_completes(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    publisher = RecordingPublisher()
    outcome = await auditor(sessions, FakeExtractor([]), FakeRunner({}), publisher).audit(
        request_for(run_id, seeded)
    )
    assert outcome is Outcome.COMPLETED
    assert types_of(publisher.events) == ["RUN_COMPLETED"]
    assert (await run_row(sessions, run_id)).metrics_summary["claims_total"] == 0  # type: ignore[index]


async def test_a_lost_event_publish_does_not_stop_the_run(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    outcome = await auditor(
        sessions, FakeExtractor([claim(INDEXED, 6)]), FakeRunner(BEHAVIOURS), FailingPublisher()
    ).audit(request_for(run_id, seeded))
    assert outcome is Outcome.COMPLETED
    stored = await stored_events(sessions, run_id)
    assert [e.event_type for e in stored] == ["CLAIM_EXTRACTED", "VERDICT_READY", "RUN_COMPLETED"]


async def test_concurrency_is_configurable(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    claims = [claim(INDEXED, line) for line in range(1, 9)]
    for concurrency, expected in ((1, 1), (4, 4)):
        run_id = await new_run(sessions, seeded)
        runner = FakeRunner(BEHAVIOURS)
        outcome = await auditor(
            sessions, FakeExtractor(claims), runner, concurrency=concurrency
        ).audit(request_for(run_id, seeded))
        assert outcome is Outcome.COMPLETED and runner.most_in_flight == expected
    with pytest.raises(ValueError, match="at least 1"):
        auditor(sessions, FakeExtractor([]), FakeRunner({}), concurrency=0)


def test_the_concurrency_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    base = {"litellm_base_url": "http://litellm.invalid", "litellm_api_key": "key"}
    assert AuditSettings(**base).audit_claim_concurrency == 4  # type: ignore[arg-type]
    monkeypatch.setenv("AUDIT_CLAIM_CONCURRENCY", "8")
    assert AuditSettings(**base).audit_claim_concurrency == 8  # type: ignore[arg-type]
    monkeypatch.setenv("AUDIT_CLAIM_CONCURRENCY", "0")
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        AuditSettings(**base)  # type: ignore[arg-type]


# --- failures ----------------------------------------------------------------------


async def test_a_failing_claim_fails_the_run_and_cancels_the_others(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    claims = [claim(INDEXED, 6), claim("novak2020", 22), claim("okafor2019", 40)]
    runner = FakeRunner(BEHAVIOURS | {"novak2020": broken}, hold={"okafor2019"}, slow={"novak2020"})
    publisher = RecordingPublisher()

    outcome = await auditor(
        sessions, FakeExtractor(claims), runner, publisher, concurrency=3
    ).audit(request_for(run_id, seeded))

    assert outcome is Outcome.FAILED
    assert runner.cancelled == 1, "the held claim was cancelled"
    run = await run_row(sessions, run_id)
    assert run.status == "FAILED" and run.completed_at is not None
    assert run.metrics_summary == {
        "error": "RuntimeError (details in the worker log)",
        "stage": "claims", "claims_total": 3, "claims_done": 1,
    }  # fmt: skip
    assert "secret" not in str(run.metrics_summary)
    assert [r.cite_key for r in await claims_of(sessions, run_id)] == [INDEXED], "kept"
    assert types_of(publisher.events) == [
        "CLAIM_EXTRACTED", "CLAIM_EXTRACTED", "CLAIM_EXTRACTED", "VERDICT_READY", "RUN_FAILED",
    ]  # fmt: skip
    assert publisher.events[-1].error == "RuntimeError (details in the worker log)"  # type: ignore[union-attr]


async def test_an_extraction_failure_fails_the_run(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    publisher = RecordingPublisher()
    error = ExtractionError("the extractor returned no claim batch")
    outcome = await auditor(sessions, FakeExtractor([], error), FakeRunner({}), publisher).audit(
        request_for(run_id, seeded)
    )
    assert outcome is Outcome.FAILED
    run = await run_row(sessions, run_id)
    assert run.metrics_summary == {
        "error": "ExtractionError: the extractor returned no claim batch",
        "stage": "extraction", "claims_total": 0, "claims_done": 0,
    }  # fmt: skip
    assert types_of(publisher.events) == ["RUN_FAILED"]


async def test_mono_is_refused_before_any_model_call(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    endpoint = McpEndpoint("http://mcp.invalid/mcp", "token")
    model = litellm_model("openai/gpt-6-luna", "http://litellm.invalid", "unused")
    pipelines = Pipelines(AgentConfig(model, model, endpoint, endpoint, endpoint),
                          MemoryClaimCache())  # fmt: skip
    extractor = FakeExtractor([claim(INDEXED, 6)])
    worker = ChapterAuditor(sessions, extractor, pipelines, RecordingPublisher())
    outcome = await worker.audit(request_for(run_id, seeded, ablation_profile="mono"))
    assert outcome is Outcome.FAILED and extractor.requests == []
    run = await run_row(sessions, run_id)
    assert run.metrics_summary is not None and "single agent" in run.metrics_summary["error"]
    assert run.metrics_summary["stage"] == "setup"
    # The pipelines of the other profiles are built once and reused.
    assert pipelines(AblationProfile.FULL) is pipelines(AblationProfile.FULL)
    await pipelines.close()


async def test_a_request_for_another_project_fails_the_run(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    extractor = FakeExtractor([claim(INDEXED, 6)])
    outcome = await auditor(sessions, extractor, FakeRunner(BEHAVIOURS)).audit(
        request_for(run_id, seeded, project_id=uuid.uuid4())
    )
    assert outcome is Outcome.FAILED and extractor.requests == []
    assert (await run_row(sessions, run_id)).status == "FAILED"


async def test_a_run_found_running_was_interrupted_and_is_failed(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded, status="RUNNING")
    # The stopped worker had published two events.
    earlier = RunEvents(run_id, sessions, RecordingPublisher())
    for line in (6, 14):
        await earlier.emit(
            ClaimExtracted,
            claim_id=uuid.uuid4(),
            file_path=CHAPTER,
            line_start=line,
            line_end=line,
            cite_key=INDEXED,
        )
    extractor = FakeExtractor([claim(INDEXED, 6)])
    publisher = RecordingPublisher()
    outcome = await auditor(sessions, extractor, FakeRunner(BEHAVIOURS), publisher).audit(
        request_for(run_id, seeded)
    )
    assert outcome is Outcome.INTERRUPTED and extractor.requests == []
    run = await run_row(sessions, run_id)
    assert run.status == "FAILED"
    assert run.metrics_summary == {"error": INTERRUPTED_ERROR, "stage": "interrupted"}
    (failed,) = publisher.events
    assert (failed.type, failed.seq) == ("RUN_FAILED", 2), "the numbering continues"


@pytest.mark.parametrize("status", ["COMPLETED", "FAILED"])
async def test_a_finished_run_is_not_started_again(sessions: Sessions, status: str) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded, status=status)
    extractor = FakeExtractor([claim(INDEXED, 6)])
    publisher = RecordingPublisher()
    outcome = await auditor(sessions, extractor, FakeRunner(BEHAVIOURS), publisher).audit(
        request_for(run_id, seeded)
    )
    assert outcome is Outcome.FINISHED_BEFORE
    assert extractor.requests == [] and publisher.events == []
    assert (await run_row(sessions, run_id)).status == status


async def test_the_run_row_is_awaited_then_given_up(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    extractor = FakeExtractor([claim(INDEXED, 6)])
    missing = request_for(uuid.uuid4(), seeded)
    outcome = await auditor(sessions, extractor, FakeRunner(BEHAVIOURS),
                            row_wait_seconds=0.3).audit(missing)  # fmt: skip
    assert outcome is Outcome.NO_ROW and extractor.requests == []

    # A row committed while the worker waits is found.
    run_id = uuid.uuid4()
    late = auditor(sessions, extractor, FakeRunner(BEHAVIOURS), row_wait_seconds=5)
    pending = asyncio.create_task(late.audit(request_for(run_id, seeded)))
    await asyncio.sleep(0.4)
    async with sessions() as session, session.begin():
        session.add(
            AuditRun(id=run_id, project_id=seeded.project, triggered_by=seeded.user,
                     file_path=CHAPTER)
        )  # fmt: skip
    assert await pending is Outcome.COMPLETED


def test_safe_errors() -> None:
    assert safe_error(ValueError("x" * 500)).startswith("ValueError: xxx")
    assert len(safe_error(ValueError("x" * 500))) == 300
    assert safe_error(KeyError("api_key=sk-secret")) == "KeyError (details in the worker log)"


# --- the worker on RabbitMQ ----------------------------------------------------------


async def publish(url: str, body: bytes) -> None:
    connection = await aio_pika.connect(url)
    async with connection:
        channel = await connection.channel()
        topology = await declare_topology(channel)
        await topology.commands.publish(
            aio_pika.Message(body, delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
            routing_key=AUDIT_CHAPTER.routing_key,
        )


async def queue_depths(url: str) -> tuple[int, int]:
    """(messages in q.audit.chapter, messages in the dead-letter queue)."""
    await asyncio.sleep(0.5)  # dead-lettering is asynchronous
    connection = await aio_pika.connect(url)
    async with connection:
        channel = await connection.channel()
        audits = await channel.declare_queue(AUDIT_CHAPTER.name, passive=True)
        dlq = await channel.declare_queue(DEAD_LETTER_QUEUE, passive=True)
        return (
            audits.declaration_result.message_count or 0,
            dlq.declaration_result.message_count or 0,
        )


async def consume(url: str, worker: Any, deliveries: int) -> list[int]:
    """Runs the worker's handler on q.audit.chapter until `deliveries` messages
    were handled; returns each delivery's x-delivery-count."""
    counts: list[int] = []
    done = asyncio.Event()
    connection = await aio_pika.connect(url)
    async with connection:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=audit_worker.PREFETCH)
        topology = await declare_topology(channel)

        async def on_message(message: AbstractIncomingMessage) -> None:
            counts.append(delivery_count(message))
            await handle(worker, message)
            if len(counts) >= deliveries:
                done.set()

        await topology.queues[AUDIT_CHAPTER.name].consume(on_message)
        await asyncio.wait_for(done.wait(), timeout=30)
    return counts


async def test_the_command_routes_to_the_audit_queue() -> None:
    assert AuditChapterRequested.ROUTING_KEY == AUDIT_CHAPTER.routing_key


async def test_the_worker_audits_acks_and_streams_progress(
    rabbitmq: str, sessions: Sessions
) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    connection = await aio_pika.connect(rabbitmq)
    async with connection:
        channel = await connection.channel(publisher_confirms=True)
        await declare_topology(channel)
        events_exchange = await channel.get_exchange(EVENTS)
        watcher = await channel.declare_queue(exclusive=True)
        await watcher.bind(events_exchange, progress_routing_key(run_id))
        worker = auditor(sessions, FakeExtractor(CHAPTER_CLAIMS), FakeRunner(BEHAVIOURS),
                         AmqpEventPublisher(events_exchange))  # fmt: skip
        await publish(rabbitmq, request_for(run_id, seeded).model_dump_json().encode())
        assert await consume(rabbitmq, worker, 1) == [0]

        received: list[ProgressEvent] = []
        while not received or received[-1].type != "RUN_COMPLETED":
            message = await watcher.get(timeout=5, fail=False)
            if message is None:
                await asyncio.sleep(0.1)
                continue
            await message.ack()
            assert message.routing_key == f"audit.{run_id}.progress"
            assert message.message_id == f"{run_id}:{len(received)}"
            received.append(parse_progress_event(message.body))
    assert [e.seq for e in received] == list(range(len(received)))
    assert len(received) == 5 + 5 + 1 + 2 + 1
    assert (await run_row(sessions, run_id)).status == "COMPLETED"
    assert await queue_depths(rabbitmq) == (0, 0)


async def test_a_failed_run_is_dead_lettered(rabbitmq: str, sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    worker = auditor(sessions, FakeExtractor([claim("novak2020", 22)]),
                     FakeRunner({"novak2020": broken}))  # fmt: skip
    await publish(rabbitmq, request_for(run_id, seeded).model_dump_json().encode())
    assert await consume(rabbitmq, worker, 1) == [0]
    assert (await run_row(sessions, run_id)).status == "FAILED"
    assert await queue_depths(rabbitmq) == (0, 1)


async def test_an_invalid_message_is_dead_lettered(rabbitmq: str, sessions: Sessions) -> None:
    worker = auditor(sessions, FakeExtractor([]), FakeRunner({}))
    await publish(rabbitmq, b'{"audit_run_id": "not a uuid"}')
    assert await consume(rabbitmq, worker, 1) == [0]
    assert await queue_depths(rabbitmq) == (0, 1)


class Unstartable:
    """An auditor that cannot reach its database before the run starts."""

    def __init__(self) -> None:
        self.failed: list[tuple[uuid.UUID, str]] = []

    async def audit(self, request: AuditChapterRequested) -> Outcome:
        raise ConnectionError("database unavailable")

    async def fail(self, request: AuditChapterRequested, error: str) -> bool:
        self.failed.append((request.audit_run_id, error))
        return True


async def test_a_run_that_cannot_start_is_retried_then_failed(
    rabbitmq: str, sessions: Sessions
) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    worker = Unstartable()
    await publish(rabbitmq, request_for(run_id, seeded).model_dump_json().encode())
    assert await consume(rabbitmq, worker, 4) == [0, 1, 2, 3]
    assert worker.failed == [(run_id, "the audit could not be started; start a new audit")]
    assert await queue_depths(rabbitmq) == (0, 1)


async def test_failing_a_run_from_outside_emits_run_failed(sessions: Sessions) -> None:
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    publisher = RecordingPublisher()
    worker = auditor(sessions, FakeExtractor([]), FakeRunner({}), publisher)
    assert await worker.fail(request_for(run_id, seeded), "could not start")
    run = await run_row(sessions, run_id)
    assert run.status == "FAILED"
    assert run.metrics_summary == {"error": "could not start", "stage": "delivery"}
    assert types_of(publisher.events) == ["RUN_FAILED"]
    assert not await worker.fail(request_for(run_id, seeded), "again"), "already FAILED"
    assert len(publisher.events) == 1


async def test_a_worker_killed_mid_run_leaves_the_run_failed(
    rabbitmq: str, sessions: Sessions
) -> None:
    """The first worker takes the message, starts the run and dies holding it
    (its connection drops without an ack). RabbitMQ delivers the message again;
    the next worker finds the run RUNNING and fails it."""
    seeded = await seed(sessions)
    run_id = await new_run(sessions, seeded)
    await publish(rabbitmq, request_for(run_id, seeded).model_dump_json().encode())

    runner = FakeRunner(BEHAVIOURS, hold={INDEXED})
    doomed = auditor(sessions, FakeExtractor([claim(INDEXED, 6)]), runner)
    connection = await aio_pika.connect(rabbitmq)
    channel = await connection.channel()
    await channel.set_qos(prefetch_count=audit_worker.PREFETCH)
    topology = await declare_topology(channel)
    started = asyncio.Event()
    handling: list[asyncio.Task[Any]] = []

    async def on_message(message: AbstractIncomingMessage) -> None:
        handling.append(asyncio.current_task())  # type: ignore[arg-type]
        started.set()
        await handle(doomed, message)

    await topology.queues[AUDIT_CHAPTER.name].consume(on_message)
    await asyncio.wait_for(started.wait(), timeout=10)
    while not runner.tasks:  # the run is RUNNING and a claim is in flight
        await asyncio.sleep(0.05)
    assert (await run_row(sessions, run_id)).status == "RUNNING"
    for task in handling:
        task.cancel()  # the process dies: no ack, no reject, no further writes
    await connection.close()

    publisher = RecordingPublisher()
    survivor = auditor(sessions, FakeExtractor([claim(INDEXED, 6)]), FakeRunner(BEHAVIOURS),
                       publisher)  # fmt: skip
    assert await consume(rabbitmq, survivor, 1) == [1]
    run = await run_row(sessions, run_id)
    assert run.status == "FAILED", "not RUNNING"
    assert run.metrics_summary == {"error": INTERRUPTED_ERROR, "stage": "interrupted"}
    (failed,) = publisher.events
    assert (failed.type, failed.seq) == ("RUN_FAILED", 1), "after the dead worker's event"
    assert await queue_depths(rabbitmq) == (0, 1)


# --- the process -----------------------------------------------------------------------


def test_the_worker_exits_without_the_litellm_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("LITELLM_BASE_URL", "LITELLM_API_KEY", "ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    assert audit_worker.main() == 2
    assert capsys.readouterr().err.startswith(
        "error: running agents needs LITELLM_BASE_URL and LITELLM_API_KEY"
    )
