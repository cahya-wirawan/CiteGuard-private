"""Read-only access to `projects`, `papers` and `paper_chunks` (TDD §4.2, §5.0).

Every connection runs with `default_transaction_read_only=on`, so this server
cannot change the corpus even through a bug: writes belong to the ingest worker.
Every query names the project, and chunks are reached only through a paper of
that project.

Retrieval for `search_paper_chunks` (one cited paper at a time):

- **Lexical**: Okapi BM25 (`BM25_K1`, `BM25_B`) over the paper's chunks, with
  the lexemes of PostgreSQL's `english` configuration, the one that builds
  `content_tsv`. Term frequency is the number of positions a lexeme has in the
  chunk's `tsvector`, chunk length the sum of those, and N, df and the average
  length are counted over the cited paper's chunks. A rare lexeme such as a
  number (`81.4`, `3e-5`) therefore outweighs common words. The query's lexemes
  are OR-ed, so a chunk need not contain all of them.
- **Dense**: exact cosine distance between the query vector and every chunk
  `embedding` of the paper. The HNSW index is not used here: filtered by paper it
  can return fewer than the requested rows, and one paper has few enough chunks
  for an exact scan.
- **Fusion**: Reciprocal Rank Fusion, `score = sum(1 / (RRF_K + rank))` over the
  lists a chunk appears in, ranks from 1, the first CANDIDATES of each list. In
  `dense-only` mode (the retrieval ablation, docs/EVALUATION.md) only the dense
  list is fused, so the score keeps the same scale.
"""

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import asyncpg

RRF_K = 60
CANDIDATES = 50
BM25_K1 = 1.2
BM25_B = 0.75

PAPER_COLUMNS = "id, cite_key, doc_sha256, ingest_status"

LEXICAL_SQL = """
WITH postings AS (
    SELECT c.id, c.chunk_index, u.lexeme,
           coalesce(array_length(u.positions, 1), 1)::float8 AS tf
    FROM paper_chunks c CROSS JOIN LATERAL unnest(c.content_tsv) AS u
    WHERE c.paper_id = $1
),
lengths AS (SELECT id, sum(tf) AS len FROM postings GROUP BY id),
stats AS (
    SELECT (SELECT count(*) FROM paper_chunks WHERE paper_id = $1)::float8 AS n,
           coalesce((SELECT avg(len) FROM lengths), 1) AS avglen
),
terms AS (SELECT DISTINCT unnest(tsvector_to_array(to_tsvector('english', $2))) AS lexeme),
hits AS (SELECT p.* FROM postings p JOIN terms USING (lexeme)),
df AS (SELECT lexeme, count(*)::float8 AS df FROM hits GROUP BY lexeme)
SELECT h.id
FROM hits h JOIN df USING (lexeme) JOIN lengths USING (id) CROSS JOIN stats s
GROUP BY h.id, h.chunk_index
ORDER BY sum(
    ln(1 + (s.n - df.df + 0.5) / (df.df + 0.5))
    * h.tf * ($4 + 1) / (h.tf + $4 * (1 - $5 + $5 * lengths.len / s.avglen))
) DESC, h.chunk_index
LIMIT $3
"""

DENSE_SQL = """
WITH chunks AS MATERIALIZED (
    SELECT id, chunk_index, embedding FROM paper_chunks WHERE paper_id = $1
)
SELECT id FROM chunks
ORDER BY embedding <=> $2::text::vector, chunk_index
LIMIT $3
"""


@dataclass(frozen=True)
class PaperRow:
    id: uuid.UUID
    cite_key: str
    # None while a downloaded paper (W4-01) waits for its PDF.
    doc_sha256: str | None
    ingest_status: str


@dataclass(frozen=True)
class ChunkRow:
    id: uuid.UUID
    page_number: int
    chunk_index: int
    content: str


@dataclass(frozen=True)
class ChunkSource:
    paper_id: uuid.UUID
    cite_key: str
    doc_sha256: str
    page_number: int


def pg_dsn(url: str) -> str:
    """DATABASE_URL may carry SQLAlchemy's driver suffix (`postgresql+asyncpg://`)."""
    scheme, sep, rest = url.partition("://")
    return f"{scheme.split('+', 1)[0]}{sep}{rest}"


def rrf(rankings: Sequence[Sequence[uuid.UUID]], k: int = RRF_K) -> list[tuple[uuid.UUID, float]]:
    """Fused (chunk id, score), best first; ties keep the order of first appearance."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: -item[1])


def _paper(record: Any) -> PaperRow:
    return PaperRow(record["id"], record["cite_key"], record["doc_sha256"], record["ingest_status"])


class CorpusStore:
    """A lazily opened, read-only asyncpg pool."""

    def __init__(self, database_url: str, max_size: int = 5) -> None:
        self._dsn = pg_dsn(database_url)
        self._max_size = max_size
        self._pool: asyncpg.Pool | None = None
        self._lock = asyncio.Lock()

    async def pool(self) -> asyncpg.Pool:
        async with self._lock:
            if self._pool is None:
                self._pool = await asyncpg.create_pool(
                    self._dsn,
                    min_size=0,
                    max_size=self._max_size,
                    command_timeout=15,
                    server_settings={
                        "default_transaction_read_only": "on",
                        "application_name": "corpus-rag-mcp",
                    },
                )
            return self._pool

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def paper_by_cite_key(self, project_id: uuid.UUID, cite_key: str) -> PaperRow | None:
        record = await (await self.pool()).fetchrow(
            f"SELECT {PAPER_COLUMNS} FROM papers WHERE project_id = $1 AND cite_key = $2",
            project_id,
            cite_key,
        )
        return _paper(record) if record else None

    async def paper_by_sha256(self, project_id: uuid.UUID, doc_sha256: str) -> PaperRow | None:
        # The same PDF may be uploaded under two cite keys; prefer an indexed copy.
        record = await (await self.pool()).fetchrow(
            f"SELECT {PAPER_COLUMNS} FROM papers WHERE project_id = $1 AND doc_sha256 = $2 "
            "ORDER BY (ingest_status = 'INDEXED') DESC, id LIMIT 1",
            project_id,
            doc_sha256,
        )
        return _paper(record) if record else None

    async def lexical_ranking(self, paper_id: uuid.UUID, query: str) -> list[uuid.UUID]:
        rows = await (await self.pool()).fetch(
            LEXICAL_SQL, paper_id, query, CANDIDATES, BM25_K1, BM25_B
        )
        return [row["id"] for row in rows]

    async def dense_ranking(self, paper_id: uuid.UUID, vector: Sequence[float]) -> list[uuid.UUID]:
        literal = "[" + ",".join(repr(float(value)) for value in vector) + "]"
        rows = await (await self.pool()).fetch(DENSE_SQL, paper_id, literal, CANDIDATES)
        return [row["id"] for row in rows]

    async def chunks(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, ChunkRow]:
        rows = await (await self.pool()).fetch(
            "SELECT id, page_number, chunk_index, content FROM paper_chunks "
            "WHERE id = ANY($1::uuid[])",
            list(ids),
        )
        return {
            row["id"]: ChunkRow(row["id"], row["page_number"], row["chunk_index"], row["content"])
            for row in rows
        }

    async def page_chunks(self, paper_id: uuid.UUID, first: int, last: int) -> list[ChunkRow]:
        rows = await (await self.pool()).fetch(
            "SELECT id, page_number, chunk_index, content FROM paper_chunks "
            "WHERE paper_id = $1 AND page_number BETWEEN $2 AND $3 "
            "ORDER BY page_number, chunk_index",
            paper_id,
            first,
            last,
        )
        return [
            ChunkRow(row["id"], row["page_number"], row["chunk_index"], row["content"])
            for row in rows
        ]

    async def page_count(self, paper_id: uuid.UUID) -> int:
        value = await (await self.pool()).fetchval(
            "SELECT max(page_number) FROM paper_chunks WHERE paper_id = $1", paper_id
        )
        return int(value or 0)

    async def workspace(self, project_id: uuid.UUID) -> str | None:
        """The project's LightRAG workspace, which also scopes its typed Neo4j nodes."""
        value = await (await self.pool()).fetchval(
            "SELECT lightrag_workspace FROM projects WHERE id = $1", project_id
        )
        return str(value) if value is not None else None

    async def chunk_sources(
        self, project_id: uuid.UUID, contents: Sequence[str]
    ) -> dict[str, ChunkSource]:
        """Where each of these chunk texts comes from in the project's papers.

        LightRAG's chunks are the papers' `paper_chunks.content`, word for word (TDD
        §5.1), so a chunk it retrieves is found again by its text.
        """
        if not contents:
            return {}
        rows = await (await self.pool()).fetch(
            "SELECT DISTINCT ON (c.content) c.content, p.id AS paper_id, p.cite_key, "
            "p.doc_sha256, c.page_number "
            "FROM paper_chunks c JOIN papers p ON p.id = c.paper_id "
            "WHERE p.project_id = $1 AND c.content = ANY($2::text[]) "
            "ORDER BY c.content, p.id, c.chunk_index",
            project_id,
            list(contents),
        )
        return {
            row["content"]: ChunkSource(
                row["paper_id"], row["cite_key"], row["doc_sha256"], row["page_number"]
            )
            for row in rows
        }


def _collapse(text: str) -> str:
    return " ".join(text.split())


MIN_OVERLAP_CHARS = 20


def join_page(contents: Sequence[str]) -> str:
    """One page's chunks as one text. A chunk that was closed because it was full
    passes its last sentences to the next as that chunk's first line (W2-02); that
    repeated line is dropped here, comparing with whitespace collapsed."""
    parts: list[str] = []
    for content in contents:
        if parts:
            first, _, rest = content.partition("\n")
            first_collapsed = _collapse(first)
            if len(first_collapsed) >= MIN_OVERLAP_CHARS and _collapse(parts[-1]).endswith(
                first_collapsed
            ):
                content = rest
        if content:
            parts.append(content)
    return "\n".join(parts)
