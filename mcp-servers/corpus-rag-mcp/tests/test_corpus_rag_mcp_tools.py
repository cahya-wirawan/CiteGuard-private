"""The corpus-rag-mcp tools against a real PostgreSQL 18 with pgvector (W2-04).

The throwaway database is migrated with the backend's Alembic migrations, so the
tests read the real `papers` and `paper_chunks` schema; the fixture lives here
rather than in a second conftest.py. Without a reachable server the tests are
skipped locally and fail in CI, as in backend/tests/conftest.py.

Query and chunk vectors come from `HashingEmbedder`, a bag-of-words stand-in for
MODEL_EMBEDDING, so no test calls a model; `test_recall_at_5_live` repeats the
retrieval measurement with the real model and is marked `live`.
"""

import asyncio
import hashlib
import json
import math
import os
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from alembic import command
from alembic.config import Config
from app.db.session import database_url
from citeguard_contracts import ChunkHit, IndexStatus, PageText
from corpus_rag_mcp.embeddings import (
    DIMENSIONS,
    EmbeddingError,
    LiteLlmQueryEmbedder,
    QueryEmbedder,
)
from corpus_rag_mcp.server import DENSE_ONLY, PROFILE_HEADER, PROJECT_HEADER, build_server
from corpus_rag_mcp.store import CorpusStore, join_page, pg_dsn, rrf
from fastmcp.client import Client
from fastmcp.exceptions import ToolError
from fastmcp.utilities.tests import asgi_server
from sqlalchemy.engine import URL, make_url

TOKEN = "test-service-token"
BACKEND = Path(__file__).resolve().parents[3] / "backend"
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "retrieval_set.json").read_text())
# W2-04's "done when", agreed by the group on 2026-12-05 (TDD §4.2): hybrid search
# reaches it and does at least as well as dense-only.
RECALL_AT_5_TARGET = 0.9


class HashingEmbedder:
    """Signed feature hashing of lower-cased word tokens (numbers included) into
    1,024 dimensions, L2-normalised. Deterministic and model-free."""

    TOKEN = re.compile(r"[a-z0-9]+(?:[.,\-][a-z0-9]+)*")

    async def embed_query(self, text: str) -> list[float]:
        vector = [0.0] * DIMENSIONS
        for token in self.TOKEN.findall(text.lower()):
            digest = hashlib.sha256(token.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % DIMENSIONS
            vector[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]


class ConstantEmbedder:
    """Every text gets the same vector: dense search alone cannot rank anything."""

    async def embed_query(self, text: str) -> list[float]:
        return [1.0 / math.sqrt(DIMENSIONS)] * DIMENSIONS


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(repr(v) for v in vector) + "]"


async def _connect(url: URL) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        database=url.database,
        timeout=5,
    )


@pytest.fixture
async def migrated() -> AsyncIterator[URL]:
    """An empty database at the latest migration, dropped after the test."""
    server = make_url(database_url())
    try:
        admin = await _connect(server)
    except (OSError, asyncpg.PostgresError, TimeoutError) as error:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"PostgreSQL is not reachable at {server.host}:{server.port} ({error})")
    name = f"citeguard_test_{uuid.uuid4().hex[:12]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    url = server.set(database=name)
    try:
        config = Config(BACKEND / "alembic.ini")
        config.set_main_option(
            "sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%")
        )
        config.attributes["configure_logger"] = False
        # Alembic's async env runs its own event loop, so it must leave this one.
        await asyncio.to_thread(command.upgrade, config, "head")
        yield url
    finally:
        await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        await admin.close()


@dataclass
class Corpus:
    url: URL
    project: uuid.UUID
    other_project: uuid.UUID
    paper_ids: dict[str, uuid.UUID]

    @property
    def dsn(self) -> str:
        return pg_dsn(self.url.render_as_string(hide_password=False))


async def _project(connection: asyncpg.Connection, owner: uuid.UUID, title: str) -> uuid.UUID:
    project: uuid.UUID = await connection.fetchval(
        "INSERT INTO projects (owner_id, title, lightrag_workspace) "
        "VALUES ($1, $2, $3) RETURNING id",
        owner,
        title,
        f"p{uuid.uuid4().hex}",
    )
    return project


async def _paper(
    connection: asyncpg.Connection,
    project: uuid.UUID,
    paper: dict[str, Any],
    embedder: QueryEmbedder,
    status: str = "INDEXED",
) -> uuid.UUID:
    paper_id: uuid.UUID = await connection.fetchval(
        "INSERT INTO papers (project_id, cite_key, doc_sha256, title, ingest_status) "
        "VALUES ($1, $2, $3, $4, $5) RETURNING id",
        project,
        paper["cite_key"],
        paper["doc_sha256"],
        paper["title"],
        status,
    )
    for index, (page, content) in enumerate(paper["chunks"]):
        await connection.execute(
            "INSERT INTO paper_chunks (paper_id, page_number, chunk_index, content, embedding) "
            "VALUES ($1, $2, $3, $4, $5::text::vector)",
            paper_id,
            page,
            index,
            content,
            _vector_literal(await embedder.embed_query(content)),
        )
    return paper_id


async def seed(url: URL, embedder: QueryEmbedder) -> Corpus:
    connection = await _connect(url)
    try:
        owner = await connection.fetchval(
            "INSERT INTO users (email, auth_provider) VALUES ($1, 'dev_local') RETURNING id",
            "reader@example.test",
        )
        project = await _project(connection, owner, "Fictional thesis")
        other = await _project(connection, owner, "Another thesis")
        papers = {
            p["cite_key"]: await _paper(connection, project, p, embedder) for p in FIXTURE["papers"]
        }
        for p in FIXTURE["other_project_papers"]:
            await _paper(connection, other, p, embedder)
        pending = {"cite_key": "pending2025", "doc_sha256": "4" * 64, "title": "P", "chunks": []}
        failed = {"cite_key": "failed2023", "doc_sha256": "5" * 64, "title": "F", "chunks": []}
        await _paper(connection, project, pending, embedder, status="PENDING")
        await _paper(connection, project, failed, embedder, status="FAILED")
    finally:
        await connection.close()
    return Corpus(url, project, other, papers)


@pytest.fixture
async def corpus(migrated: URL) -> Corpus:
    return await seed(migrated, HashingEmbedder())


@pytest.fixture
async def store(corpus: Corpus) -> AsyncIterator[CorpusStore]:
    corpus_store = CorpusStore(corpus.dsn)
    try:
        yield corpus_store
    finally:
        await corpus_store.close()


async def _call(client: Client[Any], tool: str, arguments: dict[str, Any]) -> Any:
    result = await client.call_tool(tool, arguments)
    assert result.structured_content is not None
    # A list result is wrapped as {"result": [...]}; an object result is not.
    content = result.structured_content
    return content["result"] if set(content) == {"result"} else content


async def search(
    store: CorpusStore,
    embedder: QueryEmbedder,
    project: uuid.UUID,
    query: str,
    cite_key: str = "lindqvist2025",
    top_k: int = 6,
    headers: dict[str, str] | None = None,
) -> list[ChunkHit]:
    async with (
        asgi_server(build_server(TOKEN, store, embedder)) as served,
        served.client(auth=TOKEN, headers=headers or {}) as client,
    ):
        hits = await _call(
            client,
            "search_paper_chunks",
            {"project_id": str(project), "cite_key": cite_key, "query": query, "top_k": top_k},
        )
    return [ChunkHit.model_validate(hit) for hit in hits]


# --- search_paper_chunks ------------------------------------------------------


async def test_search_returns_ranked_hits_of_the_cited_paper(
    corpus: Corpus, store: CorpusStore
) -> None:
    hits = await search(store, HashingEmbedder(), corpus.project, "Tern-large reaches 81.4 EM")

    assert 1 <= len(hits) <= 6
    assert {hit.cite_key for hit in hits} == {"lindqvist2025"}
    assert {hit.doc_sha256 for hit in hits} == {"1" * 64}
    assert [hit.score for hit in hits] == sorted((hit.score for hit in hits), reverse=True)
    assert "Tern-large + SRA | 81.4 | 87.3" in hits[0].text
    assert hits[0].page_number == 6


async def test_search_respects_top_k(corpus: Corpus, store: CorpusStore) -> None:
    hits = await search(store, HashingEmbedder(), corpus.project, "learning rate", top_k=2)
    assert len(hits) == 2


async def test_search_with_stop_words_only_falls_back_to_dense(
    corpus: Corpus, store: CorpusStore
) -> None:
    hits = await search(store, HashingEmbedder(), corpus.project, "the of and", top_k=3)
    assert len(hits) == 3


async def test_search_is_scoped_by_project(corpus: Corpus, store: CorpusStore) -> None:
    """The same cite key in another project is never searched, and the other
    project sees only its own paper."""
    query = "sparse retrieval adapters 81.4 EM ReadSet learning rate 3e-5 gate threshold 0.15"
    ours = await search(store, HashingEmbedder(), corpus.project, query, top_k=20)
    theirs = await search(store, HashingEmbedder(), corpus.other_project, query, top_k=20)

    assert {hit.doc_sha256 for hit in ours} == {"1" * 64}
    assert {hit.doc_sha256 for hit in theirs} == {"3" * 64}
    assert len(theirs) == 1


class SpyStore(CorpusStore):
    def __init__(self, dsn: str) -> None:
        super().__init__(dsn)
        self.lexical_calls = 0

    async def lexical_ranking(self, paper_id: uuid.UUID, query: str) -> list[uuid.UUID]:
        self.lexical_calls += 1
        return await super().lexical_ranking(paper_id, query)


async def test_dense_only_profile_skips_the_lexical_search(corpus: Corpus) -> None:
    spy = SpyStore(corpus.dsn)
    try:
        await search(spy, HashingEmbedder(), corpus.project, "6.3 passages")
        assert spy.lexical_calls == 1
        dense = await search(
            spy,
            HashingEmbedder(),
            corpus.project,
            "6.3 passages",
            headers={PROFILE_HEADER: DENSE_ONLY},
        )
        assert spy.lexical_calls == 1
        # One fused list: the best possible score is 1 / (RRF_K + 1).
        assert dense[0].score == pytest.approx(1 / 61)
    finally:
        await spy.close()


async def test_unknown_profile_is_refused(corpus: Corpus, store: CorpusStore) -> None:
    """A misspelt profile must not silently run as `full`."""
    with pytest.raises(ToolError, match="unknown ablation profile 'dense_only'"):
        await search(
            store, HashingEmbedder(), corpus.project, "6.3", headers={PROFILE_HEADER: "dense_only"}
        )


async def test_bm25_ranks_an_exact_number_first(corpus: Corpus, store: CorpusStore) -> None:
    """The lexical list alone puts the one chunk with a rare number on top."""
    ranking = await store.lexical_ranking(corpus.paper_ids["lindqvist2025"], "keeps 6.3 passages")
    rows = await store.chunks(ranking[:1])
    assert "keeps 6.3 of 20 passages" in rows[ranking[0]].content


async def test_search_refuses_a_paper_that_is_not_indexed(
    corpus: Corpus, store: CorpusStore
) -> None:
    for cite_key, message in [
        ("pending2025", "still being ingested"),
        ("failed2023", "not indexed"),
        ("nobody1999", "no paper with cite key 'nobody1999' in this project"),
    ]:
        with pytest.raises(ToolError, match=message):
            await search(store, HashingEmbedder(), corpus.project, "anything", cite_key=cite_key)


async def test_project_header_binds_the_project(corpus: Corpus, store: CorpusStore) -> None:
    headers = {PROJECT_HEADER: str(corpus.project)}
    assert await search(store, HashingEmbedder(), corpus.project, "EM", headers=headers)
    with pytest.raises(ToolError, match="not the project of this audit run"):
        await search(store, HashingEmbedder(), corpus.other_project, "EM", headers=headers)


async def test_project_id_must_be_a_uuid(corpus: Corpus, store: CorpusStore) -> None:
    async with (
        asgi_server(build_server(TOKEN, store, HashingEmbedder())) as served,
        served.client(auth=TOKEN) as client,
    ):
        with pytest.raises(ToolError, match="project_id must be the project's UUID"):
            await client.call_tool(
                "get_paper_index_status", {"project_id": "1 OR 1=1", "cite_key": "x"}
            )


async def test_embedding_failure_is_a_tool_error(corpus: Corpus, store: CorpusStore) -> None:
    class Failing:
        async def embed_query(self, text: str) -> list[float]:
            raise EmbeddingError("embedding request answered HTTP 503")

    with pytest.raises(ToolError, match="query embedding failed: .*HTTP 503"):
        await search(store, Failing(), corpus.project, "EM")


async def test_the_store_cannot_write(corpus: Corpus, store: CorpusStore) -> None:
    pool = await store.pool()
    with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
        await pool.execute("DELETE FROM paper_chunks")


# --- get_page_window and get_paper_index_status --------------------------------


async def test_page_window(corpus: Corpus, store: CorpusStore) -> None:
    async with (
        asgi_server(build_server(TOKEN, store, HashingEmbedder())) as served,
        served.client(auth=TOKEN) as client,
    ):
        arguments = {"project_id": str(corpus.project), "doc_sha256": "1" * 64}
        pages = [
            PageText.model_validate(page)
            for page in await _call(client, "get_page_window", {**arguments, "page_number": 6})
        ]
        first = await _call(client, "get_page_window", {**arguments, "page_number": 1, "radius": 0})
        with pytest.raises(ToolError, match="beyond the paper's last page, 10"):
            await client.call_tool("get_page_window", {**arguments, "page_number": 11})
        with pytest.raises(ToolError, match="no paper with doc_sha256 333333333333"):
            await client.call_tool(
                "get_page_window", {**arguments, "doc_sha256": "3" * 64, "page_number": 1}
            )

    assert [page.page_number for page in pages] == [5, 6, 7]
    assert "Table 2:" in pages[1].text and "Table 3:" in pages[1].text
    assert [page["page_number"] for page in first] == [1]


async def test_index_status(corpus: Corpus, store: CorpusStore) -> None:
    async with (
        asgi_server(build_server(TOKEN, store, HashingEmbedder())) as served,
        served.client(auth=TOKEN) as client,
    ):
        statuses = {
            key: IndexStatus.model_validate(
                await _call(
                    client,
                    "get_paper_index_status",
                    {"project_id": str(corpus.project), "cite_key": key},
                )
            )
            for key in ["lindqvist2025", "pending2025", "failed2023", "nobody1999"]
        }

    assert {key: s.status for key, s in statuses.items()} == {
        "lindqvist2025": "INDEXED",
        "pending2025": "PROCESSING",
        "failed2023": "MISSING",
        "nobody1999": "MISSING",
    }
    assert statuses["lindqvist2025"].doc_sha256 == "1" * 64
    assert statuses["nobody1999"].doc_sha256 is None


# --- Recall@5 on the exact-number query set ------------------------------------


def _recall_at_5(results: list[tuple[dict[str, Any], list[ChunkHit]]]) -> float:
    def normal(text: str) -> str:
        return " ".join(text.split())

    found = sum(
        any(
            hit.page_number == query["gold_page"]
            and normal(query["gold_quote"]) in normal(hit.text)
            for hit in hits[:5]
        )
        for query, hits in results
    )
    return found / len(results)


async def measure(store: CorpusStore, embedder: QueryEmbedder, corpus: Corpus) -> dict[str, float]:
    recall = {}
    async with asgi_server(build_server(TOKEN, store, embedder)) as served:
        for profile in ["full", DENSE_ONLY]:
            headers = {PROFILE_HEADER: profile}
            results = []
            async with served.client(auth=TOKEN, headers=headers) as client:
                for query in FIXTURE["queries"]:
                    hits = await _call(
                        client,
                        "search_paper_chunks",
                        {
                            "project_id": str(corpus.project),
                            "cite_key": "lindqvist2025",
                            "query": query["query"],
                            "top_k": 5,
                        },
                    )
                    results.append((query, [ChunkHit.model_validate(hit) for hit in hits]))
            recall[profile] = _recall_at_5(results)
    return recall


async def test_recall_at_5(corpus: Corpus, store: CorpusStore) -> None:
    recall = await measure(store, HashingEmbedder(), corpus)
    print(f"Recall@5 over {len(FIXTURE['queries'])} queries (hashing embedder): {recall}")
    assert recall["full"] >= RECALL_AT_5_TARGET
    assert recall["full"] >= recall[DENSE_ONLY]


@pytest.mark.live
async def test_recall_at_5_live(migrated: URL) -> None:
    """The same measurement with MODEL_EMBEDDING through LiteLLM."""
    base_url, api_key = os.environ.get("LITELLM_BASE_URL"), os.environ.get("LITELLM_API_KEY")
    if not base_url or not api_key:
        pytest.skip("LITELLM_BASE_URL and LITELLM_API_KEY are not set")
    embedder = LiteLlmQueryEmbedder(
        base_url, api_key, os.environ.get("MODEL_EMBEDDING") or "baai/bge-m3"
    )
    corpus = await seed(migrated, embedder)
    corpus_store = CorpusStore(corpus.dsn)
    try:
        recall = await measure(corpus_store, embedder, corpus)
    finally:
        await corpus_store.close()
    print(f"Recall@5 over {len(FIXTURE['queries'])} queries (MODEL_EMBEDDING): {recall}")
    assert recall["full"] >= RECALL_AT_5_TARGET
    assert recall["full"] >= recall[DENSE_ONLY]


# --- Units without a database ---------------------------------------------------


def test_rrf() -> None:
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fused = rrf([[a, b], [b, c]], k=60)
    assert [chunk_id for chunk_id, _ in fused] == [b, a, c]
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)
    assert fused[1][1] == pytest.approx(1 / 61)


def test_pg_dsn_drops_the_driver_suffix() -> None:
    assert pg_dsn("postgresql+asyncpg://u:p@h:1/d") == "postgresql://u:p@h:1/d"
    assert pg_dsn("postgresql://u:p@h:1/d") == "postgresql://u:p@h:1/d"


def test_join_page_drops_the_carried_overlap() -> None:
    first = "Intro line.\nThe gate keeps 6.3 of 20 passages on average."
    second = "The gate keeps 6.3 of 20 passages on average.\nNext sentence."
    assert join_page([first, second]) == first + "\nNext sentence."
    # A short first line that merely repeats a word is not taken for an overlap.
    assert join_page(["Results", "Results\nmore"]) == "Results\nResults\nmore"


def _embedding_response(vector: list[float], status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer key"
        body = json.loads(request.content)
        assert body["model"] == "some/model"
        assert body["dimensions"] == 1024
        return httpx.Response(status, json={"data": [{"index": 0, "embedding": vector}]})

    return httpx.MockTransport(handler)


async def test_query_embedder_normalises() -> None:
    client = httpx.AsyncClient(transport=_embedding_response([3.0, 4.0] + [0.0] * 1022))
    embedder = LiteLlmQueryEmbedder("http://litellm/", "key", "some/model", client)
    vector = await embedder.embed_query("q")
    assert vector[:2] == pytest.approx([0.6, 0.8])
    assert embedder.url == "http://litellm/embeddings"


@pytest.mark.parametrize(
    ("vector", "status", "message"),
    [
        ([1.0] * 768, 200, "768 dimensions"),
        ([0.0] * 1024, 200, "zero or non-finite"),
        ([1.0] * 1024, 429, "HTTP 429"),
    ],
)
async def test_query_embedder_errors(vector: list[float], status: int, message: str) -> None:
    client = httpx.AsyncClient(transport=_embedding_response(vector, status))
    embedder = LiteLlmQueryEmbedder("http://litellm", "key", "some/model", client)
    with pytest.raises(EmbeddingError, match=message):
        await embedder.embed_query("q")


def test_fixture_is_consistent() -> None:
    """Every gold quote is in a chunk of the gold page, verbatim."""
    paper = FIXTURE["papers"][0]
    for query in FIXTURE["queries"]:
        assert any(
            page == query["gold_page"] and query["gold_quote"] in text
            for page, text in paper["chunks"]
        ), query["query"]
