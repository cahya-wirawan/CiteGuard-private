"""The knowledge graph (W2-03): LightRAG per project workspace and the typed Neo4j
graph of TDD §5.2, built by the ingest service after a paper's chunks are written.

No model is called: `FakeChat` answers LightRAG's extraction prompts in LightRAG's
delimiter format and the result extraction in its JSON schema, and `FakeEmbedder`
gives deterministic vectors. LightRAG and the typed graph run against the real
PostgreSQL (a throwaway database) and Neo4j (throwaway workspaces). The papers are
fictional. `test_live_graph_models` checks the real models and is run by hand.
"""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.db.base import generate_uuidv7
from app.db.models import Paper, PaperChunk, Project, User
from app.embeddings import normalise
from app.graph.citations import (
    PaperIdentity,
    SearchableText,
    cited_by,
    mentions,
    squash_doi,
)
from app.graph.indexer import GraphResult, KnowledgeGraphIndexer
from app.graph.lightrag_index import (
    DEFAULT_LLM_MAX_ASYNC,
    LightRagIndex,
    build_lightrag,
    byte_tokenizer,
    model_function,
    paper_doc_id,
)
from app.graph.metrics import (
    PROMPT,
    RESPONSE_FORMAT,
    ExtractedResult,
    MetricExtractor,
    ground,
    may_report_results,
    name_key,
    value_in_text,
)
from app.graph.store import GraphStore, disagree
from app.ingest import Block
from app.ingest.parsing import ParsedPdf
from app.ingest.service import IngestService, Outcome
from app.ingest.settings import IngestSettings
from app.llm import ChatError, LiteLlmChat
from citeguard_contracts import IngestPaperRequested
from sqlalchemy import select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning:lightrag.*")

TUPLE = "<|#|>"
COMPLETE = "<|COMPLETE|>"

# Two fictional papers. The second re-measures the first's method, reports a
# different number for the same dataset, metric and split, and cites the first by
# its title, which a line break hyphenates in the reference list.
FIRST_TITLE = "Fixture Networks for Toy Benchmarks Revisited"
FIRST_DOI = "10.5555/fixture.2023.001"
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
    (2, "References\n[1] A. Okafor. Fixture Net-\nworks for Toy Benchmarks Revisited. 2023."),
]


# ------------------------------------------------------------------ fakes


class FakeChat:
    """Answers like the fast model would, from the passage alone."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.extraction_calls = 0
        self.metric_calls: list[str] = []
        self.response_formats: list[Any] = []

    async def complete(
        self,
        messages: Sequence[dict[str, Any]],
        response_format: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        if self.fail:
            raise ChatError("completion request answered HTTP 503")
        self.response_formats.append(response_format)
        prompt = str(messages[-1]["content"])
        if response_format and response_format.get("type") == "json_schema":
            self.metric_calls.append(prompt)
            return json.dumps({"results": metric_answer(prompt)})
        if "Extract entities and relationships" in prompt or "identify and extract" in prompt:
            self.extraction_calls += 1
            return (
                f"entity{TUPLE}FixtureNet{TUPLE}method{TUPLE}A network for toy benchmarks.\n"
                f"entity{TUPLE}ToySet{TUPLE}dataset{TUPLE}A toy benchmark.\n"
                f"relation{TUPLE}FixtureNet{TUPLE}ToySet{TUPLE}evaluated on{TUPLE}"
                f"FixtureNet is evaluated on ToySet.\n{COMPLETE}"
            )
        return "A summary."


def metric_answer(passage: str) -> list[dict[str, Any]]:
    def result(value: str, role: str) -> dict[str, Any]:
        return {
            "method": "FixtureNet",
            "role": role,
            "dataset": "ToySet",
            "dataset_version": None,
            "metric": "accuracy",
            "value": value,
            "unit": None,
            "split": "test",
        }

    answer = []
    if "91.8" in passage:
        answer.append(result("91.8", "proposes"))
    if "89.5" in passage:
        answer.append(result("89.5", "evaluates"))
    if answer:
        # A number the passage does not contain: it must never reach the graph.
        answer.append(result("99.9", "proposes"))
    return answer


class FakeEmbedder:
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [
            normalise(
                [1.0 + (int(hashlib.sha256(t.encode()).hexdigest(), 16) % 97), *([0.5] * 1023)]
            )
            for t in texts
        ]


class TextParser:
    """Stands in for Docling: the blocks are given, the file only has to exist."""

    def __init__(self, pages: Sequence[tuple[int, str]]) -> None:
        self.pages = pages

    def parse(self, path: Path) -> ParsedPdf:
        blocks = [
            Block(page, "text", line, (72.0, 72.0 + 14 * i, 500.0, 84.0 + 14 * i))
            for page, content in self.pages
            for i, line in enumerate(content.split("\n"))
        ]
        return ParsedPdf(blocks=blocks, pages=max(page for page, _ in self.pages))


async def no_sleep(_: float) -> None:
    return None


# ------------------------------------------------------------ pure functions


def test_names_match_on_case_and_punctuation() -> None:
    assert name_key("Top-1  Accuracy") == name_key("top 1 accuracy") == "top 1 accuracy"
    assert name_key("ResNet-50") != name_key("ResNet-101")


def test_a_value_must_be_written_in_the_chunk() -> None:
    assert value_in_text("91.8", "reaches 91.8% on ToySet")
    assert value_in_text("91.8", "| FixtureNet | 91.8 | 88.2 |")
    assert not value_in_text("91.8", "reaches 91.85 on ToySet")
    assert not value_in_text("1.8", "reaches 91.8 on ToySet")
    assert not value_in_text("91", "reaches 91.8 on ToySet")


def test_grounding_drops_invented_or_malformed_results() -> None:
    chunk = "FixtureNet reaches 91.8 accuracy on the ToySet test split."
    good = ExtractedResult(
        method=" FixtureNet ",
        role="proposes",
        dataset="ToySet",
        dataset_version=None,
        metric="accuracy",
        value="91.8",
        unit="",
        split="test",
    )
    fact = ground(3, chunk, good)
    assert fact is not None
    assert (fact.chunk_index, fact.method, fact.value, fact.unit) == (3, "FixtureNet", 91.8, None)
    assert ground(3, chunk, good.model_copy(update={"value": "99.9"})) is None
    assert ground(3, chunk, good.model_copy(update={"value": "91.8%"})) is None
    assert ground(3, chunk, good.model_copy(update={"method": "  "})) is None
    assert ground(3, chunk, good.model_copy(update={"dataset": "x" * 201})) is None


def test_only_chunks_that_may_hold_results_are_sent() -> None:
    assert may_report_results("reaches 91.8 accuracy")
    assert may_report_results("an error rate of 4 %")
    assert may_report_results("Model | EM\nAdapter | 81")
    assert not may_report_results("We thank the reviewers. See Section 4.")


def test_the_result_schema_is_strict() -> None:
    schema = RESPONSE_FORMAT["json_schema"]
    assert schema["strict"] is True
    item = schema["schema"]["$defs"]["ExtractedResult"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == set(item["properties"])
    assert "maxLength" not in json.dumps(schema)
    assert "untrusted" in PROMPT


def test_citations_match_doi_and_title_across_line_breaks() -> None:
    first = PaperIdentity("a", FIRST_TITLE, FIRST_DOI)
    text = SearchableText.of(SECOND[1][1])
    assert mentions(text, first)
    by_doi = SearchableText.of("See https://doi.org/10.5555/\nfixture.2023.001 for details.")
    assert mentions(by_doi, PaperIdentity("a", None, FIRST_DOI))
    longer_doi = SearchableText.of("doi:10.5555/fixture.2023.0012")
    assert not mentions(longer_doi, PaperIdentity("a", None, FIRST_DOI))
    assert squash_doi("https://doi.org/10.5555/ABC") == "10.5555/abc"
    # A short title would match ordinary prose.
    assert not mentions(
        SearchableText.of("deep learning"), PaperIdentity("b", "Deep Learning", None)
    )
    assert cited_by(text, [first, PaperIdentity("c", "Unrelated Work on Other Things", None)]) == [
        "a"
    ]


def test_values_disagree_beyond_rounding_only() -> None:
    assert disagree("89.5", "91.8")
    assert not disagree("91.8", "91.80")
    assert not disagree("91.75", "91.8")
    assert disagree("91.74", "91.8")
    assert not disagree("92", "91.6")


async def test_lightrag_model_function_passes_messages_and_format() -> None:
    chat = FakeChat()
    complete = model_function(chat)
    history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]
    await complete(
        "Extract entities and relationships",
        system_prompt="system",
        history_messages=history,
        response_format={"type": "json_object"},
        hashing_kv=object(),
    )
    assert chat.response_formats == [{"type": "json_object"}]
    with pytest.raises(ValueError, match="streaming"):
        await complete("q", stream=True)


def chat_server(status: int, body: Any, seen: list[dict[str, Any]]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"auth": request.headers["Authorization"], **json.loads(request.content)})
        return httpx.Response(status, json=body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_chat_client_sends_model_and_format_and_reports_only_the_status() -> None:
    seen: list[dict[str, Any]] = []
    answer = {"choices": [{"message": {"content": "{}"}}]}
    chat = LiteLlmChat("http://llm/v1/", "key", "fast-tier", chat_server(200, answer, seen))
    assert await chat.complete([{"role": "user", "content": "hi"}], RESPONSE_FORMAT) == "{}"
    assert seen[0]["model"] == "fast-tier"
    assert seen[0]["auth"] == "Bearer key"
    assert seen[0]["response_format"]["json_schema"]["strict"] is True
    failing = LiteLlmChat(
        "http://llm", "key", "m", chat_server(500, {"echo": "secret"}, []), retry_delays=()
    )
    with pytest.raises(ChatError, match="HTTP 500$"):
        await failing.complete([{"role": "user", "content": "secret"}])
    odd = LiteLlmChat("http://llm", "key", "m", chat_server(200, {"choices": []}, []))
    with pytest.raises(ChatError, match="unexpected shape"):
        await odd.complete([{"role": "user", "content": "hi"}])


ANSWER = {"choices": [{"message": {"content": "{}"}}]}
EMPTY = {"choices": [{"message": {"content": ""}}]}


def scripted_server(
    replies: list[httpx.Response | Exception], calls: list[int]
) -> httpx.AsyncClient:
    """Answers each request with the next reply; an exception is raised as the transport's."""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(524, json={"echo": "secret"}),
        httpx.Response(503),
        httpx.Response(429),
        httpx.Response(200, json=EMPTY),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("refused"),
    ],
    ids=["524", "503", "429", "empty", "timeout", "refused"],
)
async def test_chat_client_sends_a_transiently_failed_call_again(
    failure: httpx.Response | Exception, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []
    server = scripted_server([failure, failure, httpx.Response(200, json=ANSWER)], calls)
    chat = LiteLlmChat("http://llm", "key", "m", server, retry_delays=(0, 0, 0))
    assert await chat.complete([{"role": "user", "content": "secret"}]) == "{}"
    assert len(calls) == 3
    assert "trying again" in caplog.text
    assert "secret" not in caplog.text


async def test_chat_client_gives_up_after_its_retries() -> None:
    calls: list[int] = []
    server = scripted_server([httpx.Response(524)] * 4, calls)
    chat = LiteLlmChat("http://llm", "key", "m", server, retry_delays=(0, 0, 0))
    with pytest.raises(ChatError, match="^completion request answered HTTP 524$"):
        await chat.complete([{"role": "user", "content": "hi"}])
    assert len(calls) == 4


@pytest.mark.parametrize("status", [400, 401, 404, 422])
async def test_chat_client_does_not_repeat_a_refused_request(status: int) -> None:
    calls: list[int] = []
    server = scripted_server([httpx.Response(status), httpx.Response(200, json=ANSWER)], calls)
    chat = LiteLlmChat("http://llm", "key", "m", server, retry_delays=(0, 0, 0))
    with pytest.raises(ChatError, match=f"HTTP {status}$"):
        await chat.complete([{"role": "user", "content": "hi"}])
    assert len(calls) == 1


async def test_chat_client_retries_only_within_its_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.llm.RETRY_WINDOW_SECONDS", 0.0)
    calls: list[int] = []
    server = scripted_server([httpx.Response(524), httpx.Response(200, json=ANSWER)], calls)
    chat = LiteLlmChat("http://llm", "key", "m", server, retry_delays=(5,))
    with pytest.raises(ChatError, match="HTTP 524$"):
        await chat.complete([{"role": "user", "content": "hi"}])
    assert len(calls) == 1


async def test_chat_client_waits_as_long_as_retry_after_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr("app.llm.asyncio.sleep", sleep)
    replies: list[httpx.Response | Exception] = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(429, headers={"Retry-After": "3600"}),
        httpx.Response(503),
        httpx.Response(200, json=ANSWER),
    ]
    chat = LiteLlmChat(
        "http://llm", "key", "m", scripted_server(replies, []), retry_delays=(2, 8, 4)
    )
    assert await chat.complete([{"role": "user", "content": "hi"}]) == "{}"
    assert pauses[:2] == [7.0, 60.0]
    assert 3.0 <= pauses[2] <= 5.0


async def test_result_extraction_skips_chunks_and_keeps_grounded_results() -> None:
    chat = FakeChat()
    facts = await MetricExtractor(chat).extract(
        [(0, "We thank the reviewers."), (1, FIRST[1][1]), (2, SECOND[0][1])], title=FIRST_TITLE
    )
    assert len(chat.metric_calls) == 2
    assert all("<passage>" in call and FIRST_TITLE in call for call in chat.metric_calls)
    assert [(f.chunk_index, f.value_text, f.role) for f in facts] == [
        (1, "91.8", "proposes"),
        (2, "89.5", "evaluates"),
    ]


async def test_an_answer_outside_the_schema_yields_no_results() -> None:
    class Broken(FakeChat):
        async def complete(self, *args: Any, **kwargs: Any) -> str:
            return '{"results": [{"method": "x"}]}'

    assert await MetricExtractor(Broken()).extract([(0, FIRST[1][1])]) == []


async def test_result_extraction_keeps_to_its_concurrency() -> None:
    class Counting(FakeChat):
        def __init__(self) -> None:
            super().__init__()
            self.running = self.most = 0

        async def complete(self, *args: Any, **kwargs: Any) -> str:
            self.running += 1
            self.most = max(self.most, self.running)
            await asyncio.sleep(0.01)
            self.running -= 1
            return '{"results": []}'

    chat = Counting()
    chunks = [(i, f"FixtureNet reaches 9{i}.5 on ToySet.") for i in range(8)]
    await MetricExtractor(chat, concurrency=3).extract(chunks)
    assert chat.most == 3


def test_the_graph_step_concurrency_is_a_setting(
    clean_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clean_env.setenv("LITELLM_BASE_URL", "http://llm")
    clean_env.setenv("LITELLM_API_KEY", "key")
    clean_env.delenv("GRAPH_LLM_CONCURRENCY", raising=False)
    assert IngestSettings().graph_llm_concurrency == DEFAULT_LLM_MAX_ASYNC == 4
    clean_env.setenv("GRAPH_LLM_CONCURRENCY", "16")
    assert IngestSettings().graph_llm_concurrency == 16
    clean_env.setenv("GRAPH_LLM_CONCURRENCY", "0")
    with pytest.raises(ValueError, match="graph_llm_concurrency"):
        IngestSettings()

    # LightRAG checks that its connection variables exist; nothing is connected.
    for name in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DATABASE", "NEO4J_URI"):
        clean_env.setenv(name, "unused")
    for name in ("NEO4J_USERNAME", "NEO4J_PASSWORD"):
        clean_env.setenv(name, "unused")
    common: dict[str, Any] = {
        "chat": FakeChat(),
        "embedder": FakeEmbedder(),
        "embedding_model": "test/embedding",
        "working_dir": tmp_path,
        "tokenizer": byte_tokenizer(),
    }
    assert build_lightrag("pabc", **common).llm_model_max_async == 4
    assert build_lightrag("pabc", llm_max_async=12, **common).llm_model_max_async == 12


def test_settings_need_explicit_graph_passwords_in_production(
    clean_env: pytest.MonkeyPatch,
) -> None:
    for name in IngestSettings.model_fields:
        clean_env.delenv(name.upper(), raising=False)
    clean_env.setenv("LITELLM_BASE_URL", "http://llm")
    clean_env.setenv("LITELLM_API_KEY", "key")
    settings = IngestSettings()
    assert settings.lightrag_environment()["POSTGRES_USER"] == "citeguard_lightrag"
    assert settings.lightrag_environment()["NEO4J_USERNAME"] == "neo4j"
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db/x")
    clean_env.setenv("RABBITMQ_URL", "amqp://u:p@mq/")
    with pytest.raises(ValueError) as error:
        IngestSettings()
    assert "POSTGRES_PASSWORD" in str(error.value)
    assert "NEO4J_PASSWORD" in str(error.value)
    clean_env.setenv("POSTGRES_PASSWORD", "real")
    clean_env.setenv("NEO4J_PASSWORD", "real")
    assert IngestSettings().neo4j_password.get_secret_value() == "real"


# ------------------------------------------------- PostgreSQL, Neo4j, LightRAG


@pytest.fixture
def lightrag_env(migrated_database: URL, neo4j: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """LightRAG's connection variables, pointed at the throwaway database."""
    for name, value in {
        "POSTGRES_HOST": migrated_database.host or "127.0.0.1",
        "POSTGRES_PORT": str(migrated_database.port or 5432),
        "POSTGRES_USER": "citeguard_lightrag",
        "POSTGRES_PASSWORD": os.environ.get("LIGHTRAG_DB_PASSWORD") or "citeguard_lightrag_dev",
        "POSTGRES_DATABASE": migrated_database.database or "",
        "NEO4J_URI": neo4j.uri,
        "NEO4J_USERNAME": neo4j.username,
        "NEO4J_PASSWORD": neo4j.password,
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("WORKSPACE", "POSTGRES_WORKSPACE", "NEO4J_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)


class Graph:
    """The indexer and its parts, as the worker assembles them."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        neo4j: Any,
        tmp_path: Path,
        chat: FakeChat,
    ) -> None:
        self.chat = chat
        self.lightrag = LightRagIndex(
            chat=chat,
            embedder=FakeEmbedder(),
            embedding_model="test/embedding",
            working_dir=tmp_path / "lightrag",
            tokenizer=byte_tokenizer(),
        )
        self.store = GraphStore(neo4j.driver)
        self.indexer = KnowledgeGraphIndexer(
            sessions, self.lightrag, MetricExtractor(chat), self.store
        )


@pytest.fixture
async def graph(
    lightrag_env: None,
    sessions: async_sessionmaker[AsyncSession],
    neo4j: Any,
    tmp_path: Path,
) -> Any:
    built = Graph(sessions, neo4j, tmp_path, FakeChat())
    await built.store.ensure_schema()
    try:
        yield built
    finally:
        await built.lightrag.close()


async def add_project(sessions: async_sessionmaker[AsyncSession], neo4j: Any) -> Project:
    workspace = neo4j.workspace()
    async with sessions() as session, session.begin():
        user = User(email=f"{uuid.uuid4().hex}@example.org", auth_provider="dev_local")
        session.add(user)
        await session.flush()
        project = Project(owner_id=user.id, title="Thesis", lightrag_workspace=workspace)
        session.add(project)
    return project


async def add_paper(
    sessions: async_sessionmaker[AsyncSession],
    storage: Path,
    project: Project,
    cite_key: str,
    title: str,
    doi: str | None = None,
) -> IngestPaperRequested:
    data = f"%PDF fictional {cite_key} {uuid.uuid4()}".encode()
    digest = hashlib.sha256(data).hexdigest()
    paper_id = generate_uuidv7()
    async with sessions() as session, session.begin():
        session.add(
            Paper(
                id=paper_id,
                project_id=project.id,
                cite_key=cite_key,
                doc_sha256=digest,
                title=title,
                pub_year=2023,
                doi=doi,
            )
        )
    target = storage / f"{project.id}/{paper_id}.pdf"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return IngestPaperRequested(
        paper_id=paper_id,
        project_id=project.id,
        lightrag_workspace=project.lightrag_workspace,
        cite_key=cite_key,
        pdf_path=f"{project.id}/{paper_id}.pdf",
        doc_sha256=digest,
        requested_at=datetime.now(UTC),
    )


def ingest_service(
    sessions: async_sessionmaker[AsyncSession],
    storage: Path,
    pages: Sequence[tuple[int, str]],
    graph: Any,
) -> IngestService:
    return IngestService(
        sessions,
        storage,
        TextParser(pages),
        FakeEmbedder(),
        None,
        sleep=no_sleep,
        row_wait_seconds=1.0,
        graph=graph,
    )


async def cypher(neo4j: Any, query: Any, **params: Any) -> list[dict[str, Any]]:
    records, _, _ = await neo4j.driver.execute_query(query, params)
    return [record.data() for record in records]


async def status_of(sessions: async_sessionmaker[AsyncSession], paper_id: uuid.UUID) -> str:
    async with sessions() as session:
        status = await session.scalar(select(Paper.ingest_status).where(Paper.id == paper_id))
    assert status is not None
    return status


async def ingest_both(
    sessions: async_sessionmaker[AsyncSession], storage: Path, project: Project, graph: Graph
) -> tuple[IngestPaperRequested, IngestPaperRequested]:
    first = await add_paper(sessions, storage, project, "okafor2023", FIRST_TITLE, FIRST_DOI)
    second = await add_paper(sessions, storage, project, "lindqvist2024", SECOND_TITLE)
    for request, pages in ((first, FIRST), (second, SECOND)):
        result = await ingest_service(sessions, storage, pages, graph.indexer).ingest(request)
        assert result.outcome is Outcome.INDEXED
        assert isinstance(result.graph, GraphResult)
        assert "graph" in (result.seconds or {})
    return first, second


async def test_ingest_builds_the_typed_graph_and_the_lightrag_graph(
    sessions: async_sessionmaker[AsyncSession], neo4j: Any, graph: Graph, tmp_path: Path
) -> None:
    project = await add_project(sessions, neo4j)
    workspace = project.lightrag_workspace
    first, second = await ingest_both(sessions, tmp_path, project, graph)
    assert await status_of(sessions, first.paper_id) == "INDEXED"
    assert await status_of(sessions, second.paper_id) == "INDEXED"

    papers = await cypher(
        neo4j,
        "MATCH (p:Paper {workspace: $ws}) RETURN p.cite_key AS key, p.title AS title, "
        "p.doi AS doi, p.year AS year ORDER BY key",
        ws=workspace,
    )
    assert papers == [
        {"key": "lindqvist2024", "title": SECOND_TITLE, "doi": None, "year": 2023},
        {"key": "okafor2023", "title": FIRST_TITLE, "doi": FIRST_DOI, "year": 2023},
    ]
    results = await cypher(
        neo4j,
        "MATCH (p:Paper {workspace: $ws})-[:CONTAINS]->(c:Chunk)<-[:EXTRACTED_FROM]-"
        "(r:MetricResult)<-[:REPORTED_METRIC]-(m:Method), (r)-[:ON_DATASET]->(d:Dataset) "
        "RETURN p.cite_key AS paper, m.name AS method, d.name AS dataset, r.name AS metric, "
        "r.value AS value, r.split AS split, c.page_number AS page ORDER BY paper",
        ws=workspace,
    )
    assert results == [
        {
            "paper": "lindqvist2024",
            "method": "FixtureNet",
            "dataset": "ToySet",
            "metric": "accuracy",
            "value": 89.5,
            "split": "test",
            "page": 1,
        },
        {
            "paper": "okafor2023",
            "method": "FixtureNet",
            "dataset": "ToySet",
            "metric": "accuracy",
            "value": 91.8,
            "split": "test",
            "page": 2,
        },
    ]
    roles = await cypher(
        neo4j,
        "MATCH (p:Paper {workspace: $ws})-[e:PROPOSES|EVALUATES]->(m:Method) "
        "RETURN p.cite_key AS paper, type(e) AS role ORDER BY paper",
        ws=workspace,
    )
    assert roles == [
        {"paper": "lindqvist2024", "role": "EVALUATES"},
        {"paper": "okafor2023", "role": "PROPOSES"},
    ]
    assert await cypher(
        neo4j,
        "MATCH (a:Paper {workspace: $ws})-[:CITES]->(b:Paper) "
        "RETURN a.cite_key AS citing, b.cite_key AS cited",
        ws=workspace,
    ) == [{"citing": "lindqvist2024", "cited": "okafor2023"}]
    assert await cypher(
        neo4j,
        "MATCH (a:Paper {workspace: $ws})-[c:CONTRADICTS]->(b:Paper) "
        "RETURN a.cite_key AS paper, b.cite_key AS other, c.metric AS metric, "
        "c.value AS value, c.other_value AS other_value",
        ws=workspace,
    ) == [
        {
            "paper": "lindqvist2024",
            "other": "okafor2023",
            "metric": "accuracy",
            "value": "89.5",
            "other_value": "91.8",
        }
    ]
    # The invented 99.9 never reached the graph.
    assert (
        await cypher(
            neo4j, "MATCH (r:MetricResult {workspace: $ws, value: 99.9}) RETURN r", ws=workspace
        )
        == []
    )
    # Every chunk is a node, with the id of its paper_chunks row.
    async with sessions() as session:
        chunk_ids = set((await session.scalars(select(PaperChunk.id))).all())
    nodes = await cypher(
        neo4j, "MATCH (c:Chunk {workspace: $ws}) RETURN c.chunk_id AS id", ws=workspace
    )
    assert {uuid.UUID(node["id"]) for node in nodes} == chunk_ids

    # LightRAG: its entities under the workspace label, its documents in PostgreSQL.
    entities = await cypher(neo4j, f"MATCH (n:`{workspace}`) RETURN n.entity_id AS id ORDER BY id")
    assert entities == [{"id": "FixtureNet"}, {"id": "ToySet"}]
    async with sessions() as session:
        docs = (
            await session.execute(
                text(
                    "SELECT id, status, chunks_count FROM lightrag.lightrag_doc_status "
                    "WHERE workspace = :ws ORDER BY id"
                ),
                {"ws": workspace},
            )
        ).all()
    assert sorted(docs) == sorted(
        (paper_doc_id(request.paper_id), "processed", 2) for request in (first, second)
    )
    assert graph.chat.extraction_calls >= 4  # one per chunk, plus gleaning


async def test_two_projects_do_not_see_each_others_graph(
    sessions: async_sessionmaker[AsyncSession], neo4j: Any, graph: Graph, tmp_path: Path
) -> None:
    one = await add_project(sessions, neo4j)
    other = await add_project(sessions, neo4j)
    await ingest_both(sessions, tmp_path, one, graph)
    # The other project uploads the same first paper only.
    request = await add_paper(sessions, tmp_path, other, "okafor2023", FIRST_TITLE, FIRST_DOI)
    await ingest_service(sessions, tmp_path, FIRST, graph.indexer).ingest(request)

    counts = await cypher(
        neo4j,
        "MATCH (n) WHERE n.workspace IN $names "
        "RETURN n.workspace AS ws, labels(n)[0] AS label, count(*) AS n ORDER BY ws, label",
        names=[one.lightrag_workspace, other.lightrag_workspace],
    )
    by_workspace = {(row["ws"], row["label"]): row["n"] for row in counts}
    assert by_workspace[(one.lightrag_workspace, "Paper")] == 2
    assert by_workspace[(other.lightrag_workspace, "Paper")] == 1
    assert by_workspace[(other.lightrag_workspace, "MetricResult")] == 1
    # No edge joins two workspaces, and the other project has no CITES or CONTRADICTS.
    assert await cypher(
        neo4j,
        "MATCH (a)-[r]-(b) WHERE a.workspace IN $names AND a.workspace <> b.workspace "
        "RETURN count(r) AS n",
        names=[one.lightrag_workspace, other.lightrag_workspace],
    ) == [{"n": 0}]
    assert await cypher(
        neo4j,
        "MATCH (:Paper {workspace: $ws})-[r:CITES|CONTRADICTS]->() RETURN count(r) AS n",
        ws=other.lightrag_workspace,
    ) == [{"n": 0}]
    # LightRAG keeps its entities apart by label.
    for project in (one, other):
        rows = await cypher(neo4j, f"MATCH (n:`{project.lightrag_workspace}`) RETURN count(n) AS n")
        assert rows == [{"n": 2}]


async def test_indexing_a_paper_again_does_not_duplicate_it(
    sessions: async_sessionmaker[AsyncSession], neo4j: Any, graph: Graph, tmp_path: Path
) -> None:
    project = await add_project(sessions, neo4j)
    workspace = project.lightrag_workspace
    first, second = await ingest_both(sessions, tmp_path, project, graph)

    query = (
        "MATCH (n) WHERE n.workspace = $ws OR $ws IN labels(n) "
        "OPTIONAL MATCH (n)-[r]->() RETURN count(DISTINCT n) AS nodes, count(r) AS edges"
    )
    before = await cypher(neo4j, query, ws=workspace)
    async with sessions() as session:
        paper = await session.get(Paper, second.paper_id)
        chunks = (
            await session.scalars(select(PaperChunk).where(PaperChunk.paper_id == second.paper_id))
        ).all()
    assert paper is not None
    # As after a redelivery: the same paper and chunks go through the graph step again.
    result = await graph.indexer.index(paper, chunks)
    assert result == GraphResult(results=1, cites=1, cited_by=0, contradictions=1)
    assert await cypher(neo4j, query, ws=workspace) == before


async def test_a_graph_failure_leaves_the_paper_pending_for_a_retry(
    lightrag_env: None,
    sessions: async_sessionmaker[AsyncSession],
    neo4j: Any,
    tmp_path: Path,
) -> None:
    failing = Graph(sessions, neo4j, tmp_path, FakeChat(fail=True))
    project = await add_project(sessions, neo4j)
    request = await add_paper(sessions, tmp_path, project, "okafor2023", FIRST_TITLE, FIRST_DOI)
    try:
        with pytest.raises(Exception):  # noqa: B017 - LightRAG wraps the model's error
            await ingest_service(sessions, tmp_path, FIRST, failing.indexer).ingest(request)
    finally:
        await failing.lightrag.close()
    assert await status_of(sessions, request.paper_id) == "PENDING"
    # The chunks are written; the retry replaces them.
    async with sessions() as session:
        count = await session.scalar(
            select(text("count(*)"))
            .select_from(PaperChunk)
            .where(PaperChunk.paper_id == request.paper_id)
        )
    assert count == 2

    working = Graph(sessions, neo4j, tmp_path, FakeChat())
    try:
        result = await ingest_service(sessions, tmp_path, FIRST, working.indexer).ingest(request)
    finally:
        await working.lightrag.close()
    assert result.outcome is Outcome.INDEXED
    assert await status_of(sessions, request.paper_id) == "INDEXED"


@pytest.mark.live
async def test_live_graph_models(tmp_path: Path) -> None:
    """The fast model through LiteLLM: LightRAG's extraction format and the strict
    result schema. Needs LITELLM_BASE_URL and LITELLM_API_KEY (and MODEL_FAST)."""
    base_url, api_key = os.environ.get("LITELLM_BASE_URL"), os.environ.get("LITELLM_API_KEY")
    if not (base_url and api_key):
        pytest.skip("LITELLM_BASE_URL and LITELLM_API_KEY are not set")
    chat = LiteLlmChat(base_url, api_key, os.environ.get("MODEL_FAST") or "openai/gpt-6-luna")
    try:
        facts = await MetricExtractor(chat).extract(
            [(0, "Table 2: | Model | Top-1 | | FixtureNet | 91.8 | | BaselineNet | 88.0 |")],
            title=FIRST_TITLE,
        )
        answer = await model_function(chat)(
            "Reply with the single word: ready", system_prompt="You are terse."
        )
    finally:
        await chat.close()
    assert {fact.value_text for fact in facts} >= {"91.8", "88.0"}
    assert answer.strip()


def _probe_after_import(module: str, cwd: Path) -> str:
    """What `CITEGUARD_DOTENV_PROBE` is after importing `module` in a fresh
    interpreter whose working directory has a `.env` that sets it."""
    (cwd / ".env").write_text("CITEGUARD_DOTENV_PROBE=leaked\n")
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHON_DOTENV_DISABLED", "CITEGUARD_DOTENV_PROBE"}
    }
    code = f"import os, {module}; print(os.environ.get('CITEGUARD_DOTENV_PROBE'))"
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True, check=True
    )
    return result.stdout.strip().splitlines()[-1]


def test_importing_lightrag_through_app_graph_reads_no_env_file(tmp_path: Path) -> None:
    # LightRAG alone loads the working directory's .env when imported (the control);
    # through `app.graph` it must not, or a host run picks up the LangFuse keys.
    assert _probe_after_import("lightrag.lightrag", tmp_path) == "leaked"
    assert _probe_after_import("app.graph.lightrag_index", tmp_path) == "None"
