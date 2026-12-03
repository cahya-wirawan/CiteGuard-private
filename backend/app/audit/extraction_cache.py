"""The extraction cache (W2-13, TDD §3.6, §6.4): an unchanged chapter is not
sent to `claim_extractor` again.

The claim cache (`app.pipeline.cache`) already serves every claim whose text,
cite key and cited paper are unchanged, but the extractor runs once per audit
and is a model call too. `CachedExtractor` wraps it:

1. **Snapshot without a model.** `LatexChapterReader` calls latex-mcp itself
   (no agent): `parse_latex_section` with the request's project, file and
   section, and, when the request names a `.bib` file, `resolve_bibtex_key` for
   every key the sentences cite. Those are exactly the inputs the extractor
   reads through its two tools.
2. **Key.** `extraction_key` hashes the snapshot with the request (file,
   section, bib path) and the extractor's version: the hash of its prompt, the
   fast model's name and `EXTRACTION_FORMAT`. Any edit of the chapter (text,
   line numbers, cite keys, section titles), of a cited bib entry, of the
   prompt or of the model is a different key.
3. **Hit:** the stored `GroundedClaims` are returned and no model is called.
   **Miss:** the extractor runs, and its result is stored when the sentences it
   grounded its claims in are the snapshot's (otherwise the file changed during
   the run, or the model read another section, and nothing is stored).

Only the latest extraction of each chapter and section is kept per project:
storing one deletes the others. The `no-cache` profile skips the snapshot, the
lookup and the store. The extractor's output does not depend on any other
profile switch, so the other profiles share entries.
"""

import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol, cast

from citeguard_contracts import (
    PROJECT_HEADER,
    BibEntry,
    ExtractedClaim,
    ExtractedClaimBatch,
    RawSegment,
    switches,
)
from citeguard_contracts.ablation import PROFILE_HEADER
from google.adk.tools.mcp_tool.mcp_session_manager import create_mcp_http_client
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.claim_extractor import (
    BIB_TOOL,
    PARSE_TOOL,
    PROMPT,
    ExtractionError,
    ExtractionRequest,
    GroundedClaims,
)
from app.agents.mcp import McpEndpoint, tool_result
from app.db.repositories import ExtractionCacheRepository

logger = logging.getLogger(__name__)

# Bump when grounding or the stored format changes, so older entries miss.
EXTRACTION_FORMAT: Final = 1
MAX_TOOL_ERROR: Final = 200


# The extractor without the cache: `ClaimExtraction.extract_uncached`.
Extract = Callable[[ExtractionRequest], Awaitable[GroundedClaims]]


@dataclass(frozen=True)
class ChapterSnapshot:
    """What the extractor would read: the chapter's sentences and, with a bib
    file, the entry of each cited key (`None` for a key the file lacks)."""

    segments: tuple[RawSegment, ...]
    bib: Mapping[str, BibEntry | None] = field(default_factory=dict)


class ChapterReader(Protocol):
    async def snapshot(self, request: ExtractionRequest) -> ChapterSnapshot: ...


def extractor_version(model_name: str) -> str:
    """The extractor's identity in the key: its prompt, model and format."""
    prompt = hashlib.sha256(PROMPT.encode("utf-8")).hexdigest()
    return f"{EXTRACTION_FORMAT}:{prompt}:{model_name}"


def _segment_identity(segments: tuple[RawSegment, ...]) -> list[dict[str, Any]]:
    # Ordered and de-duplicated as ground_claims does it.
    unique = {(s.line_start, s.line_end, s.text): s for s in segments}
    return [s.model_dump(mode="json") for s in unique.values()]


def extraction_key(request: ExtractionRequest, snapshot: ChapterSnapshot, version: str) -> str:
    material = {
        "version": version,
        "file_path": request.file_path.strip(),
        "section_heading": request.section_heading,
        "bib_path": request.bib_path,
        "segments": _segment_identity(snapshot.segments),
        "bib": {
            key: entry.model_dump(mode="json") if entry is not None else None
            for key, entry in sorted(snapshot.bib.items())
        },
    }
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def cited_keys(segments: tuple[RawSegment, ...]) -> list[str]:
    """The distinct keys the sentences cite, in order of first citation."""
    return list(dict.fromkeys(key for segment in segments for key in segment.cite_keys))


# --- reading the chapter through latex-mcp -------------------------------------------


def _error_text(result: CallToolResult) -> str:
    text = " ".join(part.text for part in result.content if isinstance(part, TextContent))
    return " ".join(text.split())[:MAX_TOOL_ERROR] or "no details"


def _first_leaf(group: BaseExceptionGroup[ExtractionError]) -> ExtractionError:
    first = group.exceptions[0]
    return _first_leaf(first) if isinstance(first, BaseExceptionGroup) else first


class LatexChapterReader:
    """Calls latex-mcp directly, with the service token and the run's scope
    headers, in one MCP session per snapshot."""

    def __init__(self, endpoint: McpEndpoint) -> None:
        self.endpoint = endpoint

    async def snapshot(self, request: ExtractionRequest) -> ChapterSnapshot:
        try:
            return await self._read(request)
        except BaseExceptionGroup as group:
            # The MCP client's task group wraps what is raised inside the session.
            found = group.subgroup(ExtractionError)
            if found is None:
                raise
            raise _first_leaf(found) from None

    async def _read(self, request: ExtractionRequest) -> ChapterSnapshot:
        headers = {
            "Authorization": f"Bearer {self.endpoint.token}",
            PROJECT_HEADER: str(request.project_id),
            PROFILE_HEADER: request.ablation_profile.value,
        }
        factory = self.endpoint.httpx_client_factory or create_mcp_http_client
        # ADK types the factory with httpx; the MCP SDK it runs on takes httpx2.
        client = cast(Any, factory(headers=headers))
        async with (
            client,
            streamable_http_client(self.endpoint.url, http_client=client) as streams,
            ClientSession(streams[0], streams[1]) as session,
        ):
            await session.initialize()
            project = str(request.project_id)
            arguments: dict[str, Any] = {"project_id": project, "file_path": request.file_path}
            if request.section_heading is not None:
                arguments["section_heading"] = request.section_heading
            parsed = await session.call_tool(PARSE_TOOL, arguments)
            segments = self._segments(parsed)
            bib: dict[str, BibEntry | None] = {}
            if request.bib_path is not None:
                for key in cited_keys(segments):
                    found = await session.call_tool(
                        BIB_TOOL, {"project_id": project, "bib_path": request.bib_path,
                                   "cite_key": key},
                    )  # fmt: skip
                    bib[key] = self._bib_entry(found)
        return ChapterSnapshot(segments, bib)

    @staticmethod
    def _segments(result: object) -> tuple[RawSegment, ...]:
        if not isinstance(result, CallToolResult):
            raise ExtractionError(f"{PARSE_TOOL} gave no result")
        if result.is_error:
            raise ExtractionError(f"{PARSE_TOOL} failed: {_error_text(result)}")
        items = tool_result(result.model_dump(mode="json", by_alias=True))
        if not isinstance(items, list):
            raise ExtractionError(f"{PARSE_TOOL} returned no sentence list")
        try:
            return tuple(RawSegment.model_validate(item) for item in items)
        except ValidationError as error:
            raise ExtractionError(f"{PARSE_TOOL} returned malformed sentences") from error

    @staticmethod
    def _bib_entry(result: object) -> BibEntry | None:
        if not isinstance(result, CallToolResult) or result.is_error:
            return None
        payload = tool_result(result.model_dump(mode="json", by_alias=True))
        try:
            return BibEntry.model_validate(payload)
        except ValidationError:
            return None


# --- the cache -----------------------------------------------------------------------


class CachedExtraction(BaseModel):
    """What `extraction_cache.extraction` holds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal[1] = 1
    batch: ExtractedClaimBatch
    dropped: list[ExtractedClaim]
    segments: list[RawSegment]

    @classmethod
    def of(cls, grounded: GroundedClaims) -> "CachedExtraction":
        return cls(batch=grounded.batch, dropped=grounded.dropped, segments=list(grounded.segments))

    def grounded(self) -> GroundedClaims:
        return GroundedClaims(self.batch, self.dropped, tuple(self.segments))


class ExtractionCache(Protocol):
    async def lookup(self, project_id: uuid.UUID, key: str) -> GroundedClaims | None: ...

    async def store(
        self, project_id: uuid.UUID, key: str, request: ExtractionRequest, grounded: GroundedClaims
    ) -> None: ...


def _parse(project_id: uuid.UUID, payload: object) -> GroundedClaims | None:
    try:
        return CachedExtraction.model_validate(payload).grounded()
    except ValidationError:
        logger.warning("ignoring an unreadable extraction cache entry (project %s)", project_id)
        return None


class SqlExtractionCache:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def lookup(self, project_id: uuid.UUID, key: str) -> GroundedClaims | None:
        async with self.sessions() as session:
            entry = await ExtractionCacheRepository(session).lookup(project_id, key)
            return None if entry is None else _parse(project_id, entry.extraction)

    async def store(
        self, project_id: uuid.UUID, key: str, request: ExtractionRequest, grounded: GroundedClaims
    ) -> None:
        payload = CachedExtraction.of(grounded).model_dump(mode="json")
        async with self.sessions() as session, session.begin():
            await ExtractionCacheRepository(session).store(
                project_id, key, request.file_path, request.section_heading, payload
            )


class MemoryExtractionCache:
    """Entries as JSON text, like a database row; one per chapter and section."""

    def __init__(self) -> None:
        self.entries: dict[tuple[uuid.UUID, str], tuple[str, str | None, str]] = {}

    async def lookup(self, project_id: uuid.UUID, key: str) -> GroundedClaims | None:
        entry = self.entries.get((project_id, key))
        return None if entry is None else _parse(project_id, json.loads(entry[2]))

    async def store(
        self, project_id: uuid.UUID, key: str, request: ExtractionRequest, grounded: GroundedClaims
    ) -> None:
        chapter = (request.file_path, request.section_heading)
        for old in [k for k, v in self.entries.items() if k[0] == project_id and v[:2] == chapter]:
            del self.entries[old]
        payload = CachedExtraction.of(grounded).model_dump_json()
        self.entries[(project_id, key)] = (*chapter, payload)


class CachedExtractor:
    """`Extractor` with the extraction cache in front of it."""

    def __init__(
        self, inner: Extract, reader: ChapterReader, cache: ExtractionCache, version: str
    ) -> None:
        self.inner = inner
        self.reader = reader
        self.cache = cache
        self.version = version

    async def extract(self, request: ExtractionRequest) -> GroundedClaims:
        if not switches(request.ablation_profile).claim_cache:
            return await self.inner(request)
        snapshot = await self.reader.snapshot(request)
        key = extraction_key(request, snapshot, self.version)
        cached = await self.cache.lookup(request.project_id, key)
        if cached is not None:
            logger.info("extraction of %s served from the cache", request.file_path)
            return cached
        grounded = await self.inner(request)
        if _segment_identity(grounded.segments) == _segment_identity(snapshot.segments):
            await self.cache.store(request.project_id, key, request, grounded)
        else:
            logger.warning(
                "not caching the extraction of %s: the extractor read other sentences "
                "than the snapshot (the file changed during the run, or another section)",
                request.file_path,
            )
        return grounded
