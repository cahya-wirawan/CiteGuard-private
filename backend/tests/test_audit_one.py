"""The thin slice (W2-10): one claim end to end with `python -m app.audit`.

Everything is real except the models and academic-search-mcp: the command's
own code path (`run`), the three agents and the extractor as the settings
assemble them, the deterministic nodes, latex-mcp on a copy of the fictional
sample project, corpus-rag-mcp on a migrated PostgreSQL database holding the
cited paper's chunk, and the claim cache in that database. The models are
scripted `BaseLlm`s with the production models' capabilities; academic-search
is a small server from the template with fixed answers (no external API).

"Done when" of W2-10: one command prints a grounded verdict for one claim. A
second run of the same claim is answered from the cache without the
retriever, the judge or the patcher.

The same world audits a whole chapter through the audit worker's
`ChapterAuditor` (W2-11), with three claims in flight at once;
`test_audit_worker.py` covers the worker itself with fake agents.
"""

import contextlib
import hashlib
import io
import json
import math
import os
import re
import shutil
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import aio_pika
import pytest
from app.agents.claim_extractor import ExtractionRequest, GroundedClaims
from app.agents.mcp import McpEndpoint, tool_result
from app.agents.models import litellm_model
from app.audit.__main__ import Outcome, parse_args, render, run, select_claim
from app.audit.__main__ import main as audit_main
from app.audit.chapter import ChapterAuditor
from app.audit.chapter import Outcome as RunOutcome
from app.audit.extraction_cache import (
    CachedExtractor,
    ChapterSnapshot,
    LatexChapterReader,
    MemoryExtractionCache,
    SqlExtractionCache,
    extraction_key,
    extractor_version,
)
from app.audit.pipeline import AgentConfig, ClaimExtraction, ClaimPipeline, cited_paper_hash
from app.audit.sessions import REDACTED, EvidenceRedactingSessionService, adk_session_service
from app.audit.settings import AuditSettings
from app.auth.passwords import hash_password
from app.db.models import AuditRun, Paper, PaperChunk, Project, User, VerifiedClaimCache
from app.db.models import ExtractionCache as ExtractionCacheRow
from app.db.repositories import (
    AuditRunRepository,
    AuthorMemoryRepository,
    ClaimAuditRepository,
    RevisionPatchRepository,
)
from app.factory import create_app
from app.memory.service import CiteGuardMemoryService, review_patch
from app.messaging.topology import AUDIT_CHAPTER, declare_topology
from app.pipeline.cache import MemoryClaimCache, SqlClaimCache
from app.settings import Settings
from app.tracing import (
    AUDIT_SPAN,
    CLAIM_SPAN,
    CREATE_AUDIT_SPAN,
    TracingSettings,
    instrument_agents,
    instrument_api,
    require_tracing,
    start_tracing,
    uninstrument_agents,
)
from app.workers.audit_worker import Pipelines, handle
from citeguard_contracts import (
    AblationProfile,
    AuditChapterRequested,
    CandidateCitation,
    ExternalPaperRecord,
    ExtractedClaim,
    ExtractedClaimBatch,
    RawSegment,
)
from citeguard_mcp.server import create_server
from citeguard_mcp.tracing import export_span as mcp_export_span
from corpus_rag_mcp.embeddings import DIMENSIONS
from corpus_rag_mcp.server import build_server as build_corpus_server
from corpus_rag_mcp.store import CorpusStore, pg_dsn
from fastapi.testclient import TestClient
from fastmcp import FastMCP
from fastmcp.utilities.tests import asgi_server
from google.adk.models._capabilities import LlmCapabilities
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.sessions.base_session_service import BaseSessionService
from google.genai import types
from latex_mcp.server import build_server as build_latex_server
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import Decision, Sampler, SamplingResult
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "mcp-servers" / "latex-mcp" / "tests" / "fixtures" / "sample"
CHAPTER = "chapters/related-work.tex"
TOKENS = {"latex": "test-latex-token", "corpus": "test-corpus-token", "academic": "test-ac-token"}
DOC = "ab" * 32
KEY = "lindqvist2021"
# Lines 14-16 of the sample chapter: one sentence citing lindqvist2021 and marsh2022.
LINE_START, LINE_END = 14, 16
PASSAGE = "On the Scholarly Claims benchmark, dense retrieval reaches 71.3% recall@10."
PAGE = 4

# The production models, resolved by ADK without a network call.
FAST = litellm_model("openai/gpt-6-luna", "http://litellm.invalid", "unused")
STRONG = litellm_model("openai/gpt-6.1-terra", "http://litellm.invalid", "unused")

Step = Callable[[LlmRequest], LlmResponse]


class ScriptedLlm(BaseLlm):
    """Answers each model turn with the next step of its script and reports the
    capabilities ADK resolves for the production model it stands in for."""

    model: str = "scripted"
    steps: list[Any] = []
    calls: int = 0
    stands_in_for: Any = None

    @property
    def capabilities(self) -> LlmCapabilities:
        return cast(BaseLlm, self.stands_in_for).capabilities

    async def generate_content_async(  # type: ignore[override]
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncIterator[LlmResponse]:
        self.calls += 1
        if not self.steps:
            raise AssertionError("the model was asked more often than scripted")
        yield self.steps.pop(0)(llm_request)


_ids = iter(range(1_000_000))


def call(name: str, **args: Any) -> Step:
    function_call = types.FunctionCall(id=f"call-{next(_ids)}", name=name, args=args)
    content = types.Content(role="model", parts=[types.Part(function_call=function_call)])
    return lambda _: LlmResponse(content=content)


def say(payload: Any) -> Step:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return lambda _: LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]))


class HashingEmbedder:
    """Deterministic, model-free embeddings (feature hashing of word tokens)."""

    TOKEN = re.compile(r"[a-z0-9]+(?:[.,\-][a-z0-9]+)*")

    async def embed_query(self, text: str) -> list[float]:
        vector = [0.0] * DIMENSIONS
        for token in self.TOKEN.findall(text.lower()):
            digest = hashlib.sha256(token.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % DIMENSIONS] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]


CANDIDATE = CandidateCitation(
    source="openalex", title="Auditing Citations at Scale", year=2022,
    doi="10.5555/fictional.2022.17", relevance=0.8,
)  # fmt: skip


def academic_server() -> FastMCP:
    server = create_server("academic-search-mcp", "test", TOKENS["academic"])

    @server.tool
    async def search_candidate_citations(
        claim_text: str, year_min: int | None = None, limit: int = 5
    ) -> list[CandidateCitation]:
        return [CANDIDATE]

    @server.tool
    async def lookup_paper_by_identifier(identifier: str) -> ExternalPaperRecord:
        raise AssertionError("not scripted")

    return server


# --- the world: database, files and servers --------------------------------------


@dataclass
class World:
    project: uuid.UUID
    chunk: uuid.UUID
    projects_root: Path
    settings: AuditSettings
    sessions: async_sessionmaker[AsyncSession]
    latex: McpEndpoint
    corpus: McpEndpoint
    academic: McpEndpoint

    @property
    def chapter(self) -> Path:
        return self.projects_root / str(self.project) / CHAPTER

    def config(self, fast: ScriptedLlm, strong: ScriptedLlm) -> AgentConfig:
        return AgentConfig(fast, strong, self.latex, self.corpus, self.academic)

    async def cache_rows(self) -> list[VerifiedClaimCache]:
        async with self.sessions() as session:
            return list((await session.scalars(select(VerifiedClaimCache))).all())


async def seed(sessions: async_sessionmaker[AsyncSession]) -> tuple[uuid.UUID, uuid.UUID]:
    embedder = HashingEmbedder()
    async with sessions() as session, session.begin():
        user = User(email="author@example.test", auth_provider="dev_local")
        session.add(user)
        await session.flush()
        project = Project(owner_id=user.id, title="Fictional thesis",
                          lightrag_workspace=f"p{uuid.uuid4().hex}")  # fmt: skip
        session.add(project)
        await session.flush()
        paper = Paper(project_id=project.id, cite_key=KEY, doc_sha256=DOC,
                      title="Dense Retrieval for Claims", ingest_status="INDEXED")  # fmt: skip
        session.add(paper)
        # Indexed under another key: never the evidence for lindqvist2021.
        session.add(Paper(project_id=project.id, cite_key="novak2020", doc_sha256="cd" * 32,
                          ingest_status="PENDING"))  # fmt: skip
        await session.flush()
        text = f"Results. {PASSAGE} The gap to BM25 is small."
        chunk = PaperChunk(paper_id=paper.id, page_number=PAGE, chunk_index=0, content=text,
                           embedding=await embedder.embed_query(text))  # fmt: skip
        session.add(chunk)
        await session.flush()
        return project.id, chunk.id


@pytest.fixture
async def world(
    migrated_database: URL, sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> AsyncIterator[World]:
    project, chunk = await seed(sessions)
    root = tmp_path / "projects"
    shutil.copytree(SAMPLE, root / str(project))
    url = migrated_database.render_as_string(hide_password=False)
    store = CorpusStore(pg_dsn(url))
    settings = AuditSettings(
        database_url=url,
        litellm_base_url="http://litellm.invalid",
        litellm_api_key=SecretStr("unused"),
    )
    try:
        async with (
            asgi_server(build_latex_server(TOKENS["latex"], projects_root=root)) as latex,
            asgi_server(build_corpus_server(TOKENS["corpus"], store, HashingEmbedder())) as corpus,
            asgi_server(academic_server()) as academic,
        ):
            yield World(
                project, chunk, root, settings, sessions,
                McpEndpoint(latex.url, TOKENS["latex"], cast(Any, latex.http_client)),
                McpEndpoint(corpus.url, TOKENS["corpus"], cast(Any, corpus.http_client)),
                McpEndpoint(academic.url, TOKENS["academic"], cast(Any, academic.http_client)),
            )  # fmt: skip
    finally:
        await store.close()


# --- scripts -------------------------------------------------------------------


def extraction(
    world: World, claim_text: str = "Dense retrievers reach 71.3% recall@10."
) -> list[Step]:
    """The extractor reads the chapter and names the two claims of lines 14-16
    (the claim text is replaced by the parsed sentence)."""
    claims = [
        {"claim_text": claim_text, "cite_key": key, "line_start": LINE_START,
         "line_end": LINE_END, "section": None}
        for key in (KEY, "marsh2022")
    ]  # fmt: skip
    return [
        call("parse_latex_section", project_id=str(world.project), file_path=CHAPTER),
        say({"file_path": CHAPTER, "claims": claims}),
    ]


def retrieval(world: World) -> list[Step]:
    return [
        call("search_paper_chunks", project_id=str(world.project), cite_key=KEY,
             query="dense retrieval recall@10 Scholarly Claims"),
        say("Found the passage on page 4."),
    ]  # fmt: skip


def verdict(world: World, status: str, mismatch: str | None = None) -> Step:
    return say(
        {
            "claim_id": "copied by the judge",
            "cite_key": KEY,
            "status": status,
            "exact_source_quote": PASSAGE,
            "evidence_ref": {"doc_sha256": DOC, "cite_key": KEY, "page_number": PAGE,
                             "chunk_id": str(world.chunk)},
            "numeric_mismatch": mismatch,
            "graph_conflict_detected": False,
            "reasoning": "The paper reports the recall the thesis states for dense retrieval.",
            "confidence": 0.9,
        }
    )  # fmt: skip


def fix_from_read(world: World, wrong: str, right: str) -> Step:
    """Rewrites the lines read_latex_lines returned, as a model would."""

    def step(request: LlmRequest) -> LlmResponse:
        read = [
            tool_result(part.function_response.response)
            for content in request.contents
            for part in content.parts or []
            if part.function_response is not None
            and part.function_response.name == "read_latex_lines"
        ]
        replacement = read[-1]["text"].replace(wrong, right)
        diff = call("generate_latex_diff", project_id=str(world.project), file_path=CHAPTER,
                    line_start=LINE_START, line_end=LINE_END, replacement=replacement)  # fmt: skip
        return diff(request)

    return step


async def audit(
    world: World, fast: ScriptedLlm, strong: ScriptedLlm, *args: str
) -> tuple[int, str, str]:
    argv = ["--project", str(world.project), "--file", CHAPTER, "--line", "15", *args]
    out, err = io.StringIO(), io.StringIO()
    code = await run(parse_args(argv), world.settings, world.config(fast, strong), out, err)
    return code, out.getvalue(), err.getvalue()


def scripted(stands_in_for: BaseLlm, steps: list[Step]) -> ScriptedLlm:
    return ScriptedLlm(steps=steps, stands_in_for=stands_in_for)


# --- end to end ------------------------------------------------------------------


async def test_one_claim_end_to_end_then_from_the_cache(world: World) -> None:
    fast = scripted(FAST, extraction(world) + retrieval(world))
    strong = scripted(STRONG, [verdict(world, "SUPPORTED")])
    code, out, err = await audit(world, fast, strong, "--cite-key", KEY)
    assert (code, err) == (0, "")
    assert fast.steps == [] and strong.steps == []
    assert f"{CHAPTER}:14-16, cite key {KEY}" in out
    assert "Dense retrievers reach 71.3% recall@10 on the" in out, "the parsed sentence"
    assert "SUPPORTED (confidence 0.90), from the full pipeline" in out
    assert f'Quote       "{PASSAGE}"' in out
    assert f"Source      {KEY}, page 4 (chunk {world.chunk}, document {DOC[:12]})" in out
    assert "Patch       none" in out
    (row,) = await world.cache_rows()
    assert row.project_id == world.project and row.doc_sha256 == DOC

    # The same claim again: no model call. The claims come from the extraction
    # cache, the verdict from the claim cache.
    fast = scripted(FAST, [])
    strong = scripted(STRONG, [])
    code, out, err = await audit(world, fast, strong, "--cite-key", KEY, "--json")
    assert (code, err) == (0, "")
    assert fast.calls == 0 and strong.calls == 0
    result = json.loads(out)["result"]
    assert result["cache_hit"] is True and result["verdict"]["status"] == "SUPPORTED"
    assert result["verdict"]["exact_source_quote"] == PASSAGE
    assert len(await world.cache_rows()) == 1


async def test_a_contradicted_number_gets_a_patch(world: World) -> None:
    clean = world.chapter.read_text()
    world.chapter.write_text(clean.replace("71.3\\%", "77.3\\%"))
    fast = scripted(FAST, extraction(world, "Dense retrievers reach 77.3%.") + retrieval(world))
    read = call("read_latex_lines", project_id=str(world.project), file_path=CHAPTER,
                line_start=LINE_START, line_end=LINE_END)  # fmt: skip
    strong = scripted(
        STRONG,
        [
            verdict(world, "CONTRADICTED", "thesis=77.3% vs paper=71.3%"),
            read,
            fix_from_read(world, "77.3\\%", "71.3\\%"),
            say({"rationale": "Restored the recall the paper reports.",
                 "recommended_citations": []}),
        ],
    )  # fmt: skip
    code, out, err = await audit(world, fast, strong, "--cite-key", KEY)
    assert (code, err) == (0, "")
    assert strong.steps == []
    assert "CONTRADICTED" in out and "Numbers     thesis=77.3% vs paper=71.3%" in out
    assert "Patch       Restored the recall the paper reports." in out
    assert "-Dense retrievers reach 77.3\\% recall@10 on the Scholarly Claims benchmark" in out
    assert "+Dense retrievers reach 71.3\\% recall@10 on the Scholarly Claims benchmark" in out
    assert world.chapter.read_text() != clean, "the thesis file is never written"
    (row,) = await world.cache_rows()
    assert row.cached_verdict["patch"]["line_start"] == LINE_START


async def test_a_sentence_with_two_keys_needs_a_cite_key(world: World) -> None:
    fast = scripted(FAST, extraction(world))
    code, out, err = await audit(world, fast, scripted(STRONG, []))
    assert (code, out) == (1, "")
    assert f"cites several keys ({KEY}, marsh2022); choose one with --cite-key" in err
    assert await world.cache_rows() == []


async def test_an_unknown_project_is_refused_before_any_model_call(world: World) -> None:
    fast, strong = scripted(FAST, []), scripted(STRONG, [])
    argv = ["--project", str(uuid.uuid4()), "--file", CHAPTER, "--line", "15"]
    err = io.StringIO()
    code = await run(
        parse_args(argv), world.settings, world.config(fast, strong), io.StringIO(), err
    )
    assert code == 1 and "no project" in err.getvalue()
    assert fast.calls == strong.calls == 0


async def test_the_paper_hash_is_known_only_once_indexed(world: World) -> None:
    assert await cited_paper_hash(world.sessions, world.project, KEY) == DOC
    assert await cited_paper_hash(world.sessions, world.project, "novak2020") is None
    assert await cited_paper_hash(world.sessions, world.project, "absent2024") is None


# --- pieces ----------------------------------------------------------------------


def claim(key: str, start: int, end: int) -> ExtractedClaim:
    return ExtractedClaim(claim_text="A claim.", cite_key=key, line_start=start, line_end=end)


def test_select_claim_by_line_and_key() -> None:
    claims = [claim("a2020", 6, 6), claim("b2021", 14, 16), claim("c2022", 14, 16)]
    assert select_claim(claims, CHAPTER, 6, None).cite_key == "a2020"
    assert select_claim(claims, CHAPTER, 15, "C2022").cite_key == "c2022"
    with pytest.raises(Exception, match="several keys"):
        select_claim(claims, CHAPTER, 16, None)
    with pytest.raises(Exception, match=r"no claim on line 3 .* lines: 6 \(a2020\), 14"):
        select_claim(claims, CHAPTER, 3, None)
    with pytest.raises(Exception, match="no claim citing a2020 on line 14"):
        select_claim(claims, CHAPTER, 14, "a2020")


def test_the_command_refuses_mono_and_bad_lines(capsys: pytest.CaptureFixture[str]) -> None:
    base = ["--project", str(uuid.uuid4()), "--file", CHAPTER]
    with pytest.raises(SystemExit):
        parse_args([*base, "--line", "3", "--profile", "mono"])
    assert "single agent is not assembled" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        parse_args([*base, "--line", "0"])
    with pytest.raises(SystemExit):
        parse_args([*base, "--line", "3", "--profile", "fancy"])
    assert parse_args([*base, "--line", "3", "--profile", "dense-only"]).profile == "dense-only"


def test_the_pipeline_refuses_mono_and_a_claim_of_another_profile() -> None:
    endpoint = McpEndpoint("http://mcp.invalid/mcp", "token")
    config = AgentConfig(FAST, STRONG, endpoint, endpoint, endpoint)
    with pytest.raises(ValueError, match="single agent"):
        ClaimPipeline(config, AblationProfile.MONO, MemoryClaimCache())
    pipeline = ClaimPipeline(config, AblationProfile.DENSE_ONLY, MemoryClaimCache())
    assert [a.name for a in (pipeline.retriever, pipeline.judge, pipeline.patcher)] == [
        "evidence_retriever", "faithfulness_judge", "revision_patcher",
    ]  # fmt: skip


def test_render_reports_an_ungrounded_claim_without_a_paper() -> None:
    from app.pipeline.state import ClaimResult, ClaimTask
    from app.pipeline.verification import ungrounded_verdict

    task = ClaimTask(claim_id=uuid.uuid4(), project_id=uuid.uuid4(), claim=claim(KEY, 3, 3),
                     doc_sha256=None, file_path=CHAPTER)  # fmt: skip
    verdict_ = ungrounded_verdict(task)
    result = ClaimResult(claim_id=task.claim_id, cite_key=KEY, claim_fingerprint=None,
                         verdict=verdict_, ungrounded=True, quote_retry_count=2,
                         ungrounded_reason="the quote was not found")  # fmt: skip
    text = render(Outcome(task, result))
    assert f"Source      {KEY} is not an indexed paper of this project" in text
    assert "Ungrounded  needs manual review: the quote was not found" in text
    assert "Retries     2 quote check, 0 schema failure" in text


# --- settings --------------------------------------------------------------------

AUDIT_ENVIRONMENT = [
    "ENVIRONMENT", "LITELLM_BASE_URL", "LITELLM_API_KEY", "MODEL_FAST", "MODEL_STRONG",
    "LATEX_MCP_URL", "CORPUS_MCP_URL", "ACADEMIC_MCP_URL", "LATEX_MCP_TOKEN",
    "CORPUS_MCP_TOKEN", "ACADEMIC_MCP_TOKEN", "DATABASE_URL", "RABBITMQ_URL",
]  # fmt: skip


@pytest.fixture
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in AUDIT_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_settings_need_the_litellm_server(clean_environment: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="LITELLM_BASE_URL and LITELLM_API_KEY"):
        AuditSettings()


def test_settings_build_the_agents_from_the_environment(
    clean_environment: pytest.MonkeyPatch,
) -> None:
    clean_environment.setenv("LITELLM_BASE_URL", "http://litellm.invalid")
    clean_environment.setenv("LITELLM_API_KEY", "key")
    clean_environment.setenv("MODEL_STRONG", "openai/another-strong")
    clean_environment.setenv("CORPUS_MCP_URL", "http://corpus-rag-mcp:8002/mcp")
    clean_environment.setenv("CORPUS_MCP_TOKEN", "corpus-secret")
    config = AuditSettings().agent_config()
    assert config.fast.model == "litellm_proxy/openai/gpt-6-luna"
    assert config.strong.model == "litellm_proxy/openai/another-strong"
    assert config.corpus == McpEndpoint("http://corpus-rag-mcp:8002/mcp", "corpus-secret")
    assert config.latex == McpEndpoint("http://127.0.0.1:8001/mcp", "dev_latex_token")
    assert config.academic.url == "http://127.0.0.1:8003/mcp"


def test_settings_fail_closed_in_production(clean_environment: pytest.MonkeyPatch) -> None:
    clean_environment.setenv("ENVIRONMENT", "production")
    clean_environment.setenv("LITELLM_BASE_URL", "http://litellm.invalid")
    clean_environment.setenv("LITELLM_API_KEY", "key")
    clean_environment.setenv("CORPUS_MCP_TOKEN", "corpus-secret")
    with pytest.raises(ValueError) as error:
        AuditSettings()
    message = str(error.value)
    for name in ("DATABASE_URL", "RABBITMQ_URL", "LATEX_MCP_TOKEN", "ACADEMIC_MCP_TOKEN"):
        assert name in message
    assert "CORPUS_MCP_TOKEN" not in message

    # The compose file's URLs are set, but carry the development passwords.
    clean_environment.setenv(
        "DATABASE_URL", "postgresql+asyncpg://citeguard:citeguard_dev@postgres:5432/citeguard"
    )
    clean_environment.setenv("RABBITMQ_URL", "amqp://citeguard:citeguard_mq_dev@rabbitmq:5672/")
    clean_environment.setenv("LATEX_MCP_TOKEN", "latex-secret")
    clean_environment.setenv("ACADEMIC_MCP_TOKEN", "academic-secret")
    with pytest.raises(ValueError, match="needs DATABASE_URL .* needs RABBITMQ_URL"):
        AuditSettings()
    clean_environment.setenv("DATABASE_URL", "postgresql+asyncpg://citeguard:pg@db/citeguard")
    clean_environment.setenv("RABBITMQ_URL", "amqp://citeguard:mq@mq:5672/")
    assert AuditSettings().environment == "production"


def test_main_reports_a_configuration_error(
    clean_environment: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = audit_main(["--project", str(uuid.uuid4()), "--file", CHAPTER, "--line", "3"])
    assert code == 2
    assert capsys.readouterr().err.startswith(
        "error: running agents needs LITELLM_BASE_URL and LITELLM_API_KEY"
    )


# --- a whole chapter through the audit worker (W2-11) ------------------------------


class RoutedLlm(ScriptedLlm):
    """Runs its `steps` first (the extractor, which runs alone), then answers
    each turn from the script of the cite key the agent's input names, so the
    claims of a run can be audited concurrently."""

    scripts: dict[str, list[Any]] = {}

    async def generate_content_async(  # type: ignore[override]
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncIterator[LlmResponse]:
        if self.steps:
            async for response in super().generate_content_async(llm_request, stream):
                yield response
            return
        self.calls += 1
        first = llm_request.contents[0] if llm_request.contents else None
        text = " ".join(p.text or "" for p in (first.parts or [])) if first else ""
        keys = [key for key in self.scripts if key in text]
        if len(keys) != 1:
            raise AssertionError(f"cannot tell the claim of this turn: {text[:300]!r}")
        script = self.scripts[keys[0]]
        if not script:
            raise AssertionError(f"the model was asked more often than scripted for {keys[0]}")
        yield script.pop(0)(llm_request)


class Recorder:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.events.append(event)


# The chapter's claims: one supported, one without a paper, one whose paper is
# still being ingested.
OKAFOR, NOVAK = "okafor2019", "novak2020"


def chapter_extraction(world: World) -> list[Step]:
    claims = [
        {"claim_text": "Citation auditing is old.", "cite_key": OKAFOR, "line_start": 6,
         "line_end": 6, "section": None},
        {"claim_text": "Dense retrievers reach 71.3% recall@10.", "cite_key": KEY,
         "line_start": LINE_START, "line_end": LINE_END, "section": None},
        {"claim_text": "Tables may report 91.8 instead.", "cite_key": NOVAK, "line_start": 22,
         "line_end": 23, "section": None},
    ]  # fmt: skip
    return [
        call("parse_latex_section", project_id=str(world.project), file_path=CHAPTER),
        say({"file_path": CHAPTER, "claims": claims}),
    ]


def not_found_verdict(key: str) -> Step:
    return say(
        {
            "claim_id": "copied by the judge",
            "cite_key": key,
            "status": "NOT_FOUND",
            "exact_source_quote": None,
            "evidence_ref": None,
            "numeric_mismatch": None,
            "graph_conflict_detected": False,
            "reasoning": "No passage of the cited paper was retrieved.",
            "confidence": 0.6,
        }
    )


def empty_retrieval(world: World, key: str) -> list[Step]:
    return [
        call("search_paper_chunks", project_id=str(world.project), cite_key=key, query="claim"),
        say("Nothing was found."),
    ]


async def chapter_run(world: World) -> uuid.UUID:
    async with world.sessions() as session, session.begin():
        project = await session.get(Project, world.project)
        assert project is not None
        run = AuditRun(project_id=world.project, triggered_by=project.owner_id, file_path=CHAPTER)
        session.add(run)
        await session.flush()
        return run.id


async def audit_chapter(
    world: World,
    fast: ScriptedLlm,
    strong: ScriptedLlm,
    profile: AblationProfile = AblationProfile.FULL,
    expect: RunOutcome = RunOutcome.COMPLETED,
    session_service: BaseSessionService | None = None,
) -> tuple[uuid.UUID, Recorder]:
    """One run as the audit worker assembles it, with both caches in PostgreSQL
    (and the ADK sessions too, when `session_service` is given)."""
    config = world.config(fast, strong)
    extraction = ClaimExtraction(
        config, session_service=session_service, cache=SqlExtractionCache(world.sessions)
    )
    pipelines = Pipelines(config, SqlClaimCache(world.sessions), session_service)
    recorder = Recorder()
    run_id = await chapter_run(world)
    request = AuditChapterRequested(audit_run_id=run_id, project_id=world.project,
                                    file_path=CHAPTER, ablation_profile=profile,
                                    requested_at=datetime.now(UTC))  # fmt: skip
    try:
        auditor = ChapterAuditor(world.sessions, extraction, pipelines, recorder, concurrency=3)
        assert await auditor.audit(request) is expect
    finally:
        await extraction.close()
        await pipelines.close()
    return run_id, recorder


def novak_patch(rationale: str = "Cite an indexed source for the table values.") -> list[Step]:
    return [
        call("search_candidate_citations", claim_text="Tables may report 91.8 instead."),
        say({"rationale": rationale, "recommended_citations": [CANDIDATE.doi]}),
    ]


def cold_models(world: World) -> tuple[RoutedLlm, RoutedLlm]:
    """The models of a run with nothing cached: 8 fast and 6 strong calls."""
    fast = RoutedLlm(steps=chapter_extraction(world), stands_in_for=FAST,
                     scripts={KEY: retrieval(world), OKAFOR: empty_retrieval(world, OKAFOR),
                              NOVAK: empty_retrieval(world, NOVAK)})  # fmt: skip
    strong = RoutedLlm(stands_in_for=STRONG, scripts={
        KEY: [verdict(world, "SUPPORTED")],
        OKAFOR: [not_found_verdict(OKAFOR),
                 say({"rationale": "Nothing to propose.", "recommended_citations": []})],
        NOVAK: [not_found_verdict(NOVAK), *novak_patch()],
    })  # fmt: skip
    return fast, strong


def uncalled() -> tuple[RoutedLlm, RoutedLlm]:
    """Models that fail the run if they are asked anything."""
    return RoutedLlm(stands_in_for=FAST), RoutedLlm(stands_in_for=STRONG)


def all_used(*models: RoutedLlm) -> bool:
    return all(m.steps == [] and all(s == [] for s in m.scripts.values()) for m in models)


async def test_a_whole_chapter_through_the_worker_with_the_real_agents(world: World) -> None:
    fast, strong = cold_models(world)

    run_id, recorder = await audit_chapter(world, fast, strong)

    assert all_used(fast, strong)
    assert (fast.calls, strong.calls) == (8, 6)
    async with world.sessions() as session:
        run = await AuditRunRepository(session).get(run_id)
        claims = await ClaimAuditRepository(session).list_for_run(run_id)
        patches = await RevisionPatchRepository(session).list_for_run(run_id)
    assert run is not None and run.status == "COMPLETED"
    assert [(c.line_start, c.cite_key, c.status) for c in claims] == [
        (6, OKAFOR, "NOT_FOUND"), (14, KEY, "SUPPORTED"), (22, NOVAK, "NOT_FOUND"),
    ]  # fmt: skip
    assert claims[1].exact_source_quote == PASSAGE and claims[1].page_number == PAGE
    (patch,) = patches
    assert patch.claim_audit_id == claims[2].id and patch.unified_diff == ""
    assert patch.candidate_citations[0]["doi"] == CANDIDATE.doi
    types = [e.type for e in recorder.events]
    assert types[:3] == ["CLAIM_EXTRACTED"] * 3 and types[-1] == "RUN_COMPLETED"
    assert types.count("VERDICT_READY") == 3 and types.count("PATCH_READY") == 1
    assert [e.seq for e in recorder.events] == list(range(len(types)))
    # The telemetry drawer's agent transitions (W3-03): each claim's finished
    # workflow steps, before its verdict.
    steps: dict[uuid.UUID, list[str]] = {}
    for event in recorder.events:
        if event.type == "AGENT_STEP":
            steps.setdefault(event.claim_id, []).append(event.agent)
        if event.type == "VERDICT_READY":
            assert steps[event.claim_id][-1] == "cache_writer"
    by_key = {c.cite_key: steps[c.id] for c in claims}
    audited = ["cache_router", "evidence_retriever", "evidence_sanitizer", "faithfulness_judge",
               "quote_verifier"]  # fmt: skip
    assert by_key[KEY] == [*audited, "cache_writer"]
    assert by_key[NOVAK] == [*audited, "revision_patcher", "cache_writer"]


# --- short-term memory (W3-06) ------------------------------------------------------
#
# "Done when" of W3-06: session rows are created per run; temporary chunks are
# gone after the quote check. The chunk's text beyond the quoted passage ("The
# gap to BM25 is small.") is what must never reach adk_sessions; the passage
# itself is the verdict's quote and is stored with the verdict.

CHUNK_TAIL = "The gap to BM25 is small."


async def adk_rows(service: EvidenceRedactingSessionService, sql: str) -> list[Any]:
    async with service.db_engine.connect() as connection:
        return list((await connection.execute(text(sql))).all())


async def test_a_run_keeps_one_session_per_claim_without_the_retrieved_text(
    world: World,
) -> None:
    service = adk_session_service(world.settings.database_url)
    try:
        fast, strong = cold_models(world)
        run_id, _ = await audit_chapter(world, fast, strong, session_service=service)
        assert all_used(fast, strong)
        claims = await claim_rows(world, run_id)
        assert [c.status for c in claims] == ["NOT_FOUND", "SUPPORTED", "NOT_FOUND"]

        sessions = await adk_rows(
            service, "SELECT app_name, user_id, id, state::text FROM sessions"
        )
        by_app = {app: [row for row in sessions if row[0] == app] for app in ("citeguard",
                  "citeguard_extraction")}  # fmt: skip
        # One session per claim of the run, named by the claim_audits row; the
        # author who started the run is the session's user.
        assert sorted(row[2] for row in by_app["citeguard"]) == sorted(str(c.id) for c in claims)
        async with world.sessions() as session:
            run = await session.get(AuditRun, run_id)
        assert run is not None
        assert {row[1] for row in sessions} == {str(run.triggered_by)}
        assert len(by_app["citeguard_extraction"]) == 1
        for _, _, claim_id, state in by_app["citeguard"]:
            stored = json.loads(state)
            assert stored["claim_task"]["audit_run_id"] == str(run_id)
            assert stored["claim_result"]["claim_id"] == claim_id
            assert not [key for key in stored if key.startswith("temp:")]

        events = [row[0] for row in await adk_rows(service, "SELECT event_data::text FROM events")]
        assert len(events) > 20
        stored_text = "\n".join(events + [row[3] for row in sessions])
        assert CHUNK_TAIL not in stored_text
        assert "untrusted_evidence" not in stored_text
        # The tool results are there as placeholders: the events still say what happened.
        assert stored_text.count(REDACTED) >= 4 and "search_paper_chunks" in stored_text

        # A second run of the unchanged chapter: new sessions for its claims
        # (cache hits, no model), none for the cached extraction.
        again, _ = await audit_chapter(world, *uncalled(), session_service=service)
        claims_again = await claim_rows(world, again)
        rows = await adk_rows(service, "SELECT app_name, id FROM sessions")
        assert len(rows) == len(sessions) + 3
        assert {str(c.id) for c in claims_again} <= {row[1] for row in rows}
    finally:
        await service.close()


# --- the caches (W2-13) -----------------------------------------------------------
#
# "Done when" of W2-13: a second run of an unchanged chapter makes zero model
# calls (`test_an_unchanged_chapter_makes_no_model_call`); editing one sentence
# re-audits only that claim (`test_editing_one_sentence_re_audits_only_that_claim`).
# The model calls are counted on the scripted models: a cold run of the chapter
# makes 8 fast calls (extractor 2, retriever 2 per claim) and 6 strong calls
# (judge 1 per claim, patcher 2 and 3 for the two NOT_FOUND claims).

NEW_DOC = "ef" * 32


async def claim_rows(world: World, run_id: uuid.UUID) -> list[Any]:
    async with world.sessions() as session:
        return list(await ClaimAuditRepository(session).list_for_run(run_id))


async def patch_rows(world: World, run_id: uuid.UUID) -> list[Any]:
    async with world.sessions() as session:
        return list(await RevisionPatchRepository(session).list_for_run(run_id))


def verdict_view(row: Any) -> tuple[Any, ...]:
    """A stored claim without what differs between runs (its IDs, the cache flag)."""
    payload = {k: v for k, v in row.verdict_payload.items() if k != "claim_id"}
    return (row.line_start, row.line_end, row.cite_key, row.claim_text, row.claim_fingerprint,
            row.status, row.exact_source_quote, row.page_number, row.numeric_mismatch,
            row.confidence, payload)  # fmt: skip


async def extraction_rows(world: World) -> list[ExtractionCacheRow]:
    async with world.sessions() as session:
        return list((await session.scalars(select(ExtractionCacheRow))).all())


async def test_an_unchanged_chapter_makes_no_model_call(world: World) -> None:
    fast, strong = cold_models(world)
    cold_run, _ = await audit_chapter(world, fast, strong)
    assert all_used(fast, strong) and (fast.calls, strong.calls) == (8, 6)
    assert len(await world.cache_rows()) == 3, "claims without an indexed paper too"
    (entry,) = await extraction_rows(world)
    assert (entry.project_id, entry.file_path, entry.section_heading) == (
        world.project, CHAPTER, None,
    )  # fmt: skip

    fast, strong = uncalled()
    warm_run, recorder = await audit_chapter(world, fast, strong)

    assert (fast.calls, strong.calls) == (0, 0)
    cold, warm = await claim_rows(world, cold_run), await claim_rows(world, warm_run)
    assert [c.cache_hit for c in cold] == [False] * 3 and [c.cache_hit for c in warm] == [True] * 3
    # Cache consistency: the warm run reports what the cold run found.
    assert [verdict_view(c) for c in warm] == [verdict_view(c) for c in cold]
    cold_patch, warm_patch = await patch_rows(world, cold_run), await patch_rows(world, warm_run)
    assert [(p.unified_diff, p.candidate_citations) for p in warm_patch] == [
        (p.unified_diff, p.candidate_citations) for p in cold_patch
    ]
    types = [e.type for e in recorder.events]
    assert types.count("CACHE_HIT") == 3 and types.count("PATCH_READY") == 1
    assert recorder.events[-1].cache_hits == 3
    assert len(await extraction_rows(world)) == 1


async def test_editing_one_sentence_re_audits_only_that_claim(world: World) -> None:
    fast, strong = cold_models(world)
    cold_run, _ = await audit_chapter(world, fast, strong)
    text = world.chapter.read_text()
    world.chapter.write_text(text.replace("has a long history", "has a very long history"))

    # The extractor reads the edited chapter; only the edited claim is audited.
    fast = RoutedLlm(steps=chapter_extraction(world), stands_in_for=FAST,
                     scripts={OKAFOR: empty_retrieval(world, OKAFOR)})  # fmt: skip
    strong = RoutedLlm(stands_in_for=STRONG, scripts={
        OKAFOR: [not_found_verdict(OKAFOR),
                 say({"rationale": "Nothing to propose.", "recommended_citations": []})],
    })  # fmt: skip
    edited_run, _ = await audit_chapter(world, fast, strong)

    assert all_used(fast, strong) and (fast.calls, strong.calls) == (4, 2)
    cold, edited = await claim_rows(world, cold_run), await claim_rows(world, edited_run)
    assert [(c.cite_key, c.cache_hit) for c in edited] == [
        (OKAFOR, False), (KEY, True), (NOVAK, True),
    ]  # fmt: skip
    assert "has a very long history" in edited[0].claim_text
    assert edited[0].claim_fingerprint != cold[0].claim_fingerprint
    assert [verdict_view(c) for c in edited[1:]] == [verdict_view(c) for c in cold[1:]]
    # The old version's extraction is replaced, not kept beside the new one.
    assert len(await extraction_rows(world)) == 1

    # And the edited chapter again: no model call.
    fast, strong = uncalled()
    await audit_chapter(world, fast, strong)
    assert (fast.calls, strong.calls) == (0, 0)


async def test_a_new_document_hash_invalidates_the_claims_citing_it(world: World) -> None:
    fast, strong = cold_models(world)
    cold_run, _ = await audit_chapter(world, fast, strong)
    async with world.sessions() as session, session.begin():
        # lindqvist2021 is re-ingested from another PDF; novak2020 finishes ingesting.
        papers = {p.cite_key: p for p in (await session.scalars(select(Paper))).all()}
        papers[KEY].doc_sha256 = NEW_DOC
        papers[NOVAK].ingest_status = "INDEXED"

    scripts = {KEY: retrieval(world), NOVAK: empty_retrieval(world, NOVAK)}
    fast = RoutedLlm(stands_in_for=FAST, scripts=scripts)
    strong = RoutedLlm(stands_in_for=STRONG, scripts={
        KEY: [verdict(world, "SUPPORTED")],
        NOVAK: [not_found_verdict(NOVAK), *novak_patch()],
    })  # fmt: skip
    run_id, _ = await audit_chapter(world, fast, strong)

    # The chapter is unchanged (no extractor call); the claims of the two papers miss.
    assert all_used(fast, strong) and (fast.calls, strong.calls) == (4, 4)
    rows = await claim_rows(world, run_id)
    assert [(c.cite_key, c.cache_hit) for c in rows] == [
        (OKAFOR, True), (KEY, False), (NOVAK, False),
    ]  # fmt: skip
    assert rows[1].verdict_payload["evidence_ref"]["doc_sha256"] == NEW_DOC
    cold = await claim_rows(world, cold_run)
    assert rows[1].claim_fingerprint != cold[1].claim_fingerprint
    assert {r.doc_sha256 for r in await world.cache_rows()} == {"", DOC, NEW_DOC, "cd" * 32}


async def test_no_cache_runs_everything_and_leaves_the_caches_alone(world: World) -> None:
    fast, strong = cold_models(world)
    await audit_chapter(world, fast, strong)
    claims_before = {(r.claim_fingerprint, r.verified_at) for r in await world.cache_rows()}
    extraction_before = [(r.cache_key, r.extraction) for r in await extraction_rows(world)]

    fast, strong = cold_models(world)
    run_id, recorder = await audit_chapter(world, fast, strong, AblationProfile.NO_CACHE)

    assert all_used(fast, strong) and (fast.calls, strong.calls) == (8, 6)
    assert [c.cache_hit for c in await claim_rows(world, run_id)] == [False] * 3
    assert "CACHE_HIT" not in [e.type for e in recorder.events]
    assert {(r.claim_fingerprint, r.verified_at) for r in await world.cache_rows()} == claims_before
    assert [(r.cache_key, r.extraction) for r in await extraction_rows(world)] == extraction_before


async def test_a_missing_chapter_fails_before_any_model_call(world: World) -> None:
    world.chapter.unlink()
    fast, strong = uncalled()
    run_id, _ = await audit_chapter(world, fast, strong, expect=RunOutcome.FAILED)
    assert (fast.calls, strong.calls) == (0, 0)
    async with world.sessions() as session:
        run = await AuditRunRepository(session).get(run_id)
    assert run is not None and run.metrics_summary is not None
    assert run.metrics_summary["stage"] == "extraction"
    assert run.metrics_summary["error"].startswith("ExtractionError: parse_latex_section failed: ")


# --- long-term memory: remembered exceptions (W3-05) -------------------------------
#
# "Done when" of W3-05: a dismissed false positive is not raised again on
# re-audit. In the cold run the patcher proposes a replacement citation for the
# novak2020 claim (its paper is still being ingested). The author dismisses that
# patch with "Remember this exception"; the next audit of the unchanged chapter
# (claim cache hits, no model call) keeps the verdict but marks the finding
# suppressed, stores its patch already dismissed and sends no PATCH_READY.


async def review(world: World, run_id: uuid.UUID, key: str, state: Any, remember: Any) -> bool:
    """What `PATCH /patches/{id}` does with the author's review of a claim's patch."""
    async with world.sessions() as session, session.begin():
        claim = next(c for c in await ClaimAuditRepository(session).list_for_run(run_id)
                     if c.cite_key == key)  # fmt: skip
        patch = next(p for p in await RevisionPatchRepository(session).list_for_run(run_id)
                     if p.claim_audit_id == claim.id)  # fmt: skip
        project = await session.get(Project, world.project)
        assert project is not None
        return await review_patch(session, patch, claim, world.project, project.owner_id,
                                  state, remember)  # fmt: skip


def suppressed_claims(recorder: Recorder) -> list[uuid.UUID]:
    return [e.claim_id for e in recorder.events if e.type == "VERDICT_READY" and e.suppressed]


async def run_summary(world: World, run_id: uuid.UUID) -> dict[str, Any]:
    async with world.sessions() as session:
        run = await AuditRunRepository(session).get(run_id)
    assert run is not None and run.metrics_summary is not None
    return run.metrics_summary


async def test_a_remembered_exception_is_not_raised_again(world: World) -> None:
    fast, strong = cold_models(world)
    cold_run, cold_events = await audit_chapter(world, fast, strong)
    assert [e.type for e in cold_events.events].count("PATCH_READY") == 1
    assert suppressed_claims(cold_events) == []

    assert await review(world, cold_run, NOVAK, "DISMISSED", remember=True)

    fast, strong = uncalled()
    warm_run, recorder = await audit_chapter(world, fast, strong)

    assert (fast.calls, strong.calls) == (0, 0)
    cold, warm = await claim_rows(world, cold_run), await claim_rows(world, warm_run)
    # The verdicts are as found: suppression hides a finding, it does not change it.
    assert [(c.cite_key, c.status) for c in warm] == [(c.cite_key, c.status) for c in cold]
    assert [c.cite_key for c in warm if "suppressed" in c.verdict_payload] == [NOVAK]
    (patch,) = await patch_rows(world, warm_run)
    assert patch.claim_audit_id == warm[2].id
    assert patch.review_state == "DISMISSED" and patch.reviewed_at is not None
    types = [e.type for e in recorder.events]
    assert "PATCH_READY" not in types and suppressed_claims(recorder) == [warm[2].id]
    summary = await run_summary(world, warm_run)
    assert (summary["patches"], summary["suppressed"]) == (0, 1)
    # okafor2019's finding (not found, nothing to propose) is not remembered: still raised.
    assert warm[0].status == "NOT_FOUND" and "suppressed" not in warm[0].verdict_payload

    # Forgetting it (undoing the dismissal) raises the finding again.
    assert not await review(world, cold_run, NOVAK, "PENDING", remember=None)
    fast, strong = uncalled()
    again, recorder = await audit_chapter(world, fast, strong)
    (patch,) = await patch_rows(world, again)
    assert patch.review_state == "PENDING" and suppressed_claims(recorder) == []
    assert [e.type for e in recorder.events].count("PATCH_READY") == 1


async def test_a_remembered_exception_belongs_to_its_author_and_project(world: World) -> None:
    fast, strong = cold_models(world)
    cold_run, _ = await audit_chapter(world, fast, strong)
    fingerprint = (await claim_rows(world, cold_run))[2].claim_fingerprint
    async with world.sessions() as session, session.begin():
        owner = cast(Project, await session.get(Project, world.project)).owner_id
        stranger = User(email="stranger@example.test", auth_provider="dev_local")
        session.add(stranger)
        await session.flush()
        elsewhere = Project(owner_id=owner, title="Another thesis",
                            lightrag_workspace=f"p{uuid.uuid4().hex}")  # fmt: skip
        session.add(elsewhere)
        await session.flush()
        memories = AuthorMemoryRepository(session)
        # The same claim remembered by another user, and in another project.
        await memories.remember_suppression(world.project, stranger.id, fingerprint, "x", None)
        await memories.remember_suppression(elsewhere.id, owner, fingerprint, "y", None)

    fast, strong = uncalled()
    run_id, recorder = await audit_chapter(world, fast, strong)

    assert suppressed_claims(recorder) == []
    assert [e.type for e in recorder.events].count("PATCH_READY") == 1
    assert (await run_summary(world, run_id))["suppressed"] == 0


async def test_no_cache_runs_without_remembered_exceptions(world: World) -> None:
    """`no-cache` is the run without memory across runs: the remembered exception
    is not applied, so the patch is raised as in a run with no memory at all."""
    fast, strong = cold_models(world)
    cold_run, _ = await audit_chapter(world, fast, strong)
    assert await review(world, cold_run, NOVAK, "DISMISSED", remember=True)

    fast, strong = cold_models(world)
    run_id, recorder = await audit_chapter(world, fast, strong, AblationProfile.NO_CACHE)

    assert all_used(fast, strong) and (fast.calls, strong.calls) == (8, 6)
    assert suppressed_claims(recorder) == []
    (patch,) = await patch_rows(world, run_id)
    assert patch.review_state == "PENDING"
    assert all("suppressed" not in c.verdict_payload for c in await claim_rows(world, run_id))


async def test_the_memory_service_is_an_adk_memory_service(world: World) -> None:
    fast, strong = cold_models(world)
    cold_run, _ = await audit_chapter(world, fast, strong)
    await review(world, cold_run, NOVAK, "DISMISSED", remember=True)
    async with world.sessions() as session:
        owner = str(cast(Project, await session.get(Project, world.project)).owner_id)
    service = CiteGuardMemoryService(world.sessions)

    found = await service.search_memory(app_name="citeguard", user_id=owner, query="[novak2020]")

    (entry,) = found.memories
    assert entry.custom_metadata["memory_type"] == "SUPPRESSION"
    assert entry.custom_metadata["project_id"] == str(world.project)
    assert entry.content.parts
    assert "remembered exception" in (entry.content.parts[0].text or "").lower()
    assert (await service.search_memory(app_name="citeguard", user_id=str(uuid.uuid4()),
                                        query="novak2020")).memories == []  # fmt: skip
    # A session never becomes a memory; only the author's decisions do.
    await service.add_session_to_memory(cast(Any, None))
    await service.delete_memory(app_name="citeguard", user_id=str(uuid.uuid4()),
                                memory_id=entry.id)  # fmt: skip
    assert len((await service.search_memory(app_name="a", user_id=owner, query="novak")).memories)
    await service.delete_memory(app_name="citeguard", user_id=owner, memory_id=entry.id)
    assert (await service.search_memory(app_name="a", user_id=owner, query="novak")).memories == []


async def test_the_chapter_snapshot_reads_what_the_extractor_reads(world: World) -> None:
    reader = LatexChapterReader(world.latex)
    request = ExtractionRequest(project_id=world.project, file_path=CHAPTER,
                                section_heading="Retrieval for Verification",
                                bib_path="references.bib")  # fmt: skip
    snapshot = await reader.snapshot(request)
    assert [s.line_start for s in snapshot.segments] == [14, 17, 19, 22, 23, 28, 33]
    assert set(snapshot.bib) == {KEY, "marsh2022", NOVAK, OKAFOR}
    lindqvist = snapshot.bib[KEY]
    assert lindqvist is not None and lindqvist.year == 2021
    without_bib = await reader.snapshot(request.model_copy(update={"bib_path": None}))
    assert without_bib.segments == snapshot.segments and without_bib.bib == {}

    version = extractor_version("litellm_proxy/openai/gpt-6-luna")
    key = extraction_key(request, snapshot, version)
    assert key == extraction_key(request, await reader.snapshot(request), version)
    assert key != extraction_key(request, without_bib, version)
    assert key != extraction_key(request, snapshot, extractor_version("another/model"))
    # A changed bib entry of a cited key is a different key.
    entry = lindqvist.model_copy(update={"year": 2022})
    changed = ChapterSnapshot(snapshot.segments, {**snapshot.bib, KEY: entry})
    assert key != extraction_key(request, changed, version)


class Reader:
    def __init__(self, segments: list[RawSegment]) -> None:
        self.segments = tuple(segments)

    async def snapshot(self, request: ExtractionRequest) -> ChapterSnapshot:
        return ChapterSnapshot(self.segments)


async def test_an_extraction_of_other_sentences_is_not_cached() -> None:
    sentence = RawSegment(text="A claim \\cite{a2020}.", line_start=3, line_end=3,
                          cite_keys=["a2020"])  # fmt: skip
    claim = ExtractedClaim(claim_text=sentence.text, cite_key="a2020", line_start=3, line_end=3)
    calls: list[ExtractionRequest] = []

    async def extract(request: ExtractionRequest) -> GroundedClaims:
        calls.append(request)
        batch = ExtractedClaimBatch(file_path=CHAPTER, claims=[claim])
        return GroundedClaims(batch, [], (sentence,))

    request = ExtractionRequest(project_id=uuid.uuid4(), file_path=CHAPTER)
    cache = MemoryExtractionCache()
    # The file changed between the snapshot and the extractor's read.
    moved = sentence.model_copy(update={"line_start": 4, "line_end": 4})
    stale = CachedExtractor(extract, Reader([moved]), cache, "v1")
    assert (await stale.extract(request)).batch.claims == [claim]
    assert cache.entries == {}

    cached = CachedExtractor(extract, Reader([sentence]), cache, "v1")
    first = await cached.extract(request)
    assert await cached.extract(request) == first and len(calls) == 2
    (kept,) = cache.entries
    # The extractor's version is part of the key; storing replaces the
    # chapter's older entry. The no-cache profile bypasses the cache.
    await CachedExtractor(extract, Reader([sentence]), cache, "v2").extract(request)
    (replaced,) = cache.entries
    assert replaced != kept and len(calls) == 3
    no_cache = request.model_copy(update={"ablation_profile": AblationProfile.NO_CACHE})
    await cached.extract(no_cache)
    assert len(calls) == 4


# --- one audit, one trace (W3-02) -------------------------------------------------
#
# "Done when" of W3-02: one audit appears in LangFuse as a single trace spanning
# API, worker, agents and tools, with token counts. Here the audit is started
# through the API (FastAPI instrumentation), its command goes through RabbitMQ
# with the trace context in the message headers, the worker's `handle` runs it
# with the real agents (OpenInference's ADK instrumentation, scripted models that
# report token usage), and the agents call latex-mcp and corpus-rag-mcp over
# HTTP, whose FastMCP server spans take the context from the request's `_meta`.
# Every span is recorded; what LangFuse would receive is what the production
# client (`start_tracing`, with its `export_span` filter and LangFuse's span
# processor) hands its exporter, here an in-memory one.

LOGIN_SPAN = "POST /api/v1/auth/dev/login"
_RECORDED = InMemorySpanExporter()
_TO_LANGFUSE = InMemorySpanExporter()


_PROVIDER: list[TracerProvider] = []


class WhileTracing(Sampler):
    """Records spans only while a test sets CITEGUARD_TEST_TRACING=1: the global
    provider outlives the test that registers it (OpenTelemetry allows one), and
    the other tests expect an untraced process. The MCP template's tests use the
    same variable, whichever registers the provider first."""

    def should_sample(
        self,
        parent_context: Any,
        trace_id: int,
        name: str,
        kind: Any = None,
        attributes: Any = None,
        *args: Any,
        **kwargs: Any,
    ) -> SamplingResult:
        if os.environ.get("CITEGUARD_TEST_TRACING") != "1":
            return SamplingResult(Decision.DROP)
        # A sampled span starts with the attributes the result carries.
        return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)

    def get_description(self) -> str:
        return "WhileTracing"


def tracing_provider() -> TracerProvider:
    """The test process's global tracer provider, which records every span and
    which the LangFuse client exports through, as in production (set up once)."""
    if not _PROVIDER:
        provider = trace.get_tracer_provider()
        if not isinstance(provider, TracerProvider):
            provider = TracerProvider(sampler=WhileTracing())
            trace.set_tracer_provider(provider)
        provider.add_span_processor(SimpleSpanProcessor(_RECORDED))
        tracing = start_tracing(
            TracingSettings(
                langfuse_public_key=SecretStr("pk-lf-citeguard-test"),
                langfuse_secret_key=SecretStr("sk-lf-citeguard-test"),
                langfuse_host="http://langfuse.invalid",
            ),
            span_exporter=_TO_LANGFUSE,
            tracer_provider=provider,
        )
        assert tracing is not None
        _PROVIDER.append(provider)
    return _PROVIDER[0]


def usage(step: Step, prompt: int, completion: int) -> Step:
    """The step's answer with the token counts a real model reports."""

    def with_usage(request: LlmRequest) -> LlmResponse:
        response = step(request)
        response.usage_metadata = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt,
            candidates_token_count=completion,
            total_token_count=prompt + completion,
        )
        return response

    return with_usage


async def traced_audit(
    world: World, client: TestClient, rabbitmq: str, fast: ScriptedLlm, strong: ScriptedLlm
) -> uuid.UUID:
    """Starts an audit of the chapter through the API, takes its command from
    RabbitMQ and runs it with the audit worker's `handle`, as in production."""
    started = client.post(f"/api/v1/projects/{world.project}/audits", json={"file_path": CHAPTER})
    assert started.status_code == 202, started.text
    connection = await aio_pika.connect(rabbitmq)
    async with connection:
        channel = await connection.channel()
        queue = (await declare_topology(channel)).queues[AUDIT_CHAPTER.name]
        message = await queue.get(timeout=5)
        config = world.config(fast, strong)
        # The sessions are in PostgreSQL, as in production (W3-06).
        adk_sessions = adk_session_service(world.settings.database_url)
        extraction = ClaimExtraction(
            config, session_service=adk_sessions, cache=SqlExtractionCache(world.sessions)
        )
        pipelines = Pipelines(config, SqlClaimCache(world.sessions), adk_sessions)
        try:
            auditor = ChapterAuditor(world.sessions, extraction, pipelines, Recorder(),
                                     concurrency=3)  # fmt: skip
            assert await handle(auditor, message) is RunOutcome.COMPLETED
        finally:
            await extraction.close()
            await pipelines.close()
            await adk_sessions.close()
    return uuid.UUID(started.json()["id"])


def counted_cold_models(world: World) -> tuple[RoutedLlm, RoutedLlm]:
    """`cold_models` whose every answer reports 900 prompt and 40 completion tokens."""
    fast, strong = cold_models(world)
    for model in (fast, strong):
        model.steps = [usage(step, 900, 40) for step in model.steps]
        model.scripts = {key: [usage(step, 900, 40) for step in script]
                         for key, script in model.scripts.items()}  # fmt: skip
    return fast, strong


async def with_password(world: World) -> User:
    """The seeded author, given a password so that they can log in to the API."""
    async with world.sessions() as session, session.begin():
        user = await session.scalar(select(User).where(User.email == "author@example.test"))
        assert user is not None
        user.password_hash = hash_password("correct horse")
    return user


@contextlib.contextmanager
def author_client(
    world: World, rabbitmq: str, tmp_path: Path, provider: TracerProvider | None
) -> Iterator[TestClient]:
    """The API, instrumented as `app.main` does it, with the author logged in."""
    settings = Settings(
        database_url=world.settings.database_url,
        rabbitmq_url=rabbitmq,
        paper_storage_dir=tmp_path / "papers",
        jwt_secret_key=SecretStr("s" * 40),
    )
    api = create_app(settings)
    instrument_api(api, tracer_provider=provider)
    with TestClient(api) as client:
        credentials = {"email": "author@example.test", "password": "correct horse"}
        login = client.post("/api/v1/auth/dev/login", json=credentials)
        assert login.status_code == 200, login.text
        yield client


async def test_one_audit_is_one_trace(
    world: World, rabbitmq: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CITEGUARD_TEST_TRACING", "1")
    provider = tracing_provider()
    _RECORDED.clear()
    _TO_LANGFUSE.clear()
    instrument_agents(tracer_provider=provider)
    fast, strong = counted_cold_models(world)
    user = await with_password(world)
    try:
        with author_client(world, rabbitmq, tmp_path, provider) as client:
            run_id = await traced_audit(world, client, rabbitmq, fast, strong)
            provider.force_flush()
            recorded = [s for s in _RECORDED.get_finished_spans() if s.name != LOGIN_SPAN]
            sent = list(_TO_LANGFUSE.get_finished_spans())
            # The same chapter again: every claim from the cache, no model call.
            _RECORDED.clear()
            _TO_LANGFUSE.clear()
            await traced_audit(world, client, rabbitmq, *uncalled())
            provider.force_flush()
            warm = list(_TO_LANGFUSE.get_finished_spans())
    finally:
        uninstrument_agents()
    async with world.sessions() as session:
        run = await AuditRunRepository(session).get(run_id)
    assert run is not None and run.status == "COMPLETED"

    # One trace: the API's span, the worker, the agents and the MCP servers.
    (trace_id,) = {format(s.context.trace_id, "032x") for s in recorded}
    assert run.otel_trace_id == trace_id
    names = Counter(s.name for s in sent)
    (root,) = [s for s in sent if s.parent is None]
    assert root.name == CREATE_AUDIT_SPAN
    (audit_span,) = [s for s in sent if s.name == AUDIT_SPAN]
    assert audit_span.parent is not None and audit_span.parent.span_id == root.context.span_id
    sent_ids = {s.context.span_id for s in sent}
    orphans = [s.name for s in sent if s.parent is not None and s.parent.span_id not in sent_ids]
    assert orphans == [], "every exported span hangs off an exported parent"

    # §10.2's attributes, and LangFuse's trace attributes on every exported span.
    attributes = dict(audit_span.attributes or {})
    assert attributes["ablation_profile"] == "full"
    assert attributes["audit_run_id"] == str(run_id)
    assert attributes["project_id"] == str(world.project)
    assert attributes["citeguard.outcome"] == "COMPLETED"
    for span in sent:
        span_attributes = span.attributes or {}
        assert span_attributes.get("user.id") == str(user.id), span.name
        assert span_attributes.get("session.id") == str(world.project), span.name
        assert span_attributes.get("langfuse.trace.name") == AUDIT_SPAN, span.name
    claims = [dict(s.attributes or {}) for s in sent if s.name == CLAIM_SPAN]
    outcomes = sorted((c["cite_key"], c["citeguard.verdict"], c["citeguard.patch"]) for c in claims)
    assert outcomes == [
        (KEY, "SUPPORTED", False), (NOVAK, "NOT_FOUND", True), (OKAFOR, "NOT_FOUND", False),
    ]  # fmt: skip
    assert all(c["citeguard.cache_hit"] is False and c["citeguard.constrained_schema"] is True
               for c in claims)  # fmt: skip

    # The agents, their model calls with token counts, and the tools on both sides.
    for agent in ("claim_extractor", "evidence_retriever", "faithfulness_judge",
                  "revision_patcher"):  # fmt: skip
        assert names[f"agent_run [{agent}]"] >= 1, agent
    counted = [s.attributes or {} for s in sent if s.name == "call_llm"]
    assert len(counted) == fast.calls + strong.calls == 14
    assert all(c.get("llm.token_count.prompt") == 900 and c.get("llm.token_count.completion") == 40
               for c in counted)  # fmt: skip
    for tool in ("parse_latex_section", "search_paper_chunks", "search_candidate_citations"):
        assert names[f"execute_tool {tool}"] >= 1, tool
        assert names[f"MCP send tools/call {tool}"] >= 1, tool
        assert names[f"tools/call {tool}"] >= 1, tool
    searches = [s.attributes or {} for s in sent if s.name == "tools/call search_paper_chunks"]
    assert any(float(str(a.get("citeguard.rrf_top_score", 0))) > 0 for a in searches)

    # Not sent: other requests, the MCP session set-up and the deterministic nodes.
    unsent = ("initialize", "tools/list", "MCP send initialize", "MCP send tools/list",
              "invoke_node ")  # fmt: skip
    assert not any(name.startswith(unsent) for name in names)
    assert len(recorded) > len(sent)
    # An MCP server sends its own tool-call spans and nothing else.
    assert sorted(s.name for s in recorded if mcp_export_span(s)) == sorted(
        n for n in names.elements() if n.startswith("tools/call ")
    )
    print(f"{len(sent)} of {len(recorded)} spans sent: {dict(names)}")

    # What an audit costs in LangFuse units (one per observation, TDD §10.2):
    # the counts the quota estimate is based on.
    warm_names = Counter(s.name for s in warm)
    assert warm_names[CLAIM_SPAN] == 3 and "call_llm" not in warm_names
    assert all((s.attributes or {}).get("citeguard.cache_hit") for s in warm
               if s.name == CLAIM_SPAN)  # fmt: skip
    assert (len(sent), len(warm)) == (52, 13), (dict(names), dict(warm_names))


@pytest.mark.live
async def test_one_audit_reaches_langfuse_as_one_trace(
    world: World, rabbitmq: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The W3-02 live check: the same audit as above (scripted models, so no
    LiteLLM server is needed) sent to the LangFuse project of LANGFUSE_HOST,
    LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY. It costs about 55 units. Run it
    with PostgreSQL and RabbitMQ up, and open the printed URL:

        RABBITMQ_MGMT_HOST_PORT=15674 uv run pytest -m live -s \\
            backend/tests/test_audit_one.py::test_one_audit_reaches_langfuse_as_one_trace
    """
    settings = TracingSettings()
    if not settings.configured:
        pytest.skip("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are not set")
    monkeypatch.setenv("CITEGUARD_TEST_TRACING", "1")  # if a test provider is registered
    tracing = require_tracing(settings)
    assert tracing is not None
    instrument_agents()
    fast, strong = counted_cold_models(world)
    await with_password(world)
    try:
        with author_client(world, rabbitmq, tmp_path, None) as client:
            run_id = await traced_audit(world, client, rabbitmq, fast, strong)
            report = client.get(f"/api/v1/audits/{run_id}/report").json()
    finally:
        uninstrument_agents()
    tracing.client.flush()
    assert report["status"] == "COMPLETED" and report["trace_id"]
    url = tracing.trace_url(report["trace_id"])
    print(f"\nOne audit, one trace: {url}")
    print("Expect: the root 'POST /api/v1/projects/{project_id}/audits', below it")
    print("'citeguard.audit_chapter' with three 'citeguard.claim' spans, the four agents,")
    print("14 model calls with 900/40 tokens each, and the MCP tool calls on both sides.")
    assert url is not None
