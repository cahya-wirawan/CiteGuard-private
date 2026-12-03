"""`query_lightrag_graph` against a real PostgreSQL 18 and Neo4j (W2-05).

The graph is written by the ingest worker's own code (`KnowledgeGraphIndexer`:
LightRAG insert, result extraction, CITES, CONTRADICTS) with fake models, then read
through the MCP tool. Two fictional papers report different accuracies for the
same method, dataset and split, and the second cites the first: the seeded
cross-paper contradiction that `hybrid` mode must return.

The fixtures are repeated here rather than shared through a second conftest.py
(see test_corpus_rag_mcp_tools.py). Without reachable servers the tests are
skipped locally and fail in CI. No test calls a model.
"""

import asyncio
import hashlib
import json
import math
import os
import re
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from alembic import command
from alembic.config import Config
from app.db.base import generate_uuidv7
from app.db.models import Paper, PaperChunk, Project, User
from app.db.session import create_engine, create_session_factory, database_url
from app.graph import lightrag_index as backend_lightrag
from app.graph.indexer import KnowledgeGraphIndexer
from app.graph.lightrag_index import LightRagIndex, byte_tokenizer
from app.graph.metrics import MetricExtractor
from app.graph.metrics import name_key as backend_name_key
from app.graph.store import GraphStore
from citeguard_contracts import GraphContext
from corpus_rag_mcp import graph as corpus_graph
from corpus_rag_mcp.chat import ChatError, LiteLlmChat
from corpus_rag_mcp.embeddings import DIMENSIONS
from corpus_rag_mcp.graph import (
    LightRagReader,
    Retrieved,
    TypedFacts,
    TypedGraph,
    assemble,
    mentioned,
    name_key,
    query_key,
)
from corpus_rag_mcp.server import (
    DENSE_ONLY,
    PROFILE_HEADER,
    PROJECT_HEADER,
    GraphSources,
    build_server,
)
from corpus_rag_mcp.store import CorpusStore, pg_dsn
from fastmcp.exceptions import ToolError
from fastmcp.utilities.tests import asgi_server
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning:lightrag.*")

TOKEN = "test-service-token"
BACKEND = Path(__file__).resolve().parents[3] / "backend"
TUPLE = "<|#|>"
COMPLETE = "<|COMPLETE|>"

FIRST_TITLE = "Fixture Networks for Toy Benchmarks Revisited"
FIRST = [
    (1, f"{FIRST_TITLE}\nWe propose FixtureNet, a network for toy benchmarks."),
    (2, "Results\nFixtureNet reaches 91.8 accuracy on the ToySet test split."),
]
SECOND_TITLE = "A Second Look at Toy Benchmarks and Their Pitfalls"
SECOND = [
    (
        1,
        f"{SECOND_TITLE}\n"
        "We re-evaluate FixtureNet and measure 89.5 accuracy on the ToySet test split.",
    ),
    (2, "References\n[1] A. Okafor. Fixture Networks for Toy Benchmarks Revisited. 2023."),
]
QUERY = "FixtureNet reaches 91.8 accuracy on ToySet, as later confirmed."


# ------------------------------------------------------------------ fakes


class FakeChat:
    """Answers like the fast model: entities, results and query keywords."""

    def __init__(self) -> None:
        self.keyword_calls = 0

    async def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        response_format: Mapping[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        prompt = "\n".join(str(message["content"]) for message in messages)
        if response_format and response_format.get("type") == "json_schema":
            return json.dumps({"results": metric_answer(str(messages[-1]["content"]))})
        if "keyword" in prompt.lower() and "high_level_keywords" in prompt:
            self.keyword_calls += 1
            return json.dumps(
                {
                    "high_level_keywords": ["benchmark accuracy"],
                    "low_level_keywords": ["FixtureNet", "ToySet"],
                }
            )
        if "Extract entities and relationships" in prompt or "identify and extract" in prompt:
            return (
                f"entity{TUPLE}FixtureNet{TUPLE}method{TUPLE}A network for toy benchmarks.\n"
                f"entity{TUPLE}ToySet{TUPLE}dataset{TUPLE}A toy benchmark.\n"
                f"relation{TUPLE}FixtureNet{TUPLE}ToySet{TUPLE}evaluated on{TUPLE}"
                f"FixtureNet is evaluated on ToySet.\n{COMPLETE}"
            )
        return "A summary."


def metric_answer(passage: str) -> list[dict[str, Any]]:
    answer = []
    for value, role in (("91.8", "proposes"), ("89.5", "evaluates")):
        if value in passage:
            answer.append(
                {
                    "method": "FixtureNet",
                    "role": role,
                    "dataset": "ToySet",
                    "dataset_version": None,
                    "metric": "accuracy",
                    "value": value,
                    "unit": None,
                    "split": "test",
                }
            )
    return answer


class HashingEmbedder:
    """Bag-of-words feature hashing: texts sharing words get close vectors."""

    TOKEN = re.compile(r"[a-z0-9]+(?:[.,\-][a-z0-9]+)*")

    async def embed_query(self, text: str) -> list[float]:
        vector = [0.0] * DIMENSIONS
        for token in self.TOKEN.findall(text.lower()):
            digest = hashlib.sha256(token.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % DIMENSIONS] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [await self.embed_query(text) for text in texts]


# --------------------------------------------------------------- fixtures


@pytest.fixture
async def migrated() -> AsyncIterator[URL]:
    """An empty database at the latest migration, dropped after the test."""
    server = make_url(database_url())
    try:
        admin = await asyncpg.connect(
            host=server.host,
            port=server.port,
            user=server.username,
            password=server.password,
            database=server.database,
            timeout=5,
        )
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
        await asyncio.to_thread(command.upgrade, config, "head")
        yield url
    finally:
        await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        await admin.close()


@dataclass
class Neo4jServer:
    uri: str
    username: str
    password: str
    driver: Any


@pytest.fixture
async def neo4j() -> AsyncIterator[Neo4jServer]:
    from neo4j import AsyncGraphDatabase
    from neo4j.exceptions import Neo4jError, ServiceUnavailable

    uri = os.environ.get("NEO4J_URI") or "bolt://127.0.0.1:7687"
    username = os.environ.get("NEO4J_USERNAME") or "neo4j"
    password = os.environ.get("NEO4J_PASSWORD") or "citeguard_neo4j_dev"
    driver = AsyncGraphDatabase.driver(uri, auth=(username, password))
    try:
        await asyncio.wait_for(driver.verify_connectivity(), timeout=10)
    except (OSError, ServiceUnavailable, Neo4jError, TimeoutError) as error:
        await driver.close()
        if os.environ.get("CI"):
            raise
        pytest.skip(f"Neo4j is not reachable at {uri} ({error})")
    try:
        yield Neo4jServer(uri, username, password, driver)
    finally:
        await driver.close()


@pytest.fixture
def lightrag_env(migrated: URL, neo4j: Neo4jServer, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "POSTGRES_HOST": migrated.host or "127.0.0.1",
        "POSTGRES_PORT": str(migrated.port or 5432),
        "POSTGRES_USER": "citeguard_lightrag",
        "POSTGRES_PASSWORD": os.environ.get("LIGHTRAG_DB_PASSWORD") or "citeguard_lightrag_dev",
        "POSTGRES_DATABASE": migrated.database or "",
        "NEO4J_URI": neo4j.uri,
        "NEO4J_USERNAME": neo4j.username,
        "NEO4J_PASSWORD": neo4j.password,
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("WORKSPACE", "POSTGRES_WORKSPACE", "NEO4J_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)


@dataclass
class Seeded:
    project: uuid.UUID
    workspace: str
    other_project: uuid.UUID
    other_workspace: str
    dsn: str


async def _add_project(sessions: async_sessionmaker[AsyncSession], title: str) -> Project:
    async with sessions() as session, session.begin():
        user = User(email=f"{uuid.uuid4().hex}@example.org", auth_provider="dev_local")
        session.add(user)
        await session.flush()
        project = Project(owner_id=user.id, title=title, lightrag_workspace=f"p{uuid.uuid4().hex}")
        session.add(project)
    return project


async def _add_paper(
    sessions: async_sessionmaker[AsyncSession],
    project: Project,
    cite_key: str,
    title: str,
    pages: Sequence[tuple[int, str]],
) -> tuple[Paper, list[PaperChunk]]:
    embedder = HashingEmbedder()
    paper = Paper(
        id=generate_uuidv7(),
        project_id=project.id,
        cite_key=cite_key,
        doc_sha256=hashlib.sha256(f"{project.id}{cite_key}".encode()).hexdigest(),
        title=title,
        pub_year=2023,
        ingest_status="INDEXED",
    )
    chunks = [
        PaperChunk(
            paper_id=paper.id,
            page_number=page,
            chunk_index=index,
            content=content,
            embedding=await embedder.embed_query(content),
        )
        for index, (page, content) in enumerate(pages)
    ]
    async with sessions() as session, session.begin():
        session.add(paper)
        await session.flush()
        session.add_all(chunks)
    return paper, chunks


async def _cleanup(driver: Any, workspaces: Sequence[str]) -> None:
    await driver.execute_query(
        "MATCH (n) WHERE n.workspace IN $names DETACH DELETE n", names=list(workspaces)
    )
    for name in workspaces:
        await driver.execute_query(f"MATCH (n:`{name}`) DETACH DELETE n")
    records, _, _ = await driver.execute_query(
        "SHOW INDEXES YIELD name, labelsOrTypes "
        "WHERE any(label IN coalesce(labelsOrTypes, []) WHERE label IN $names) RETURN name",
        names=list(workspaces),
    )
    for record in records:
        await driver.execute_query(f"DROP INDEX `{record['name']}` IF EXISTS")


@pytest.fixture
async def seeded(
    lightrag_env: None, migrated: URL, neo4j: Neo4jServer, tmp_path: Path
) -> AsyncIterator[Seeded]:
    """Two papers that contradict each other in one project; in another project,
    only the second paper, so nothing to contradict."""
    engine = create_engine(migrated)
    sessions = create_session_factory(engine)
    chat = FakeChat()
    lightrag = LightRagIndex(
        chat=chat,
        embedder=HashingEmbedder(),
        embedding_model="test/embedding",
        working_dir=tmp_path / "ingest",
        tokenizer=byte_tokenizer(),
    )
    store = GraphStore(neo4j.driver)
    indexer = KnowledgeGraphIndexer(sessions, lightrag, MetricExtractor(chat), store)
    workspaces: list[str] = []
    try:
        await store.ensure_schema()
        project = await _add_project(sessions, "Thesis")
        other = await _add_project(sessions, "Another thesis")
        workspaces += [project.lightrag_workspace, other.lightrag_workspace]
        for target, cite_key, title, pages in (
            (project, "okafor2023", FIRST_TITLE, FIRST),
            (project, "lindqvist2024", SECOND_TITLE, SECOND),
            (other, "lindqvist2024", SECOND_TITLE, SECOND),
        ):
            paper, chunks = await _add_paper(sessions, target, cite_key, title, pages)
            await indexer.index(paper, chunks)
        await lightrag.close()
        yield Seeded(
            project.id,
            project.lightrag_workspace,
            other.id,
            other.lightrag_workspace,
            pg_dsn(migrated.render_as_string(hide_password=False)),
        )
    finally:
        await lightrag.close()
        await engine.dispose()
        if workspaces:
            await _cleanup(neo4j.driver, workspaces)


@pytest.fixture
async def sources(
    seeded: Seeded, neo4j: Neo4jServer, tmp_path: Path
) -> AsyncIterator[GraphSources]:
    reader = LightRagReader(
        chat=FakeChat(),
        embedder=HashingEmbedder(),
        embedding_model="test/embedding",
        working_dir=tmp_path / "query",
        tokenizer=byte_tokenizer(),
    )
    try:
        yield GraphSources(reader, TypedGraph(neo4j.driver))
    finally:
        await reader.close()


async def query_graph(
    seeded: Seeded,
    sources: GraphSources,
    project: uuid.UUID,
    query: str = QUERY,
    mode: str = "hybrid",
    headers: dict[str, str] | None = None,
) -> GraphContext:
    store = CorpusStore(seeded.dsn)
    try:
        async with (
            asgi_server(build_server(TOKEN, store, HashingEmbedder(), sources)) as served,
            served.client(auth=TOKEN, headers=headers or {}) as client,
        ):
            result = await client.call_tool(
                "query_lightrag_graph",
                {"project_id": str(project), "query": query, "mode": mode},
            )
    finally:
        await store.close()
    assert result.structured_content is not None
    return GraphContext.model_validate(result.structured_content)


def relations(context: GraphContext, kind: str) -> list[tuple[str, str]]:
    return [(r.source, r.target) for r in context.relations if r.type == kind]


# ----------------------------------------------------------- the tool


async def test_hybrid_mode_returns_the_seeded_contradiction(
    seeded: Seeded, sources: GraphSources
) -> None:
    context = await query_graph(seeded, sources, seeded.project)

    assert context.mode == "hybrid"
    assert relations(context, "CONTRADICTS") == [("lindqvist2024", "okafor2023")]
    conflict = next(r for r in context.relations if r.type == "CONTRADICTS")
    assert conflict.description == "FixtureNet accuracy on ToySet (test): 89.5 vs 91.8"
    assert context.context.startswith("Conflicting results between papers of the project:")
    assert (
        "- lindqvist2024 reports FixtureNet accuracy on ToySet (test) = 89.5, "
        "but okafor2023 reports 91.8." in context.context
    )
    # The lineage: the second paper cites the first.
    assert relations(context, "CITES") == [("lindqvist2024", "okafor2023")]
    # Both reported numbers, each with its page.
    assert "- okafor2023, page 2: FixtureNet (proposes) accuracy on ToySet (test) = 91.8" in (
        context.context
    )
    assert "- lindqvist2024, page 1: FixtureNet (evaluates) accuracy on ToySet (test) = 89.5" in (
        context.context
    )
    kinds = {(e.name, e.type) for e in context.entities}
    assert {("okafor2023", "Paper"), ("lindqvist2024", "Paper")} <= kinds
    assert {("FixtureNet", "Method"), ("ToySet", "Dataset")} <= kinds


async def test_hybrid_mode_includes_lightrag_entities_and_passages(
    seeded: Seeded, sources: GraphSources
) -> None:
    context = await query_graph(seeded, sources, seeded.project)

    lightrag_entities = {e.name for e in context.entities if e.type not in TYPED_KINDS}
    assert "FixtureNet" in lightrag_entities
    assert "Knowledge-graph entities:" in context.context
    # A retrieved passage is a paper chunk word for word, located by paper and page.
    assert "Source passages:" in context.context
    assert re.search(r"\[(okafor2023|lindqvist2024), page \d\]\n", context.context)


TYPED_KINDS = {"Paper", "Method", "Dataset", "MetricResult"}


async def test_local_mode_returns_results_without_conflicts(
    seeded: Seeded, sources: GraphSources
) -> None:
    context = await query_graph(seeded, sources, seeded.project, mode="local")

    assert context.mode == "local"
    assert relations(context, "CONTRADICTS") == []
    assert relations(context, "CITES") == []
    assert "Reported results:" in context.context
    assert {r.target for r in context.relations if r.type == "PROPOSES"} == {"FixtureNet"}


async def test_global_mode_returns_conflicts_and_lineage_without_results(
    seeded: Seeded, sources: GraphSources
) -> None:
    context = await query_graph(seeded, sources, seeded.project, mode="global")

    assert relations(context, "CONTRADICTS") == [("lindqvist2024", "okafor2023")]
    assert relations(context, "CITES") == [("lindqvist2024", "okafor2023")]
    assert "Reported results:" not in context.context


async def test_the_graph_is_scoped_by_project(seeded: Seeded, sources: GraphSources) -> None:
    """The other project holds only the second paper: no conflict, no first paper."""
    context = await query_graph(seeded, sources, seeded.other_project)

    assert relations(context, "CONTRADICTS") == []
    assert "okafor2023" not in context.context
    assert {e.name for e in context.entities if e.type == "Paper"} == {"lindqvist2024"}


async def test_dense_only_profile_disables_the_graph_query(
    seeded: Seeded, sources: GraphSources
) -> None:
    with pytest.raises(ToolError, match="disabled in this audit run"):
        await query_graph(seeded, sources, seeded.project, headers={PROFILE_HEADER: DENSE_ONLY})


async def test_project_header_binds_the_graph_query(seeded: Seeded, sources: GraphSources) -> None:
    with pytest.raises(ToolError, match="not the project of this audit run"):
        await query_graph(
            seeded, sources, seeded.other_project, headers={PROJECT_HEADER: str(seeded.project)}
        )


async def test_an_unknown_project_is_refused(seeded: Seeded, sources: GraphSources) -> None:
    with pytest.raises(ToolError, match="no such project"):
        await query_graph(seeded, sources, uuid.uuid4())


# ---------------------------------------------------- configuration, pure


def test_lightrag_is_configured_like_the_ingest_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same storages, workspace, vector table suffix and caches as build_lightrag()."""
    # LightRAG checks that its connection variables exist; nothing is connected.
    for name in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DATABASE", "NEO4J_URI"):
        monkeypatch.setenv(name, "unused")
    for name in ("NEO4J_USERNAME", "NEO4J_PASSWORD"):
        monkeypatch.setenv(name, "unused")
    common = {
        "chat": FakeChat(),
        "embedder": HashingEmbedder(),
        "embedding_model": "test/embedding",
        "working_dir": tmp_path,
        "tokenizer": byte_tokenizer(),
    }
    ours = corpus_graph.build_lightrag("pabc", **common)
    theirs = backend_lightrag.build_lightrag("pabc", **common)
    for attribute in (
        "working_dir",
        "workspace",
        "kv_storage",
        "vector_storage",
        "graph_storage",
        "doc_status_storage",
        "enable_llm_cache",
        "enable_llm_cache_for_entity_extract",
    ):
        assert getattr(ours, attribute) == getattr(theirs, attribute), attribute
    for attribute in ("embedding_dim", "max_token_size", "model_name"):
        assert getattr(ours.embedding_func, attribute) == getattr(
            theirs.embedding_func, attribute
        ), attribute
    assert corpus_graph.TIKTOKEN_MODEL == backend_lightrag.TIKTOKEN_MODEL
    assert corpus_graph.CHAT_OPTIONS == backend_lightrag.CHAT_OPTIONS


def test_name_keys_match_the_ingest_worker() -> None:
    for name in ("FixtureNet", "ToySet v2", "  BERT-base (uncased) ", "ImageNet-1k", "GPT‑4o"):
        assert name_key(name) == backend_name_key(name)


def test_a_name_is_mentioned_as_whole_words_only() -> None:
    text = query_key("FixtureNets-Large beats ToySet. And Q.")
    assert mentioned("toyset", text)  # the full stop is not part of the name
    assert not mentioned("fixturenet", text)
    assert mentioned(name_key("FixtureNets-Large"), text)
    assert not mentioned("q", text)  # too short to anchor anything


def test_an_empty_answer_says_so() -> None:
    context = assemble("hybrid", Retrieved(), {}, TypedFacts())
    assert context.context == "The knowledge graph has nothing on this query."
    assert context.entities == []
    assert context.relations == []


async def test_chat_client_reports_only_the_status() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(500, text="the prompt echoed back")

    chat = LiteLlmChat(
        "http://litellm.test/",
        "key",
        "fast/model",
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(ChatError, match="^completion request answered HTTP 500$"):
        await chat.complete([{"role": "user", "content": "hi"}], {"type": "json_object"})
    assert seen == [
        {
            "model": "fast/model",
            "messages": [{"role": "user", "content": "hi"}],
            "response_format": {"type": "json_object"},
        }
    ]
