"""Long-term memory: `CiteGuardMemoryService` over `author_memories` (TDD §6.4).

The memory that exists so far is the **remembered exception** (W3-05). When the
author dismisses a patch with "Remember this exception", `review_patch` writes a
`SUPPRESSION` memory naming the claim by its fingerprint,
`sha256(norm_claim || cite_key || doc_sha256)`, the claim cache key. The next
audit of the project by the same author marks a finding on a claim with that
fingerprint as suppressed: the claim is still audited and its verdict stored as
found, but it is shown as remembered, its patch is stored already dismissed and
no `PATCH_READY` is sent. Matching is exact and needs no model, so a suppression
is explainable: it holds while the sentence (in quote normal form), the cite key
and the cited PDF stay the same, and a change of any of them makes the claim a
new one whose finding is raised again.

Suppressions are applied by the audit worker (`ChapterAuditor`), not by an
agent: no agent has a memory tool, so no model decides to hide a finding, and the
least-privilege tool lists of TDD §3.2 stay as they are.

The class implements ADK's `BaseMemoryService` so that the memory has the
interface the framework expects: `search_memory` finds an author's memories by a
case-insensitive substring of their content, `delete_memory` forgets one.
`add_session_to_memory` stores nothing: a memory is written only by an explicit
decision of the author, never derived from a session's events.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from citeguard_contracts import ReviewState
from google.adk.memory.base_memory_service import BaseMemoryService, SearchMemoryResponse
from google.adk.memory.memory_entry import MemoryEntry
from google.genai import types
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AuthorMemory, ClaimAudit, RevisionPatch
from app.db.repositories import AuthorMemoryRepository, RevisionPatchRepository

if TYPE_CHECKING:
    from google.adk.sessions.session import Session

MAX_CLAIM_IN_CONTENT = 300


@dataclass(frozen=True)
class Suppression:
    """A remembered exception as the audit applies it."""

    memory_id: uuid.UUID
    remembered_at: datetime


def suppression_content(claim: ClaimAudit) -> str:
    """The memory in words, for the list of remembered exceptions."""
    text = claim.claim_text
    if len(text) > MAX_CLAIM_IN_CONTENT:
        text = text[: MAX_CLAIM_IN_CONTENT - 1] + "…"
    finding = claim.status.replace("_", " ").lower()
    if claim.verdict_payload.get("ungrounded"):
        finding = "ungrounded"
    return (
        f"Remembered exception: the {finding} finding on [{claim.cite_key}] "
        f"(lines {claim.line_start}-{claim.line_end}) is not raised again while the "
        f'sentence, the cite key and the cited PDF stay the same. Sentence: "{text}"'
    )


def is_finding(status: str, ungrounded: bool) -> bool:
    """What a suppression can hide: anything but a grounded SUPPORTED verdict."""
    return ungrounded or status != "SUPPORTED"


async def review_patch(
    session: AsyncSession,
    patch: RevisionPatch,
    claim: ClaimAudit,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    state: ReviewState,
    remember: bool | None,
) -> bool:
    """Records the author's review of a patch and keeps their memory in step with
    it, in the caller's transaction. Returns whether the claim is remembered.

    - `DISMISSED` with `remember=True` remembers the claim as an exception;
      with `remember=False` forgets it and keeps the dismissal; with `None`
      leaves the memory as it is.
    - `ACCEPTED` or `PENDING` forgets it: accepting the fix or undoing the
      dismissal says the finding was not a false positive after all.
    """
    if remember and state != "DISMISSED":
        raise ValueError("only a dismissed patch can be remembered")
    await RevisionPatchRepository(session).set_review_state(patch.id, state)
    memories = AuthorMemoryRepository(session)
    fingerprint = claim.claim_fingerprint
    if state == "DISMISSED" and remember:
        await memories.remember_suppression(
            project_id, user_id, fingerprint, suppression_content(claim), claim.id
        )
        return True
    if state != "DISMISSED" or remember is False:
        await memories.forget_suppression(project_id, user_id, fingerprint)
        return False
    return fingerprint in await memories.suppressions(project_id, user_id, [fingerprint])


def _entry(memory: AuthorMemory) -> MemoryEntry:
    return MemoryEntry(
        id=str(memory.id),
        author="author",
        timestamp=memory.created_at.isoformat(),
        content=types.Content(role="user", parts=[types.Part(text=memory.content)]),
        custom_metadata={
            "project_id": str(memory.project_id),
            "memory_type": memory.memory_type,
            "claim_fingerprint": memory.claim_fingerprint,
        },
    )


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


class CiteGuardMemoryService(BaseMemoryService):
    """The author's long-term memory in `author_memories`. ADK's `user_id` is the
    author's user ID (the session's user, TDD §6.4); `app_name` is not part of
    the scope, because a memory belongs to the author and their project."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def add_session_to_memory(self, session: "Session") -> None:
        """Stores nothing: memories come from the author's decisions only."""
        return None

    async def search_memory(
        self, *, app_name: str, user_id: str, query: str
    ) -> SearchMemoryResponse:
        author = _uuid(user_id)
        if author is None or not query.strip():
            return SearchMemoryResponse()
        async with self.sessions() as session:
            found = await AuthorMemoryRepository(session).search_for_user(author, query.strip())
        return SearchMemoryResponse(memories=[_entry(m) for m in found])

    async def delete_memory(
        self, *, app_name: str, user_id: str, memory_id: str | None = None
    ) -> None:
        author, memory = _uuid(user_id), _uuid(memory_id)
        if author is None or memory is None:
            return
        async with self.sessions() as session, session.begin():
            row = await session.get(AuthorMemory, memory)
            if row is not None and row.user_id == author:
                await session.delete(row)

    async def suppressions(
        self, project_id: uuid.UUID, user_id: uuid.UUID, claim_fingerprints: Sequence[str]
    ) -> dict[str, Suppression]:
        """The author's remembered exceptions among these claims, by fingerprint."""
        async with self.sessions() as session:
            found = await AuthorMemoryRepository(session).suppressions(
                project_id, user_id, claim_fingerprints
            )
        return {fp: Suppression(m.id, m.created_at) for fp, m in found.items()}
