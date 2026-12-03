"""The claim cache behind `cache_router` and `cache_writer` (TDD §6.4).

`ClaimCache` is what the nodes need; `SqlClaimCache` is the real one on
`verified_claim_cache`, and `MemoryClaimCache` serves tests and scripts that run
without a database. An entry that no longer parses as a `CachedResult` (written
by an older format) is treated as a miss and overwritten by the next store.
"""

import json
import logging
import uuid
from typing import Protocol

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.repositories import VerifiedClaimCacheRepository
from app.pipeline.state import CachedResult

logger = logging.getLogger(__name__)


class ClaimCache(Protocol):
    async def lookup(self, project_id: uuid.UUID, fingerprint: str) -> CachedResult | None: ...

    async def store(
        self, project_id: uuid.UUID, fingerprint: str, doc_sha256: str, result: CachedResult
    ) -> None: ...


def _parse(project_id: uuid.UUID, fingerprint: str, payload: object) -> CachedResult | None:
    try:
        return CachedResult.model_validate(payload)
    except ValidationError:
        logger.warning(
            "ignoring an unreadable claim cache entry (project %s, fingerprint %s)",
            project_id,
            fingerprint,
        )
        return None


class SqlClaimCache:
    """Each call is its own short transaction, so a claim's cache entry is
    visible to the other claims of the run as soon as it is written."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def lookup(self, project_id: uuid.UUID, fingerprint: str) -> CachedResult | None:
        async with self.sessions() as session:
            entry = await VerifiedClaimCacheRepository(session).lookup(project_id, fingerprint)
            if entry is None:
                return None
            return _parse(project_id, fingerprint, entry.cached_verdict)

    async def store(
        self, project_id: uuid.UUID, fingerprint: str, doc_sha256: str, result: CachedResult
    ) -> None:
        async with self.sessions() as session, session.begin():
            await VerifiedClaimCacheRepository(session).store(
                project_id, fingerprint, doc_sha256, result.model_dump(mode="json")
            )


class MemoryClaimCache:
    """Keeps entries as JSON text, so what is read back went through the same
    serialisation as a database row."""

    def __init__(self) -> None:
        self.entries: dict[tuple[uuid.UUID, str], tuple[str, str]] = {}

    async def lookup(self, project_id: uuid.UUID, fingerprint: str) -> CachedResult | None:
        entry = self.entries.get((project_id, fingerprint))
        if entry is None:
            return None
        return _parse(project_id, fingerprint, json.loads(entry[1]))

    async def store(
        self, project_id: uuid.UUID, fingerprint: str, doc_sha256: str, result: CachedResult
    ) -> None:
        self.entries[(project_id, fingerprint)] = (doc_sha256, result.model_dump_json())
