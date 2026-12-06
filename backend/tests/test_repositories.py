"""Models and repositories against a real PostgreSQL 18 (fixtures in conftest.py).

Every model is written in one session and read back in a fresh one, so the
values compared are the ones stored in the database, not the ones held in
memory.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from app.db.base import Base, generate_uuidv7
from app.db.models import (
    EMBEDDING_DIMENSIONS,
    AuditEvent,
    AuditRun,
    AuthorMemory,
    ClaimAudit,
    ExtractionCache,
    Paper,
    PaperChunk,
    Project,
    RefreshToken,
    RevisionPatch,
    ThesisFile,
    User,
    VerifiedClaimCache,
)
from app.db.repositories import (
    AuditEventRepository,
    AuditRunRepository,
    AuthorMemoryRepository,
    ClaimAuditRepository,
    ExtractionCacheRepository,
    PaperChunkRepository,
    PaperRepository,
    ProjectRepository,
    RefreshTokenRepository,
    Repository,
    RevisionPatchRepository,
    ThesisFileRepository,
    UserRepository,
    VerifiedClaimCacheRepository,
)
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

Sessions = async_sessionmaker[AsyncSession]
SHA = "a" * 64


def vector(*head: float) -> list[float]:
    """A 1024-dimensional vector. Multiples of 1/1024 survive float32 exactly."""
    return [*head, *([0.0] * (EMBEDDING_DIMENSIONS - len(head)))]


def columns(obj: Base) -> dict[str, Any]:
    return {attr.key: getattr(obj, attr.key) for attr in inspect(type(obj)).column_attrs}


@dataclass
class Graph:
    """One row of every parent table, committed."""

    user: User
    project: Project
    paper: Paper
    run: AuditRun
    claim: ClaimAudit


async def seed(sessions: Sessions, email: str = "owner@example.org") -> Graph:
    async with sessions() as session, session.begin():
        user = await UserRepository(session).add(User(email=email, auth_provider="dev_local"))
        project = await ProjectRepository(session).add(
            Project(owner_id=user.id, title="Thesis", lightrag_workspace=f"ws-{email}")
        )
        paper = await PaperRepository(session).add(
            Paper(project_id=project.id, cite_key="smith2020", doc_sha256=SHA)
        )
        run = await AuditRunRepository(session).add(
            AuditRun(project_id=project.id, triggered_by=user.id, file_path="ch.tex")
        )
        claim = await ClaimAuditRepository(session).add(claim_audit(run.id, line_start=10))
    return Graph(user, project, paper, run, claim)


def claim_audit(run_id: uuid.UUID, line_start: int) -> ClaimAudit:
    return ClaimAudit(
        audit_run_id=run_id,
        claim_text="Accuracy reached 94.2%.",
        claim_fingerprint="f" * 64,
        cite_key="smith2020",
        line_start=line_start,
        line_end=line_start + 1,
        status="CONTRADICTED",
        exact_source_quote="an accuracy of 91.8%",
        page_number=3,
        numeric_mismatch="thesis=94.2% vs paper=91.8%",
        confidence=0.875,
        verdict_payload={"reasoning": "The paper states it.", "ungrounded": False},
    )


# Each entry builds one fully populated row of a table from the seeded parents.
FACTORIES: dict[str, tuple[type[Repository[Any]], Callable[[Graph], Base]]] = {
    "users": (
        UserRepository,
        lambda g: User(
            email="google@example.org",
            display_name="Ada",
            auth_provider="google",
            external_sub="google-sub-1",
            # A real user has either a Google subject or a password hash; the
            # schema allows both, and the round trip needs every column filled.
            password_hash="$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA",
        ),
    ),
    "projects": (
        ProjectRepository,
        lambda g: Project(
            owner_id=g.user.id,
            title="Second thesis",
            lightrag_workspace="ws-2",
            settings={"max_concurrency": 4},
        ),
    ),
    "thesis_files": (
        ThesisFileRepository,
        lambda g: ThesisFile(
            project_id=g.project.id,
            relative_path="chapters/02-related.tex",
            file_sha256=SHA,
            content_type="tex",
        ),
    ),
    "papers": (
        PaperRepository,
        lambda g: Paper(
            project_id=g.project.id,
            cite_key="doe2021",
            doc_sha256="b" * 64,
            # Only a downloaded paper has one (W4-01).
            source_url="https://arxiv.org/pdf/2105.01234",
            title="A Paper",
            pub_year=2021,
            doi="10.1000/xyz",
            ingest_status="INDEXED",
            page_count=12,
            # Only a FAILED paper has one; the round trip writes every column.
            ingest_error="the PDF has no extractable text",
            graph_status="FAILED",
            graph_error="the graph failed",
        ),
    ),
    "paper_chunks": (
        PaperChunkRepository,
        lambda g: PaperChunk(
            paper_id=g.paper.id,
            page_number=3,
            chunk_index=0,
            content="We report an accuracy of 94.2% on the test split.",
            embedding=vector(0.5, 0.25, -0.125),
        ),
    ),
    "audit_runs": (
        AuditRunRepository,
        lambda g: AuditRun(
            project_id=g.project.id,
            triggered_by=g.user.id,
            file_path="chapters/intro.tex",
            otel_trace_id="0af7651916cd43dd8448eb211c80319c",
            metrics_summary={"claims": 12},
        ),
    ),
    "claim_audits": (ClaimAuditRepository, lambda g: claim_audit(g.run.id, line_start=20)),
    "audit_events": (
        AuditEventRepository,
        lambda g: AuditEvent(
            audit_run_id=g.run.id,
            seq=0,
            event_type="RUN_COMPLETED",
            payload={"type": "RUN_COMPLETED", "seq": 0, "claims_total": 0},
        ),
    ),
    "revision_patches": (
        RevisionPatchRepository,
        lambda g: RevisionPatch(
            claim_audit_id=g.claim.id,
            unified_diff="--- a/ch.tex\n+++ b/ch.tex\n@@ -1 +1 @@\n-94.2\n+91.8\n",
            candidate_citations=[{"cite_key": "doe2021", "score": 0.5}],
            review_state="DISMISSED",
            reviewed_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
        ),
    ),
    "verified_claim_cache": (
        VerifiedClaimCacheRepository,
        lambda g: VerifiedClaimCache(
            project_id=g.project.id,
            claim_fingerprint="c" * 64,
            doc_sha256=SHA,
            cached_verdict={"status": "SUPPORTED"},
        ),
    ),
    "extraction_cache": (
        ExtractionCacheRepository,
        lambda g: ExtractionCache(
            project_id=g.project.id,
            cache_key="e" * 64,
            file_path="chapters/related-work.tex",
            section_heading="Related Work",
            extraction={"format": 1},
        ),
    ),
    "author_memories": (
        AuthorMemoryRepository,
        lambda g: AuthorMemory(
            project_id=g.project.id,
            user_id=g.user.id,
            memory_type="SUPPRESSION",
            content="Do not flag rounding to one decimal.",
            embedding=vector(0.25),
            claim_fingerprint=g.claim.claim_fingerprint,
            claim_audit_id=g.claim.id,
        ),
    ),
    "refresh_tokens": (
        RefreshTokenRepository,
        lambda g: RefreshToken(
            user_id=g.user.id,
            token_hash="c" * 64,
            expires_at=datetime(2030, 1, 1, tzinfo=UTC),
            revoked_at=datetime(2029, 6, 1, tzinfo=UTC),
        ),
    ),
}


def test_every_table_has_a_round_trip_case() -> None:
    assert set(FACTORIES) == set(Base.metadata.tables)


@pytest.mark.parametrize("table", sorted(FACTORIES))
async def test_round_trip(sessions: Sessions, table: str) -> None:
    repository, factory = FACTORIES[table]
    graph = await seed(sessions)

    async with sessions() as session, session.begin():
        written = await repository(session).add(factory(graph))
        stored = columns(written)
    async with sessions() as session:
        read = await repository(session).get(written.id)

    assert read is not None
    assert columns(read) == stored
    assert read.id.version == 7
    assert read.created_at is not None
    # Every column was written: a None here would mean the case misses a column.
    if table != "audit_runs":  # started_at and completed_at are set by status changes
        assert None not in stored.values()


async def test_id_is_generated_in_python_and_can_be_chosen_before_flush(
    sessions: Sessions,
) -> None:
    chosen = generate_uuidv7()
    async with sessions() as session, session.begin():
        users = UserRepository(session)
        generated = await users.add(User(email="a@example.org", auth_provider="dev_local"))
        explicit = await users.add(User(id=chosen, email="b@example.org", auth_provider="google"))
    assert generated.id.version == 7
    assert explicit.id == chosen


async def test_repositories_do_not_commit(sessions: Sessions) -> None:
    async with sessions() as session:
        user = await UserRepository(session).add(
            User(email="a@example.org", auth_provider="dev_local")
        )
        await session.rollback()
    async with sessions() as session:
        assert await UserRepository(session).get(user.id) is None


async def test_user_lookups(sessions: Sessions) -> None:
    async with sessions() as session, session.begin():
        users = UserRepository(session)
        google = await users.add(
            User(email="g@example.org", auth_provider="google", external_sub="sub-1")
        )
    async with sessions() as session:
        users = UserRepository(session)
        by_email = await users.get_by_email("g@example.org")
        by_sub = await users.get_by_external_sub("sub-1")
        assert by_email is not None and by_email.id == google.id
        assert by_sub is not None and by_sub.id == google.id
        assert await users.get_by_email("nobody@example.org") is None
        assert await users.get_by_external_sub("sub-2") is None


async def test_a_project_is_found_only_for_its_owner(sessions: Sessions) -> None:
    mine = await seed(sessions, "me@example.org")
    theirs = await seed(sessions, "them@example.org")
    async with sessions() as session:
        projects = ProjectRepository(session)
        assert await projects.get_for_owner(mine.project.id, mine.user.id) is not None
        assert await projects.get_for_owner(mine.project.id, theirs.user.id) is None
        assert await projects.get_for_owner(uuid.uuid4(), mine.user.id) is None
        assert [p.id for p in await projects.list_for_owner(mine.user.id)] == [mine.project.id]


async def test_projects_are_listed_oldest_first(sessions: Sessions) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        later = await ProjectRepository(session).add(
            Project(owner_id=graph.user.id, title="Later", lightrag_workspace="ws-later")
        )
    async with sessions() as session:
        listed = await ProjectRepository(session).list_for_owner(graph.user.id)
    assert [p.id for p in listed] == [graph.project.id, later.id]


async def test_thesis_file_lookup_by_path(sessions: Sessions) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        files = ThesisFileRepository(session)
        for path in ["chapters/b.tex", "chapters/a.tex"]:
            await files.add(
                ThesisFile(
                    project_id=graph.project.id,
                    relative_path=path,
                    file_sha256=SHA,
                    content_type="tex",
                )
            )
    async with sessions() as session:
        files = ThesisFileRepository(session)
        found = await files.get_by_path(graph.project.id, "chapters/a.tex")
        assert found is not None and found.relative_path == "chapters/a.tex"
        assert await files.get_by_path(graph.project.id, "missing.tex") is None
        listed = await files.list_for_project(graph.project.id)
        assert [f.relative_path for f in listed] == ["chapters/a.tex", "chapters/b.tex"]


async def test_paper_lookup_and_ingest_status(sessions: Sessions) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        papers = PaperRepository(session)
        assert graph.paper.ingest_status == "PENDING"
        assert await papers.set_ingest_status(graph.paper.id, "FAILED", error="no text")
        assert not await papers.set_ingest_status(uuid.uuid4(), "FAILED")
    async with sessions() as session, session.begin():
        papers = PaperRepository(session)
        paper = await papers.get(graph.paper.id)
        assert paper is not None and (paper.ingest_status, paper.ingest_error) == (
            "FAILED",
            "no text",
        )
        # A later change clears the reason.
        assert await papers.set_ingest_status(graph.paper.id, "INDEXED", page_count=9)
    async with sessions() as session:
        papers = PaperRepository(session)
        paper = await papers.get_by_cite_key(graph.project.id, "smith2020")
        assert paper is not None and paper.ingest_status == "INDEXED"
        assert (paper.page_count, paper.ingest_error) == (9, None)
        assert await papers.get_by_cite_key(graph.project.id, "doe2021") is None
        assert [p.id for p in await papers.list_for_project(graph.project.id)] == [paper.id]


async def test_graph_status_is_set_apart_from_the_ingest_status(sessions: Sessions) -> None:
    graph = await seed(sessions)
    assert graph.paper.graph_status == "PENDING"
    async with sessions() as session, session.begin():
        papers = PaperRepository(session)
        assert await papers.set_ingest_status(graph.paper.id, "INDEXED", page_count=3)
        assert await papers.set_graph_status(graph.paper.id, "FAILED", error="the graph failed")
        assert not await papers.set_graph_status(uuid.uuid4(), "READY")
    async with sessions() as session, session.begin():
        papers = PaperRepository(session)
        paper = await papers.get(graph.paper.id)
        assert paper is not None
        assert (paper.ingest_status, paper.graph_status, paper.graph_error) == (
            "INDEXED", "FAILED", "the graph failed",
        )  # fmt: skip
        # A later change clears the reason.
        assert await papers.set_graph_status(graph.paper.id, "READY")
    async with sessions() as session:
        paper = await PaperRepository(session).get(graph.paper.id)
        assert paper is not None and (paper.graph_status, paper.graph_error) == ("READY", None)


async def test_chunks_are_listed_in_order_with_their_search_vector(sessions: Sessions) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        await PaperChunkRepository(session).add_all(
            [
                PaperChunk(
                    paper_id=graph.paper.id,
                    page_number=1 + index,
                    chunk_index=index,
                    content=f"Chunk number {index}",
                    embedding=vector(1.0),
                )
                for index in (2, 0, 1)
            ]
        )
    async with sessions() as session:
        chunks = await PaperChunkRepository(session).list_for_paper(graph.paper.id)
    assert [c.chunk_index for c in chunks] == [0, 1, 2]
    assert "chunk" in chunks[0].content_tsv


async def test_audit_run_completes(sessions: Sessions) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        runs = AuditRunRepository(session)
        run = await runs.get(graph.run.id)
        assert run is not None and run.status == "QUEUED"
        assert await runs.mark_running(run.id, otel_trace_id="trace-1")
        # The object already in the session follows the change.
        assert run.status == "RUNNING"
        assert await runs.mark_completed(run.id, {"claims": 3})
    async with sessions() as session:
        run = await AuditRunRepository(session).get(graph.run.id)
    assert run is not None
    assert run.status == "COMPLETED"
    assert run.otel_trace_id == "trace-1"
    assert run.metrics_summary == {"claims": 3}
    assert run.started_at is not None and run.completed_at is not None
    assert run.completed_at >= run.started_at


async def test_a_finished_audit_run_cannot_change_state(sessions: Sessions) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        runs = AuditRunRepository(session)
        assert await runs.mark_running(graph.run.id)
        assert not await runs.mark_running(graph.run.id)
        assert await runs.mark_completed(graph.run.id, {})
        # A message dead-lettered after the run finished must not mark it FAILED.
        assert not await runs.mark_failed(graph.run.id, "late")
        assert not await runs.mark_completed(uuid.uuid4(), {})
    async with sessions() as session:
        run = await AuditRunRepository(session).get(graph.run.id)
    assert run is not None and run.status == "COMPLETED"


@pytest.mark.parametrize("start_running", [False, True])
async def test_audit_run_fails_from_queued_or_running(
    sessions: Sessions, start_running: bool
) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        runs = AuditRunRepository(session)
        if start_running:
            assert await runs.mark_running(graph.run.id)
        assert await runs.mark_failed(graph.run.id, "worker crashed")
    async with sessions() as session:
        run = await AuditRunRepository(session).get(graph.run.id)
    assert run is not None
    assert run.status == "FAILED"
    assert run.metrics_summary == {"error": "worker crashed"}
    assert run.completed_at is not None


async def test_audit_runs_are_listed_newest_first(sessions: Sessions) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        newer = await AuditRunRepository(session).add(
            AuditRun(project_id=graph.project.id, triggered_by=graph.user.id, file_path="ch.tex")
        )
    async with sessions() as session:
        listed = await AuditRunRepository(session).list_for_project(graph.project.id)
    assert [r.id for r in listed] == [newer.id, graph.run.id]


async def test_claims_and_patches_of_a_run_in_document_order(sessions: Sessions) -> None:
    graph = await seed(sessions)  # one claim at line 10
    async with sessions() as session, session.begin():
        earlier = await ClaimAuditRepository(session).add(claim_audit(graph.run.id, line_start=2))
        patches = RevisionPatchRepository(session)
        late_patch = await patches.add(
            RevisionPatch(claim_audit_id=graph.claim.id, unified_diff="diff 10")
        )
        early_patch = await patches.add(
            RevisionPatch(claim_audit_id=earlier.id, unified_diff="diff 2")
        )
    other = await seed(sessions, "other@example.org")
    async with sessions() as session:
        claims = await ClaimAuditRepository(session).list_for_run(graph.run.id)
        listed = await RevisionPatchRepository(session).list_for_run(graph.run.id)
        assert await RevisionPatchRepository(session).list_for_run(other.run.id) == []
    assert [c.id for c in claims] == [earlier.id, graph.claim.id]
    assert [p.id for p in listed] == [early_patch.id, late_patch.id]
    assert listed[0].review_state == "PENDING"
    assert listed[0].candidate_citations == []


async def test_audit_events_in_order_and_the_next_seq(sessions: Sessions) -> None:
    graph = await seed(sessions)
    other = await seed(sessions, "other@example.org")
    async with sessions() as session, session.begin():
        events = AuditEventRepository(session)
        assert await events.next_seq(graph.run.id) == 0
        for seq in (1, 0, 2):
            await events.add(
                AuditEvent(
                    audit_run_id=graph.run.id, seq=seq, event_type="CACHE_HIT", payload={"seq": seq}
                )  # fmt: skip
            )
    async with sessions() as session:
        events = AuditEventRepository(session)
        assert [e.seq for e in await events.list_for_run(graph.run.id)] == [0, 1, 2]
        assert [e.seq for e in await events.list_for_run(graph.run.id, after=0)] == [1, 2]
        assert await events.next_seq(graph.run.id) == 3
        assert await events.next_seq(other.run.id) == 0
    with pytest.raises(IntegrityError):
        async with sessions() as session, session.begin():
            await AuditEventRepository(session).add(
                AuditEvent(audit_run_id=graph.run.id, seq=1, event_type="CACHE_HIT", payload={})
            )


async def test_patch_review_state(sessions: Sessions) -> None:
    graph = await seed(sessions)
    async with sessions() as session, session.begin():
        patches = RevisionPatchRepository(session)
        patch = await patches.add(RevisionPatch(claim_audit_id=graph.claim.id, unified_diff="d"))
        assert await patches.set_review_state(patch.id, "DISMISSED")
        assert not await patches.set_review_state(uuid.uuid4(), "ACCEPTED")
    async with sessions() as session:
        stored = await RevisionPatchRepository(session).get(patch.id)
    assert stored is not None and stored.review_state == "DISMISSED"
    assert stored.reviewed_at is not None
    async with sessions() as session, session.begin():
        patches = RevisionPatchRepository(session)
        assert await patches.set_review_state(patch.id, "PENDING")
        owned = await patches.get_for_owner(patch.id, graph.user.id)
        assert owned is not None and owned[1].id == graph.claim.id
        assert owned[0].review_state == "PENDING" and owned[0].reviewed_at is None
        assert await patches.get_for_owner(patch.id, uuid.uuid4()) is None


async def test_claim_cache_stores_replaces_and_is_scoped_by_project(sessions: Sessions) -> None:
    mine = await seed(sessions, "me@example.org")
    theirs = await seed(sessions, "them@example.org")
    fingerprint = "e" * 64
    async with sessions() as session, session.begin():
        cache = VerifiedClaimCacheRepository(session)
        first = await cache.store(mine.project.id, fingerprint, SHA, {"status": "SUPPORTED"})
    async with sessions() as session, session.begin():
        cache = VerifiedClaimCacheRepository(session)
        second = await cache.store(mine.project.id, fingerprint, SHA, {"status": "CONTRADICTED"})
    assert second.id == first.id
    assert second.cached_verdict == {"status": "CONTRADICTED"}
    assert second.verified_at > first.verified_at

    async with sessions() as session:
        cache = VerifiedClaimCacheRepository(session)
        hit = await cache.lookup(mine.project.id, fingerprint)
        assert hit is not None and hit.cached_verdict == {"status": "CONTRADICTED"}
        assert await cache.lookup(theirs.project.id, fingerprint) is None
        assert await cache.lookup(mine.project.id, "0" * 64) is None


async def test_author_memories_nearest_and_by_type(sessions: Sessions) -> None:
    mine = await seed(sessions, "me@example.org")
    theirs = await seed(sessions, "them@example.org")

    def memory(graph: Graph, memory_type: Any, content: str, *head: float) -> AuthorMemory:
        return AuthorMemory(
            project_id=graph.project.id,
            user_id=graph.user.id,
            memory_type=memory_type,
            content=content,
            embedding=vector(*head),
        )

    async with sessions() as session, session.begin():
        await AuthorMemoryRepository(session).add_all(
            [
                memory(mine, "STYLE_PREF", "far", 0.0, 1.0),
                memory(mine, "ADVISOR_RULE", "near", 1.0, 0.0),
                memory(mine, "STYLE_PREF", "middle", 1.0, 1.0),
                memory(theirs, "STYLE_PREF", "other project, identical", 1.0, 0.0),
            ]
        )
    async with sessions() as session:
        memories = AuthorMemoryRepository(session)
        nearest = await memories.nearest(mine.project.id, vector(1.0, 0.0))
        assert [(m.content, round(d, 3)) for m, d in nearest] == [
            ("near", 0.0),
            ("middle", 0.293),
            ("far", 1.0),
        ]
        suppressions = await memories.nearest(
            mine.project.id, vector(1.0, 0.0), limit=1, memory_type="STYLE_PREF"
        )
        assert [m.content for m, _ in suppressions] == ["middle"]
        listed = await memories.list_for_project(mine.project.id, "STYLE_PREF")
        assert [m.content for m in listed] == ["far", "middle"]
        assert len(await memories.list_for_project(mine.project.id)) == 3


async def test_suppressions_are_kept_once_per_author_project_and_claim(
    sessions: Sessions,
) -> None:
    mine = await seed(sessions, "me@example.org")
    theirs = await seed(sessions, "them@example.org")
    claim, other = "a" * 64, "b" * 64
    async with sessions() as session, session.begin():
        memories = AuthorMemoryRepository(session)
        first = await memories.remember_suppression(
            mine.project.id, mine.user.id, claim, "first", None
        )
        # Remembering again refreshes the one memory instead of adding another.
        again = await memories.remember_suppression(
            mine.project.id, mine.user.id, claim, "again", None
        )
        assert again.id == first.id and again.content == "again" and again.embedding is None
        await memories.remember_suppression(theirs.project.id, theirs.user.id, claim, "x", None)
        # A rule is matched by similarity and still needs its embedding.
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                rule = AuthorMemory(project_id=mine.project.id, user_id=mine.user.id,
                                    memory_type="ADVISOR_RULE", content="no vector")  # fmt: skip
                session.add(rule)
                await session.flush()
    async with sessions() as session, session.begin():
        memories = AuthorMemoryRepository(session)
        found = await memories.suppressions(mine.project.id, mine.user.id, [claim, other])
        assert list(found) == [claim] and found[claim].id == first.id
        # Scoped to the author and the project.
        assert await memories.suppressions(mine.project.id, theirs.user.id, [claim]) == {}
        assert await memories.suppressions(theirs.project.id, mine.user.id, [claim]) == {}
        assert [m.content for m in await memories.search_for_user(mine.user.id, "AGAIN")] == [
            "again"
        ]
        assert await memories.search_for_user(mine.user.id, "%") == []
        assert await memories.forget_suppression(mine.project.id, mine.user.id, claim) == 1
        assert await memories.forget_suppression(mine.project.id, mine.user.id, claim) == 0
        assert await memories.suppressions(mine.project.id, mine.user.id, [claim]) == {}
        assert len(await memories.suppressions(theirs.project.id, theirs.user.id, [claim])) == 1
