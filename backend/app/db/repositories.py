"""Repository layer: the queries the services need, one class per table.

A repository wraps an `AsyncSession` and flushes but never commits (see
`app.db.session`). Methods are added when a task needs them; the ones here are
those the implementation plan already names: login lookups (W1-09), the
ownership check (W1-10), ingestion status (W2-02), the claim cache (W2-06),
audit run state (W2-11), the report (W2-12), the extraction cache (W2-13),
patch review (W3-04), author memories (W3-05) and the corpus list (W3-07).
"""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Float, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import Base
from app.db.models import (
    AuditEvent,
    AuditRun,
    AuthorMemory,
    ClaimAudit,
    ExtractionCache,
    GraphStatus,
    IngestStatus,
    MemoryType,
    Paper,
    PaperChunk,
    Project,
    RefreshToken,
    ReviewState,
    RevisionPatch,
    ThesisFile,
    User,
    VerifiedClaimCache,
)


class Repository[M: Base]:
    model: type[M]

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, id: uuid.UUID) -> M | None:
        return await self.session.get(self.model, id)

    async def add(self, obj: M) -> M:
        """Insert one row. Server defaults such as `created_at` are loaded on flush."""
        self.session.add(obj)
        await self.session.flush()
        return obj

    async def add_all(self, objs: Sequence[M]) -> Sequence[M]:
        self.session.add_all(objs)
        await self.session.flush()
        return objs

    async def delete(self, obj: M) -> None:
        await self.session.delete(obj)
        await self.session.flush()


class UserRepository(Repository[User]):
    model = User

    async def get_by_email(self, email: str) -> User | None:
        return await self.session.scalar(select(User).where(User.email == email))

    async def get_by_external_sub(self, external_sub: str) -> User | None:
        return await self.session.scalar(select(User).where(User.external_sub == external_sub))


class ProjectRepository(Repository[Project]):
    model = Project

    async def get_for_owner(self, project_id: uuid.UUID, owner_id: uuid.UUID) -> Project | None:
        """The project, or None if it does not exist or belongs to someone else."""
        return await self.session.scalar(
            select(Project).where(Project.id == project_id, Project.owner_id == owner_id)
        )

    async def list_for_owner(self, owner_id: uuid.UUID) -> Sequence[Project]:
        # UUID v7 sorts by creation time.
        result = await self.session.scalars(
            select(Project).where(Project.owner_id == owner_id).order_by(Project.id)
        )
        return result.all()


class ThesisFileRepository(Repository[ThesisFile]):
    model = ThesisFile

    async def get_by_path(self, project_id: uuid.UUID, relative_path: str) -> ThesisFile | None:
        return await self.session.scalar(
            select(ThesisFile).where(
                ThesisFile.project_id == project_id, ThesisFile.relative_path == relative_path
            )
        )

    async def list_for_project(self, project_id: uuid.UUID) -> Sequence[ThesisFile]:
        result = await self.session.scalars(
            select(ThesisFile)
            .where(ThesisFile.project_id == project_id)
            .order_by(ThesisFile.relative_path)
        )
        return result.all()


class PaperRepository(Repository[Paper]):
    model = Paper

    async def get_by_cite_key(self, project_id: uuid.UUID, cite_key: str) -> Paper | None:
        return await self.session.scalar(
            select(Paper).where(Paper.project_id == project_id, Paper.cite_key == cite_key)
        )

    async def list_for_project(self, project_id: uuid.UUID) -> Sequence[Paper]:
        result = await self.session.scalars(
            select(Paper).where(Paper.project_id == project_id).order_by(Paper.cite_key)
        )
        return result.all()

    async def list_with_chunk_counts(self, project_id: uuid.UUID) -> list[tuple[Paper, int]]:
        """The project's papers by cite key, each with its number of chunks."""
        chunks = (
            select(func.count())
            .select_from(PaperChunk)
            .where(PaperChunk.paper_id == Paper.id)
            .scalar_subquery()
        )
        result = await self.session.execute(
            select(Paper, chunks).where(Paper.project_id == project_id).order_by(Paper.cite_key)
        )
        return [(paper, count) for paper, count in result.all()]

    async def set_ingest_status(
        self,
        paper_id: uuid.UUID,
        status: IngestStatus,
        *,
        page_count: int | None = None,
        error: str | None = None,
    ) -> bool:
        """Returns False if the paper does not exist. `page_count` belongs to
        INDEXED and `error` to FAILED; both are cleared by any other change."""
        return await _updated(
            self.session,
            update(Paper)
            .where(Paper.id == paper_id)
            .values(ingest_status=status, page_count=page_count, ingest_error=error),
        )

    async def set_graph_status(
        self, paper_id: uuid.UUID, status: GraphStatus, *, error: str | None = None
    ) -> bool:
        """Returns False if the paper does not exist. `error` belongs to FAILED
        and is cleared by any other change."""
        return await _updated(
            self.session,
            update(Paper)
            .where(Paper.id == paper_id)
            .values(graph_status=status, graph_error=error),
        )

    async def set_doc_sha256(self, paper_id: uuid.UUID, doc_sha256: str) -> bool:
        """Records the hash of a downloaded PDF (W4-01)."""
        return await _updated(
            self.session, update(Paper).where(Paper.id == paper_id).values(doc_sha256=doc_sha256)
        )


class PaperChunkRepository(Repository[PaperChunk]):
    model = PaperChunk

    async def list_for_paper(self, paper_id: uuid.UUID) -> Sequence[PaperChunk]:
        result = await self.session.scalars(
            select(PaperChunk)
            .where(PaperChunk.paper_id == paper_id)
            .order_by(PaperChunk.chunk_index)
        )
        return result.all()


class AuditRunRepository(Repository[AuditRun]):
    """Status changes are guarded: each one applies only from the states that may
    precede it, so that a late or repeated message cannot move a finished run back.
    Each returns False when the run is missing or not in such a state."""

    model = AuditRun

    async def get_for_owner(self, run_id: uuid.UUID, owner_id: uuid.UUID) -> AuditRun | None:
        """The run if its project belongs to `owner_id`: one query, so that a run
        of another user's project and a missing run look the same."""
        return await self.session.scalar(
            select(AuditRun)
            .join(Project, AuditRun.project_id == Project.id)
            .where(AuditRun.id == run_id, Project.owner_id == owner_id)
        )

    async def list_for_project(
        self, project_id: uuid.UUID, limit: int | None = None
    ) -> Sequence[AuditRun]:
        """Newest first (UUID v7 keys sort by creation time)."""
        query = (
            select(AuditRun).where(AuditRun.project_id == project_id).order_by(AuditRun.id.desc())
        )
        result = await self.session.scalars(query.limit(limit) if limit is not None else query)
        return result.all()

    async def mark_running(self, run_id: uuid.UUID, otel_trace_id: str | None = None) -> bool:
        """`otel_trace_id`, the worker's trace, replaces the one the API stored only
        when given: both are the same trace when the message carried its context."""
        trace = {"otel_trace_id": otel_trace_id} if otel_trace_id is not None else {}
        return await self._transition(
            run_id, ("QUEUED",), status="RUNNING", started_at=func.now(), **trace
        )

    async def mark_completed(self, run_id: uuid.UUID, metrics_summary: dict[str, Any]) -> bool:
        return await self._transition(
            run_id,
            ("RUNNING",),
            status="COMPLETED",
            completed_at=func.now(),
            metrics_summary=metrics_summary,
        )

    async def mark_failed(
        self, run_id: uuid.UUID, error: str, details: dict[str, Any] | None = None
    ) -> bool:
        """The error goes into `metrics_summary.error`, the table having no other
        place for it, and any further diagnostics next to it."""
        return await self._transition(
            run_id,
            ("QUEUED", "RUNNING"),
            status="FAILED",
            completed_at=func.now(),
            metrics_summary={**(details or {}), "error": error},
        )

    async def _transition(
        self, run_id: uuid.UUID, from_states: tuple[str, ...], **values: Any
    ) -> bool:
        statement = (
            update(AuditRun)
            .where(AuditRun.id == run_id, AuditRun.status.in_(from_states))
            .values(**values)
        )
        return await _updated(self.session, statement)


class AuditEventRepository(Repository[AuditEvent]):
    model = AuditEvent

    async def list_for_run(self, audit_run_id: uuid.UUID, after: int = -1) -> Sequence[AuditEvent]:
        """The run's events with a `seq` above `after`, in order."""
        result = await self.session.scalars(
            select(AuditEvent)
            .where(AuditEvent.audit_run_id == audit_run_id, AuditEvent.seq > after)
            .order_by(AuditEvent.seq)
        )
        return result.all()

    async def next_seq(self, audit_run_id: uuid.UUID) -> int:
        """The `seq` the run's next event takes: 0 for a run without events."""
        highest = await self.session.scalar(
            select(func.max(AuditEvent.seq)).where(AuditEvent.audit_run_id == audit_run_id)
        )
        return 0 if highest is None else highest + 1


class ClaimAuditRepository(Repository[ClaimAudit]):
    model = ClaimAudit

    async def list_for_run(self, audit_run_id: uuid.UUID) -> Sequence[ClaimAudit]:
        """In document order."""
        result = await self.session.scalars(
            select(ClaimAudit)
            .where(ClaimAudit.audit_run_id == audit_run_id)
            .order_by(ClaimAudit.line_start, ClaimAudit.id)
        )
        return result.all()


class RevisionPatchRepository(Repository[RevisionPatch]):
    model = RevisionPatch

    async def list_for_run(self, audit_run_id: uuid.UUID) -> Sequence[RevisionPatch]:
        result = await self.session.scalars(
            select(RevisionPatch)
            .join(ClaimAudit, RevisionPatch.claim_audit_id == ClaimAudit.id)
            .where(ClaimAudit.audit_run_id == audit_run_id)
            .order_by(ClaimAudit.line_start, RevisionPatch.id)
        )
        return result.all()

    async def get_for_owner(
        self, patch_id: uuid.UUID, owner_id: uuid.UUID
    ) -> tuple[RevisionPatch, ClaimAudit] | None:
        """The patch and its claim if the run's project belongs to `owner_id`: one
        query, so that another user's patch and a missing one look the same."""
        row = (
            await self.session.execute(
                select(RevisionPatch, ClaimAudit)
                .join(ClaimAudit, RevisionPatch.claim_audit_id == ClaimAudit.id)
                .join(AuditRun, ClaimAudit.audit_run_id == AuditRun.id)
                .join(Project, AuditRun.project_id == Project.id)
                .where(RevisionPatch.id == patch_id, Project.owner_id == owner_id)
            )
        ).first()
        return (row[0], row[1]) if row is not None else None

    async def set_review_state(self, patch_id: uuid.UUID, state: ReviewState) -> bool:
        """Records the author's decision: `reviewed_at` is now for ACCEPTED and
        DISMISSED, and cleared when the review goes back to PENDING."""
        return await _updated(
            self.session,
            update(RevisionPatch)
            .where(RevisionPatch.id == patch_id)
            .values(
                review_state=state,
                reviewed_at=None if state == "PENDING" else func.now(),
            ),
        )


class VerifiedClaimCacheRepository(Repository[VerifiedClaimCache]):
    model = VerifiedClaimCache

    async def lookup(
        self, project_id: uuid.UUID, claim_fingerprint: str
    ) -> VerifiedClaimCache | None:
        return await self.session.scalar(
            select(VerifiedClaimCache).where(
                VerifiedClaimCache.project_id == project_id,
                VerifiedClaimCache.claim_fingerprint == claim_fingerprint,
            )
        )

    async def store(
        self,
        project_id: uuid.UUID,
        claim_fingerprint: str,
        doc_sha256: str,
        cached_verdict: dict[str, Any],
    ) -> VerifiedClaimCache:
        """Insert or replace the entry. Two workers may verify the same claim at once;
        the unique constraint makes the later one overwrite instead of failing."""
        statement = insert(VerifiedClaimCache).values(
            project_id=project_id,
            claim_fingerprint=claim_fingerprint,
            doc_sha256=doc_sha256,
            cached_verdict=cached_verdict,
        )
        statement = statement.on_conflict_do_update(
            constraint="uq_verified_claim_cache_project_id_claim_fingerprint",
            set_={
                "doc_sha256": statement.excluded.doc_sha256,
                "cached_verdict": statement.excluded.cached_verdict,
                "verified_at": func.now(),
            },
        )
        entry: VerifiedClaimCache | None = await self.session.scalar(
            statement.returning(VerifiedClaimCache),
            execution_options={"populate_existing": True},
        )
        assert entry is not None
        return entry


class ExtractionCacheRepository(Repository[ExtractionCache]):
    model = ExtractionCache

    async def lookup(self, project_id: uuid.UUID, cache_key: str) -> ExtractionCache | None:
        return await self.session.scalar(
            select(ExtractionCache).where(
                ExtractionCache.project_id == project_id, ExtractionCache.cache_key == cache_key
            )
        )

    async def store(
        self,
        project_id: uuid.UUID,
        cache_key: str,
        file_path: str,
        section_heading: str | None,
        extraction: dict[str, Any],
    ) -> None:
        """Insert or replace the entry, and delete the chapter's older entries
        (same file and section under another key): they can no longer match."""
        await self.session.execute(
            delete(ExtractionCache).where(
                ExtractionCache.project_id == project_id,
                ExtractionCache.file_path == file_path,
                ExtractionCache.section_heading.is_not_distinct_from(section_heading),
                ExtractionCache.cache_key != cache_key,
            )
        )
        statement = insert(ExtractionCache).values(
            project_id=project_id,
            cache_key=cache_key,
            file_path=file_path,
            section_heading=section_heading,
            extraction=extraction,
        )
        await self.session.execute(
            statement.on_conflict_do_update(
                constraint="uq_extraction_cache_project_id_cache_key",
                set_={"extraction": statement.excluded.extraction},
            )
        )


class AuthorMemoryRepository(Repository[AuthorMemory]):
    model = AuthorMemory

    async def list_for_project(
        self, project_id: uuid.UUID, memory_type: MemoryType | None = None
    ) -> Sequence[AuthorMemory]:
        statement = select(AuthorMemory).where(AuthorMemory.project_id == project_id)
        if memory_type is not None:
            statement = statement.where(AuthorMemory.memory_type == memory_type)
        result = await self.session.scalars(statement.order_by(AuthorMemory.id))
        return result.all()

    async def nearest(
        self,
        project_id: uuid.UUID,
        embedding: Sequence[float],
        limit: int = 5,
        memory_type: MemoryType | None = None,
    ) -> Sequence[tuple[AuthorMemory, float]]:
        """The closest memories by cosine distance (0 = same direction), closest first.
        Suppressions have no embedding and are never returned."""
        distance = AuthorMemory.embedding.op("<=>", return_type=Float)(list(embedding))
        statement = select(AuthorMemory, distance).where(
            AuthorMemory.project_id == project_id, AuthorMemory.embedding.is_not(None)
        )
        if memory_type is not None:
            statement = statement.where(AuthorMemory.memory_type == memory_type)
        result = await self.session.execute(statement.order_by(distance).limit(limit))
        return [(memory, float(d)) for memory, d in result]

    # --- remembered exceptions (W3-05) ---------------------------------------------

    async def remember_suppression(
        self,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        claim_fingerprint: str,
        content: str,
        claim_audit_id: uuid.UUID | None,
    ) -> AuthorMemory:
        """Insert the suppression of a claim, or refresh the one already kept (one
        per author, project and claim; remembering twice is harmless)."""
        statement = insert(AuthorMemory).values(
            project_id=project_id,
            user_id=user_id,
            memory_type="SUPPRESSION",
            content=content,
            claim_fingerprint=claim_fingerprint,
            claim_audit_id=claim_audit_id,
        )
        statement = statement.on_conflict_do_update(
            index_elements=["project_id", "user_id", "claim_fingerprint"],
            index_where=AuthorMemory.memory_type == "SUPPRESSION",
            set_={
                "content": statement.excluded.content,
                "claim_audit_id": statement.excluded.claim_audit_id,
            },
        )
        memory: AuthorMemory | None = await self.session.scalar(
            statement.returning(AuthorMemory), execution_options={"populate_existing": True}
        )
        assert memory is not None
        return memory

    async def forget_suppression(
        self, project_id: uuid.UUID, user_id: uuid.UUID, claim_fingerprint: str
    ) -> int:
        """Deletes the author's suppression of a claim; the number deleted (0 or 1)."""
        result = await self.session.execute(
            delete(AuthorMemory).where(
                AuthorMemory.project_id == project_id,
                AuthorMemory.user_id == user_id,
                AuthorMemory.memory_type == "SUPPRESSION",
                AuthorMemory.claim_fingerprint == claim_fingerprint,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def suppressions(
        self, project_id: uuid.UUID, user_id: uuid.UUID, claim_fingerprints: Sequence[str]
    ) -> dict[str, AuthorMemory]:
        """The author's suppressions among these claims, by fingerprint."""
        if not claim_fingerprints:
            return {}
        result = await self.session.scalars(
            select(AuthorMemory).where(
                AuthorMemory.project_id == project_id,
                AuthorMemory.user_id == user_id,
                AuthorMemory.memory_type == "SUPPRESSION",
                AuthorMemory.claim_fingerprint.in_(set(claim_fingerprints)),
            )
        )
        return {m.claim_fingerprint: m for m in result.all() if m.claim_fingerprint is not None}

    async def list_for_author(
        self, project_id: uuid.UUID, user_id: uuid.UUID
    ) -> Sequence[AuthorMemory]:
        result = await self.session.scalars(
            select(AuthorMemory)
            .where(AuthorMemory.project_id == project_id, AuthorMemory.user_id == user_id)
            .order_by(AuthorMemory.id)
        )
        return result.all()

    async def search_for_user(
        self, user_id: uuid.UUID, text: str, limit: int = 20
    ) -> Sequence[AuthorMemory]:
        """The user's memories whose content contains `text` (case-insensitive),
        newest first: the lookup behind `CiteGuardMemoryService.search_memory`."""
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        result = await self.session.scalars(
            select(AuthorMemory)
            .where(
                AuthorMemory.user_id == user_id,
                AuthorMemory.content.ilike(f"%{escaped}%", escape="\\"),
            )
            .order_by(AuthorMemory.id.desc())
            .limit(limit)
        )
        return result.all()


class RefreshTokenRepository(Repository[RefreshToken]):
    model = RefreshToken

    async def get_by_hash(
        self, token_hash: str, *, for_update: bool = False
    ) -> RefreshToken | None:
        """With for_update, the row stays locked until the transaction ends, so two
        concurrent refreshes with the same token cannot both rotate it."""
        statement = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        if for_update:
            statement = statement.with_for_update()
        return await self.session.scalar(statement)

    async def revoke(self, token_id: uuid.UUID) -> bool:
        """False if the token is missing or was already revoked."""
        return await _updated(
            self.session,
            update(RefreshToken)
            .where(RefreshToken.id == token_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=func.now()),
        )

    async def revoke_all_for_user(self, user_id: uuid.UUID) -> int:
        result = await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=func.now()),
            execution_options={"synchronize_session": "fetch"},
        )
        return int(getattr(result, "rowcount", 0))


async def _updated(session: AsyncSession, statement: Any) -> bool:
    # synchronize_session="fetch" keeps objects already loaded in the session in step.
    result = await session.execute(statement, execution_options={"synchronize_session": "fetch"})
    return bool(getattr(result, "rowcount", 0))
