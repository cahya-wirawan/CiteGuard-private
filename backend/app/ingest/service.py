"""One paper's ingestion: from `IngestPaperRequested` to `paper_chunks` rows.

    1. wait briefly for the papers row (the upload publishes before it commits);
    2. read the PDF from the paper storage and check its SHA-256, or, for a paper
       approved from a chapter's bibliography (`source_url`, W4-01), download it
       into the download storage (`app.ingest.download`) and record its hash;
    3. parse it (Docling), find hidden words (pdfplumber) and remove them;
    4. chunk, embed, and in one transaction replace the paper's chunks;
    5. build the paper's knowledge graph (LightRAG and the typed Neo4j nodes,
       `app.graph.indexer`), then set `ingest_status = 'INDEXED'`.

Without a graph indexer (tests of the earlier steps) step 5 only sets the status.

Errors fall in two groups. `PermanentIngestError` (wrong hash, missing file, a PDF
Docling cannot convert, no text, a download refused or answered 404) will not go
away on a retry: the worker marks the paper `FAILED` and dead-letters the message
at once. Anything else (database,
LiteLLM, Neo4j) is retried by redelivery; the worker marks the paper `FAILED` only on the
last delivery.
"""

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from citeguard_contracts import IngestPaperRequested
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Paper, PaperChunk
from app.db.repositories import PaperRepository
from app.embeddings import Embedder
from app.ingest.chunking import chunk_blocks
from app.ingest.download import DownloadFailed
from app.ingest.parsing import PdfParser, UnparseablePdf
from app.ingest.visibility import FilterReport, VisibilityRules, find_words, remove_hidden

logger = logging.getLogger(__name__)

# The upload route publishes the message before its transaction commits, so a
# fast worker can see the message before the row (TDD §7.2).
ROW_WAIT_SECONDS = 10.0
ROW_POLL_SECONDS = 0.5
# The longest failure reason stored in papers.ingest_error.
MAX_REASON = 500


class PermanentIngestError(Exception):
    """The paper cannot be ingested, however often the message is retried."""


class GraphIndexer(Protocol):
    async def index(self, paper: Paper, chunks: Sequence[PaperChunk]) -> Any: ...


class Downloader(Protocol):
    """Downloads a PDF to a path and returns its SHA-256 (`PdfDownloader`)."""

    async def __call__(self, url: str, target: Path) -> str: ...


class Outcome(StrEnum):
    INDEXED = "indexed"
    ALREADY_INDEXED = "already_indexed"
    NO_ROW = "no_row"


@dataclass(frozen=True)
class IngestResult:
    outcome: Outcome
    chunks: int = 0
    pages: int = 0
    hidden: FilterReport | None = None
    seconds: dict[str, float] | None = None
    graph: Any = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class IngestService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        storage_dir: Path,
        parser: PdfParser,
        embedder: Embedder,
        rules: VisibilityRules | None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        row_wait_seconds: float = ROW_WAIT_SECONDS,
        graph: GraphIndexer | None = None,
        download_dir: Path | None = None,
        downloader: Downloader | None = None,
    ) -> None:
        self.sessions = sessions
        self.storage_dir = storage_dir
        # Where downloaded PDFs go (W4-01); without both, a message with a
        # source_url fails.
        self.download_dir = download_dir
        self.downloader = downloader
        self.parser = parser
        self.embedder = embedder
        # None turns the visibility check off (the `unsanitized` ablation).
        self.rules = rules
        self._sleep = sleep
        self._row_wait_seconds = row_wait_seconds
        self.graph = graph
        # Docling is CPU-bound and its converter is not documented as thread-safe:
        # one paper is parsed at a time, while others wait for LiteLLM or the database.
        self._parse_lock = asyncio.Lock()

    async def _paper(self, paper_id: uuid.UUID) -> Paper | None:
        waited = 0.0
        while True:
            async with self.sessions() as session:
                paper = await PaperRepository(session).get(paper_id)
            if paper is not None or waited >= self._row_wait_seconds:
                return paper
            await self._sleep(ROW_POLL_SECONDS)
            waited += ROW_POLL_SECONDS

    async def ingest(self, request: IngestPaperRequested) -> IngestResult:
        paper = await self._paper(request.paper_id)
        if paper is None:
            return IngestResult(Outcome.NO_ROW)
        if paper.project_id != request.project_id or (
            paper.doc_sha256 != request.doc_sha256
            if request.source_url is None
            else paper.source_url != request.source_url
        ):
            raise PermanentIngestError("the message does not match the papers row")
        if paper.ingest_status == "INDEXED":
            # Redelivered after the chunks were committed but before the ack.
            return IngestResult(Outcome.ALREADY_INDEXED)

        seconds: dict[str, float] = {}
        if request.source_url is None:
            path = self.storage_dir / request.pdf_path
            if not path.is_file():
                raise PermanentIngestError(f"no PDF at {request.pdf_path} in the paper storage")
            if await asyncio.to_thread(sha256_file, path) != request.doc_sha256:
                raise PermanentIngestError("the stored PDF does not match doc_sha256")
        else:
            started = time.perf_counter()
            path = await self._downloaded(paper, request.source_url, request.pdf_path)
            seconds["download"] = time.perf_counter() - started

        started = time.perf_counter()
        async with self._parse_lock:
            try:
                parsed = await asyncio.to_thread(self.parser.parse, path)
            except UnparseablePdf as error:
                raise PermanentIngestError(str(error)) from error
        seconds["parse"] = time.perf_counter() - started

        blocks = parsed.blocks
        report: FilterReport | None = None
        if self.rules is not None:
            started = time.perf_counter()
            pages = await asyncio.to_thread(find_words, path, self.rules)
            blocks, report = remove_hidden(blocks, pages)
            seconds["visibility"] = time.perf_counter() - started

        chunks = chunk_blocks(blocks)
        if not chunks:
            raise PermanentIngestError("the PDF has no extractable text (a scan without OCR?)")
        started = time.perf_counter()
        vectors = await self.embedder.embed([chunk.text for chunk in chunks])
        seconds["embed"] = time.perf_counter() - started

        rows = [
            PaperChunk(
                paper_id=paper.id,
                page_number=chunk.page,
                chunk_index=chunk.index,
                content=chunk.text,
                embedding=vector,
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        async with self.sessions() as session, session.begin():
            await session.execute(delete(PaperChunk).where(PaperChunk.paper_id == paper.id))
            session.add_all(rows)

        # The paper stays PENDING until its graph exists: a failure here is
        # retried by redelivery, which replaces the chunks and redoes the graph.
        graph: Any = None
        if self.graph is not None:
            started = time.perf_counter()
            graph = await self.graph.index(paper, rows)
            seconds["graph"] = time.perf_counter() - started
        async with self.sessions() as session, session.begin():
            await PaperRepository(session).set_ingest_status(
                paper.id, "INDEXED", page_count=parsed.pages
            )
        return IngestResult(
            Outcome.INDEXED,
            chunks=len(chunks),
            pages=parsed.pages,
            hidden=report,
            seconds=seconds,
            graph=graph,
        )

    async def _downloaded(self, paper: Paper, url: str, pdf_path: str) -> Path:
        """The paper's downloaded PDF: downloaded now, or kept from an earlier
        delivery when its hash still matches the row."""
        if self.download_dir is None or self.downloader is None:
            raise PermanentIngestError("this ingest worker does not download PDFs")
        path = self.download_dir / pdf_path
        if paper.doc_sha256 is not None and path.is_file():
            if await asyncio.to_thread(sha256_file, path) == paper.doc_sha256:
                return path
        try:
            digest = await self.downloader(url, path)
        except DownloadFailed as error:
            if error.permanent:
                raise PermanentIngestError(f"The PDF could not be downloaded: {error}") from error
            raise
        async with self.sessions() as session, session.begin():
            await PaperRepository(session).set_doc_sha256(paper.id, digest)
        paper.doc_sha256 = digest
        return path

    async def mark_failed(self, paper_id: uuid.UUID, reason: str) -> None:
        """`reason` is shown to the author in the corpus view: a sentence about
        the PDF, never an exception's text from a dependency."""
        async with self.sessions() as session, session.begin():
            await PaperRepository(session).set_ingest_status(
                paper_id, "FAILED", error=reason[:MAX_REASON]
            )
