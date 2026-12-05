"""The memory protocol against the real pipeline (W4-04; EVALUATION.md, "Memory
protocol"), on the development set until the benchmark suite is frozen.

The audits run in this process through the audit worker's own `ChapterAuditor`,
with the same agents, caches and ADK session store as the worker, so a run is
an audit as the product does it, without RabbitMQ in between. Two wrappers do
the measuring:

- `MeasuredRunner` wraps a profile's `ClaimPipeline`: it times each claim's
  workflow (what the `citeguard.claim` span covers, from `cache_router` to
  `result_emitter`) and sums the prompt and completion tokens of the ADK events;
- `MeasuredExtractor` times the chapter's claim extraction.

The development set is ingested into a project of its own, owned by a
benchmark user, never an author's. The chapter is written to
`projects_root/<project_id>/chapter.tex` before each audit, so latex-mcp must
serve `projects_root` as its `PROJECTS_ROOT`. Calls the real models.
"""

import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol

from app.agents.claim_extractor import ExtractionRequest, GroundedClaims
from app.api.projects import workspace_name
from app.audit.chapter import ChapterAuditor, Extractor, Outcome
from app.db.base import generate_uuidv7
from app.db.models import AuditRun, ExtractionCache, Paper, Project, User, VerifiedClaimCache
from app.ingest.service import IngestService
from app.papers.storage import relative_path
from app.pipeline.state import ClaimResult, ClaimTask
from citeguard_contracts import AblationProfile, AuditChapterRequested, IngestPaperRequested
from citeguard_contracts.events import ProgressEvent
from google.adk.events.event import Event
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeguard_bench.dataset import Report, read_papers
from citeguard_bench.dev.records import (
    CHAPTER_CLEAN,
    REFERENCES,
    DevError,
    DevPaperRecord,
    chapter_dir,
    load_seeded_errors,
    load_source,
)
from citeguard_bench.fetch import PDF_DIR, sha256_of
from citeguard_bench.memory.protocol import (
    FRACTION,
    ClaimMeasurement,
    Repetition,
    RunMeasurement,
    run_protocol,
    sha256_text,
)
from citeguard_bench.provenance import git_commit, prompt_hashes, version
from citeguard_bench.schema import PaperRecord

BENCH_USER: Final = "memory-protocol@citeguard.invalid"
CHAPTER_FILE: Final = "chapter.tex"
BIB_FILE: Final = "references.bib"

OnEvent = Callable[[Event], Awaitable[None]]


class EventRunner(Protocol):
    """`ClaimPipeline.run`: one claim, every ADK event shown to `on_event`."""

    async def run(self, task: ClaimTask, on_event: OnEvent | None = None) -> ClaimResult: ...


class MeasuredRunner:
    """A `ClaimRunner` that records each claim's seconds and tokens."""

    def __init__(self, pipeline: EventRunner, clock: Callable[[], float] = time.perf_counter):
        self.pipeline = pipeline
        self.clock = clock
        self.claims: list[ClaimMeasurement] = []

    async def run(self, task: ClaimTask) -> ClaimResult:
        prompt = completion = 0

        async def count(event: Event) -> None:
            nonlocal prompt, completion
            usage = event.usage_metadata
            if usage is not None:
                prompt += usage.prompt_token_count or 0
                completion += usage.candidates_token_count or 0

        started = self.clock()
        result = await self.pipeline.run(task, on_event=count)
        seconds = self.clock() - started
        self.claims.append(
            ClaimMeasurement(
                line_start=task.claim.line_start,
                line_end=task.claim.line_end,
                cite_key=task.cite_key,
                fingerprint=result.claim_fingerprint or task.fingerprint(),
                status=result.verdict.status.value,
                cache_hit=result.cache_hit,
                ungrounded=result.ungrounded,
                seconds=round(seconds, 4),
                prompt_tokens=prompt,
                completion_tokens=completion,
            )
        )
        return result

    def take(self) -> list[ClaimMeasurement]:
        """The claims measured since the last call, in document order."""
        claims, self.claims = self.claims, []
        return sorted(claims, key=lambda c: (c.line_start, c.line_end, c.cite_key))


class MeasuredExtractor:
    """An `Extractor` that records how long the last extraction took."""

    def __init__(self, extractor: Extractor, clock: Callable[[], float] = time.perf_counter):
        self.extractor = extractor
        self.clock = clock
        self.seconds = 0.0

    async def extract(self, request: ExtractionRequest) -> GroundedClaims:
        started = self.clock()
        try:
            return await self.extractor.extract(request)
        finally:
            self.seconds = self.clock() - started


class NullPublisher:
    """Progress events are stored by `RunEvents`; nobody listens to this run."""

    async def publish(self, event: ProgressEvent) -> None:
        return None


@dataclass(frozen=True)
class BenchProject:
    project_id: uuid.UUID
    owner_id: uuid.UUID
    folder: Path


def project_title(arxiv_id: str) -> str:
    return f"memory protocol dev {arxiv_id}"


async def _owner(sessions: async_sessionmaker[AsyncSession], email: str) -> uuid.UUID:
    async with sessions() as session, session.begin():
        user = await session.scalar(select(User).where(User.email == email))
        if user is None:
            name = email.split("@", 1)[0].replace("-", " ")
            user = User(email=email, display_name=name, auth_provider="dev_local")
            session.add(user)
            await session.flush()
        return user.id


async def prepare_project(
    sessions: async_sessionmaker[AsyncSession],
    ingest: IngestService,
    projects_root: Path,
    title: str,
    papers: Sequence[PaperRecord],
    pdf_dir: Path,
    bibliography: str,
    owner_email: str = BENCH_USER,
) -> BenchProject:
    """Finds or creates the project, owned by `owner_email`, ingests every paper
    not yet indexed in it (each PDF checked against its sha256 in papers.csv)
    and writes the bibliography into `projects_root/<id>/`. The ablation runner
    (`citeguard_bench.ablation.runner`) prepares its projects with it too."""
    owner = await _owner(sessions, owner_email)
    async with sessions() as session, session.begin():
        project = await session.scalar(
            select(Project).where(Project.owner_id == owner, Project.title == title)
        )
        if project is None:
            project_id = generate_uuidv7()
            project = Project(
                id=project_id, owner_id=owner, title=title,
                lightrag_workspace=workspace_name(project_id),
            )  # fmt: skip
            session.add(project)
            await session.flush()
        project_id = project.id
    for record in papers:
        data = (pdf_dir / f"{record.cite_key}.pdf").read_bytes()
        digest = sha256_of(data)
        if record.sha256 is not None and digest != record.sha256:
            raise DevError(f"{record.cite_key}.pdf does not match its sha256 in papers.csv")
        async with sessions() as session, session.begin():
            paper = await session.scalar(
                select(Paper).where(
                    Paper.project_id == project_id, Paper.cite_key == record.cite_key
                )
            )
            if paper is not None and paper.doc_sha256 != digest:
                raise RuntimeError(
                    f"{title}: {record.cite_key} was ingested from another PDF; "
                    "delete the project and run again"
                )
            if paper is None:
                paper = Paper(
                    project_id=project_id, cite_key=record.cite_key, doc_sha256=digest,
                    title=record.title, pub_year=record.year,
                )  # fmt: skip
                session.add(paper)
                await session.flush()
            paper_id, status = paper.id, paper.ingest_status
        if status == "INDEXED":
            continue
        target = ingest.storage_dir / relative_path(project_id, paper_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        await ingest.ingest(
            IngestPaperRequested(
                paper_id=paper_id,
                project_id=project_id,
                lightrag_workspace=workspace_name(project_id),
                cite_key=record.cite_key,
                pdf_path=relative_path(project_id, paper_id),
                doc_sha256=digest,
                requested_at=datetime.now(UTC),
            )
        )
    folder = projects_root / str(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / BIB_FILE).write_text(bibliography, encoding="utf-8")
    return BenchProject(project_id, owner, folder)


def project_audit(
    sessions: async_sessionmaker[AsyncSession],
    auditor: ChapterAuditor,
    project: BenchProject,
    runners: dict[AblationProfile, MeasuredRunner],
    extractor: MeasuredExtractor,
    clock: Callable[[], float] = time.perf_counter,
) -> Callable[[str, AblationProfile, str], Awaitable[RunMeasurement]]:
    """The protocol's `Audit`: writes the chapter, creates the `audit_runs` row
    the API would create, and runs it through the auditor."""

    async def audit(text: str, profile: AblationProfile, label: str) -> RunMeasurement:
        (project.folder / CHAPTER_FILE).write_text(text, encoding="utf-8")
        run_id = generate_uuidv7()
        async with sessions() as session, session.begin():
            session.add(
                AuditRun(
                    id=run_id,
                    project_id=project.project_id,
                    triggered_by=project.owner_id,
                    status="QUEUED",
                    file_path=CHAPTER_FILE,
                    bib_path=BIB_FILE,
                    ablation_profile=profile.value,
                )  # fmt: skip
            )
        runner = runners[profile]
        runner.take()
        started = clock()
        outcome = await auditor.audit(
            AuditChapterRequested(
                audit_run_id=run_id,
                project_id=project.project_id,
                file_path=CHAPTER_FILE,
                bib_path=BIB_FILE,
                ablation_profile=profile,
                requested_at=datetime.now(UTC),
            )  # fmt: skip
        )
        seconds = clock() - started
        if outcome != Outcome.COMPLETED:
            async with sessions() as session:
                row = await session.get(AuditRun, run_id)
            summary = row.metrics_summary if row is not None else None
            raise RuntimeError(f"the {label} audit ended {outcome.value}: {summary}")
        return RunMeasurement(
            label=label,
            profile=profile,
            chapter_sha256=sha256_text(text),
            seconds=round(seconds, 3),
            extraction_seconds=round(extractor.seconds, 3),
            claims=runner.take(),
        )

    return audit


def cache_reset(
    sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID
) -> Callable[[], Awaitable[None]]:
    """Empties the project's claim and extraction caches (the cold run's start)."""

    async def reset() -> None:
        async with sessions() as session, session.begin():
            await session.execute(
                delete(VerifiedClaimCache).where(VerifiedClaimCache.project_id == project_id)
            )
            await session.execute(
                delete(ExtractionCache).where(ExtractionCache.project_id == project_id)
            )

    return reset


async def run_memory(
    projects_root: Path,
    directory: Path,
    *,
    fraction: float = FRACTION,
    seed: int = 0,
    repetitions: int = 1,
) -> dict[str, Any]:
    """The live run on the development set in `directory`: ingests what is
    missing, runs the protocol and returns the results with their metadata."""
    from app.audit.extraction_cache import SqlExtractionCache
    from app.audit.pipeline import ClaimExtraction, ClaimPipeline
    from app.audit.sessions import adk_session_service
    from app.audit.settings import AuditSettings
    from app.ingest.settings import IngestSettings
    from app.pipeline.cache import SqlClaimCache
    from app.workers.ingest_worker import ingest_service

    source = load_source(directory)
    if source is None:
        raise DevError("source.toml names no paper yet (P-06)")
    report = Report()
    papers = [
        p for p in read_papers(directory, report, DevPaperRecord) if isinstance(p, DevPaperRecord)
    ]
    if report.errors:
        raise DevError("; ".join(report.errors))
    errors = load_seeded_errors(directory)
    where = chapter_dir(directory, source)
    if not (where / CHAPTER_CLEAN).is_file():
        raise DevError(f"{where / CHAPTER_CLEAN}: missing; run `dev chapter`")
    clean = (where / CHAPTER_CLEAN).read_text(encoding="utf-8")
    bibliography = (where / REFERENCES).read_text(encoding="utf-8")

    ingest_settings = IngestSettings()
    audit_settings = AuditSettings()
    config = audit_settings.agent_config()
    metadata = {
        "protocol": "memory",
        "set": f"dev arXiv:{source.arxiv_id}",
        "chapter_sha256": sha256_text(clean),
        "seeded_errors_sha256": sha256_of((directory / "seeded_errors.jsonl").read_bytes()),
        "git_commit": git_commit(),
        "version": version(),
        "fraction": fraction,
        "seed": seed,
        "repetitions": repetitions,
        "concurrency": audit_settings.audit_claim_concurrency,
        "models": {
            "fast": audit_settings.model_fast,
            "strong": audit_settings.model_strong,
            "embedding": ingest_settings.model_embedding,
        },
        "prompt_sha256": prompt_hashes(),
        "started_at": datetime.now(UTC).isoformat(),
    }
    async with ingest_service(ingest_settings) as ingest:
        sessions = ingest.sessions
        project = await prepare_project(
            sessions, ingest, projects_root, project_title(source.arxiv_id), papers,
            directory / PDF_DIR, bibliography,
        )  # fmt: skip
        adk_sessions = adk_session_service(audit_settings.database_url)
        await adk_sessions.prepare_tables()
        extraction = ClaimExtraction(
            config, session_service=adk_sessions, cache=SqlExtractionCache(sessions)
        )
        pipelines = {
            profile: ClaimPipeline(config, profile, SqlClaimCache(sessions), adk_sessions)
            for profile in (AblationProfile.FULL, AblationProfile.NO_CACHE)
        }
        runners = {profile: MeasuredRunner(pipeline) for profile, pipeline in pipelines.items()}
        extractor = MeasuredExtractor(extraction)
        auditor = ChapterAuditor(
            sessions, extractor, runners.__getitem__, NullPublisher(),
            concurrency=audit_settings.audit_claim_concurrency,
        )  # fmt: skip
        try:
            results: list[Repetition] = await run_protocol(
                project_audit(sessions, auditor, project, runners, extractor),
                cache_reset(sessions, project.project_id),
                clean,
                errors,
                fraction=fraction,
                seed=seed,
                repetitions=repetitions,
            )
        finally:
            await extraction.close()
            for pipeline in pipelines.values():
                await pipeline.close()
            await adk_sessions.close()
    metadata["project_id"] = str(project.project_id)
    return {
        "metadata": metadata,
        "repetitions": [rep.model_dump(mode="json") for rep in results],
    }
