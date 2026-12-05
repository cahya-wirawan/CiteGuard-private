"""The knowledge-graph step of ingestion (TDD §5.1, §5.2), run after a paper's chunks
are committed and before the paper is marked `INDEXED`:

    1. insert the chunks into the project's LightRAG workspace (entity extraction
       with MODEL_FAST, entity and relation vectors, LightRAG's Neo4j graph);
    2. extract the reported results from the chunks (MODEL_FAST, strict schema);
    3. find the CITES edges between this paper and the project's other papers;
    4. write the typed nodes and edges, then recompute the project's CONTRADICTS edges.

Every step is idempotent, so a redelivered message after a failure redoes the
paper's graph without duplicating it. Writes to one project's typed graph are
serialised, because the CITES and CONTRADICTS steps read the other papers' nodes.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Paper, PaperChunk, Project
from app.graph.citations import PaperIdentity, SearchableText, cited_by, mentions
from app.graph.lightrag_index import LightRagIndex
from app.graph.metrics import MetricExtractor
from app.graph.store import ChunkNode, GraphStore, PaperNode


@dataclass(frozen=True)
class GraphResult:
    results: int
    cites: int
    cited_by: int
    contradictions: int


class KnowledgeGraphIndexer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        lightrag: LightRagIndex,
        extractor: MetricExtractor,
        store: GraphStore,
    ) -> None:
        self.sessions = sessions
        self.lightrag = lightrag
        self.extractor = extractor
        self.store = store
        self._locks: dict[str, asyncio.Lock] = {}

    async def index(self, paper: Paper, chunks: Sequence[PaperChunk]) -> GraphResult:
        async with self.sessions() as session:
            workspace = await session.scalar(
                select(Project.lightrag_workspace).where(Project.id == paper.project_id)
            )
        if workspace is None:
            raise LookupError(f"project {paper.project_id} does not exist")
        ordered = sorted(chunks, key=lambda chunk: chunk.chunk_index)

        await self.lightrag.insert_paper(workspace, paper.id, [c.content for c in ordered])
        facts = await self.extractor.extract(
            [(chunk.chunk_index, chunk.content) for chunk in ordered], paper.title
        )

        lock = self._locks.setdefault(workspace, asyncio.Lock())
        async with lock:
            others, texts = await self._other_papers(paper)
            own_text = SearchableText.of("\n".join(chunk.content for chunk in ordered))
            cites = cited_by(own_text, others)
            identity = PaperIdentity(str(paper.id), paper.title, paper.doi)
            citing = [pid for pid, text in texts.items() if mentions(text, identity)]

            # The ingest service records a downloaded PDF's hash before indexing.
            assert paper.doc_sha256 is not None
            results = await self.store.write_paper(
                workspace,
                PaperNode(
                    paper_id=paper.id,
                    project_id=paper.project_id,
                    doc_sha256=paper.doc_sha256,
                    cite_key=paper.cite_key,
                    title=paper.title,
                    year=paper.pub_year,
                    doi=paper.doi,
                ),
                [ChunkNode(c.id, c.page_number, c.chunk_index) for c in ordered],
                facts,
            )
            await self.store.set_citations(workspace, paper.id, cites, citing)
            contradictions = await self.store.refresh_contradictions(workspace)
        return GraphResult(results, len(cites), len(citing), contradictions)

    async def _other_papers(
        self, paper: Paper
    ) -> tuple[list[PaperIdentity], dict[str, SearchableText]]:
        """The project's other papers, and the text of those that have chunks."""
        async with self.sessions() as session:
            rows = await session.execute(
                select(Paper.id, Paper.title, Paper.doi).where(
                    Paper.project_id == paper.project_id, Paper.id != paper.id
                )
            )
            identities = [PaperIdentity(str(pid), title, doi) for pid, title, doi in rows]
            text_rows = await session.execute(
                select(
                    PaperChunk.paper_id,
                    # string_agg(content, E'\n' ORDER BY chunk_index)
                    func.string_agg(
                        PaperChunk.content,
                        aggregate_order_by(literal("\n"), PaperChunk.chunk_index),
                    ),
                )
                .join(Paper, Paper.id == PaperChunk.paper_id)
                .where(Paper.project_id == paper.project_id, Paper.id != paper.id)
                .group_by(PaperChunk.paper_id)
            )
            texts = {str(pid): SearchableText.of(text) for pid, text in text_rows}
        return identities, texts
