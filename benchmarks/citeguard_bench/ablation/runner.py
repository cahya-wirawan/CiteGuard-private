"""One ablation run over the benchmark (EVALUATION.md, "Ablations"; TDD §12; W3-09).

A run audits both chapters of the suite (`chapter_clean.tex`, then
`chapter_corrupted.tex`) under one profile, in this process, through the audit
worker's own `ChapterAuditor` with the profile's agents, as the memory protocol
does (`citeguard_bench.memory.runner`). `PredictingRunner` wraps the profile's
`ClaimPipeline` and turns each claim's result and ADK events into a
`Prediction`: the verdict, its span, its seconds, its tokens per model and
whether each judge response validated. The evaluator then measures, without a
model, what the system does not report:

- each cited paper's full text, the paper's chunks in order, for quote
  groundedness;
- the tool-level retrieval check, `search_paper_chunks` with the claim's text,
  its cite key and the profile's header, for Recall@5 (the query embedding is
  the one model call, to the embedding model).

Every run starts with empty claim and extraction caches. The suite's papers are
ingested into a project of a benchmark user; `unsanitized` gets a second project
whose papers are ingested with the hidden-text filter off (TDD §12). Calls the
real models.
"""

import re
import time
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol, get_args

from app.audit.chapter import ChapterAuditor, Outcome
from app.audit.steps import node_of, step_name
from app.db.base import generate_uuidv7
from app.db.models import AuditRun, Paper, PaperChunk
from app.pipeline.state import SCHEMA_FAILURES, ClaimResult, ClaimTask
from citeguard_contracts import AblationProfile, AuditChapterRequested, switches
from citeguard_contracts.tools import ChunkHit
from google.adk.events.event import Event
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeguard_bench.ablation.scoring import (
    TOP_K,
    Candidate,
    ChapterFile,
    Prediction,
    RetrievalCheck,
    RetrievedChunk,
    Scores,
    TokenUsage,
    score,
)
from citeguard_bench.dataset import CITE, validate
from citeguard_bench.fetch import PDF_DIR, sha256_of
from citeguard_bench.memory.protocol import sha256_text
from citeguard_bench.memory.runner import (
    BIB_FILE,
    BenchProject,
    EventRunner,
    MeasuredExtractor,
    NullPublisher,
    cache_reset,
    prepare_project,
)
from citeguard_bench.provenance import ROOT, git_commit, prompt_hashes, version
from citeguard_bench.schema import ClaimRecord, PaperRecord

EVAL_USER: Final = "ablation-runner@citeguard.invalid"
CHAPTERS: Final[tuple[ChapterFile, ...]] = get_args(ChapterFile)
REFERENCES: Final = "references.bib"
CLAIMS: Final = "claims.jsonl"
# The node that checks each verdict the model gives: quote_verifier in the
# workflow of TDD §3.1, mono_finisher under `mono` (app.pipeline.mono).
JUDGING_STEPS: Final = frozenset({"quote_verifier", "mono_finisher"})
# Measured, not part of the protocol: Recall@5 needs no more.
RETRIEVAL_TOP_K: Final = TOP_K


class RunError(Exception):
    """The suite or the run cannot be used; the message says why."""


# --- the suite ------------------------------------------------------------------------


@dataclass(frozen=True)
class Suite:
    directory: Path
    claims: list[ClaimRecord]
    papers: list[PaperRecord]
    chapters: dict[ChapterFile, str]
    bibliography: str

    def sha256(self) -> dict[str, str]:
        """What a result is comparable on: the same claims, chapters and papers."""
        hashes = {CLAIMS: sha256_of((self.directory / CLAIMS).read_bytes())}
        hashes |= {name: sha256_text(text) for name, text in self.chapters.items()}
        hashes["papers"] = sha256_text(
            "\n".join(
                f"{p.cite_key} {p.sha256}" for p in sorted(self.papers, key=lambda p: p.cite_key)
            )
        )
        return hashes


def load_suite(directory: Path) -> Suite:
    """The benchmark in `directory`, refused when it does not validate, has no
    claims yet or lacks a chapter its claims are on."""
    report = validate(directory)
    if report.errors:
        raise RunError("the benchmark does not validate: " + "; ".join(report.errors[:5]))
    if not report.claims:
        raise RunError(f"{directory / CLAIMS} has no claims yet")
    missing_hash = [p.cite_key for p in report.papers if p.sha256 is None]
    if missing_hash:
        raise RunError(
            f"papers without a sha256 (run fetch --record-hashes): {', '.join(missing_hash)}"
        )
    chapters: dict[ChapterFile, str] = {}
    for name in CHAPTERS:
        if not any(c.file == name for c in report.claims):
            continue
        path = directory / name
        if not path.is_file():
            raise RunError(f"{path}: missing, and claims.jsonl has claims on it")
        chapters[name] = path.read_text(encoding="utf-8")
    return Suite(
        directory=directory,
        claims=report.claims,
        papers=report.papers,
        chapters=chapters,
        bibliography=(directory / REFERENCES).read_text(encoding="utf-8"),
    )


# --- predictions ----------------------------------------------------------------------


def _candidates(patch: Any) -> list[Candidate]:
    if not isinstance(patch, Mapping):
        return []
    found = patch.get("candidate_citations") or []
    return [
        Candidate(arxiv_id=c.get("arxiv_id"), title=str(c.get("title") or ""))
        for c in found
        if isinstance(c, Mapping)
    ]


class _ClaimEvents:
    """What a claim's ADK events tell: tokens per model and, per judge response,
    whether it validated (its `quote_verifier` run counted no schema failure)."""

    def __init__(self, models: Mapping[str, str]) -> None:
        self.models = models
        self.tokens: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        self.failed: dict[str, bool] = {}
        self.schema_failures = 0

    async def observe(self, event: Event) -> None:
        usage = event.usage_metadata
        node = node_of(event)
        step = step_name(node)
        if usage is not None and (usage.prompt_token_count or usage.candidates_token_count):
            counts = self.tokens[self.models.get(step, step)]
            counts[0] += usage.prompt_token_count or 0
            counts[1] += usage.candidates_token_count or 0
        if step in JUDGING_STEPS:
            delta = event.actions.state_delta or {}
            count = delta.get(SCHEMA_FAILURES)
            failed = isinstance(count, int) and count > self.schema_failures
            if isinstance(count, int):
                self.schema_failures = max(self.schema_failures, count)
            self.failed[node] = self.failed.get(node, False) or failed

    def judge_responses(self) -> list[bool]:
        def run_index(node: str) -> int:
            _, _, index = node.partition("@")
            return int(index) if index.isdigit() else 0

        return [not self.failed[node] for node in sorted(self.failed, key=run_index)]

    def usage(self) -> dict[str, TokenUsage]:
        return {
            model: TokenUsage(prompt=prompt, completion=completion)
            for model, (prompt, completion) in sorted(self.tokens.items())
        }


def prediction(
    task: ClaimTask,
    result: ClaimResult,
    *,
    seconds: float | None,
    tokens: Mapping[str, TokenUsage] | None = None,
    judge_responses: Sequence[bool] = (),
) -> Prediction:
    """A claim's result as the scorer reads it."""
    verdict = result.verdict
    if task.file_path not in CHAPTERS:
        raise RunError(f"a claim of {task.file_path!r}, which is no benchmark chapter")
    return Prediction(
        file=task.file_path,
        line_start=task.claim.line_start,
        line_end=task.claim.line_end,
        cite_key=task.cite_key,
        status=verdict.status,
        ungrounded=result.ungrounded,
        exact_source_quote=verdict.exact_source_quote,
        evidence_page=verdict.evidence_ref.page_number if verdict.evidence_ref else None,
        numeric_mismatch=verdict.numeric_mismatch,
        graph_conflict_detected=verdict.graph_conflict_detected,
        candidates=_candidates(result.patch),
        cache_hit=result.cache_hit,
        seconds=None if seconds is None else round(seconds, 4),
        tokens=dict(tokens or {}),
        judge_responses=list(judge_responses),
    )


class PredictingRunner:
    """A `ClaimRunner` that records each claim's `Prediction`. `models` names the
    model behind each agent, so that tokens are counted per model (for cost)."""

    def __init__(
        self,
        pipeline: EventRunner,
        models: Mapping[str, str],
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.pipeline = pipeline
        self.models = models
        self.clock = clock
        self.predictions: list[Prediction] = []

    async def run(self, task: ClaimTask) -> ClaimResult:
        events = _ClaimEvents(self.models)
        started = self.clock()
        result = await self.pipeline.run(task, on_event=events.observe)
        self.predictions.append(
            prediction(
                task,
                result,
                seconds=self.clock() - started,
                tokens=events.usage(),
                judge_responses=events.judge_responses(),
            )
        )
        return result

    def take(self) -> list[Prediction]:
        """The predictions since the last call, in document order."""
        found, self.predictions = self.predictions, []
        return sorted(found, key=lambda p: (p.file, p.line_start, p.line_end, p.cite_key))


# --- what the evaluator measures itself ------------------------------------------------


async def paper_texts(
    sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID
) -> dict[str, str]:
    """Each indexed paper's text as the system parsed it: its chunks in order."""
    async with sessions() as session:
        rows = await session.execute(
            select(Paper.cite_key, PaperChunk.content)
            .join(PaperChunk, PaperChunk.paper_id == Paper.id)
            .where(Paper.project_id == project_id)
            .order_by(Paper.cite_key, PaperChunk.chunk_index)
        )
        texts: dict[str, list[str]] = defaultdict(list)
        for cite_key, content in rows:
            texts[cite_key].append(content)
    return {key: "\n".join(parts) for key, parts in texts.items()}


class ChunkSearch(Protocol):
    """`search_paper_chunks` of corpus-rag-mcp, under one profile."""

    async def __call__(self, cite_key: str, query: str, top_k: int) -> list[ChunkHit]: ...


def query_text(claim_text: str) -> str:
    """The claim as a search query: its citation commands removed."""
    return " ".join(CITE.sub(" ", claim_text).split())


def measures_retrieval(claim: ClaimRecord) -> bool:
    """Whether the claim's cited paper holds its gold evidence (EVALUATION.md)."""
    return claim.failure_mode not in {"citation_key_swap", "fabricated_metric"}


async def retrieval_checks(
    search: ChunkSearch, claims: Sequence[ClaimRecord]
) -> list[RetrievalCheck]:
    checks = []
    for claim in claims:
        if not measures_retrieval(claim):
            continue
        hits = await search(claim.cite_key, query_text(claim.claim_text), RETRIEVAL_TOP_K)
        checks.append(
            RetrievalCheck(
                claim_id=claim.claim_id,
                chunks=[RetrievedChunk(page=h.page_number, text=h.text) for h in hits],
            )
        )
    return checks


def corpus_search(
    url: str, token: str, project_id: uuid.UUID, profile: AblationProfile
) -> ChunkSearch:
    """The live `ChunkSearch`: corpus-rag-mcp over Streamable HTTP with the
    service token and the project and profile headers the agents send."""
    from citeguard_contracts import PROJECT_HEADER
    from citeguard_contracts.ablation import PROFILE_HEADER
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    async def search(cite_key: str, query: str, top_k: int) -> list[ChunkHit]:
        transport = StreamableHttpTransport(
            url,
            headers={PROJECT_HEADER: str(project_id), PROFILE_HEADER: profile.value},
            auth=token,
        )
        async with Client(transport) as client:
            result = await client.call_tool(
                "search_paper_chunks",
                {
                    "project_id": str(project_id),
                    "cite_key": cite_key,
                    "query": query,
                    "top_k": top_k,
                },
            )
        content = result.structured_content or {}
        hits = content["result"] if set(content) == {"result"} else content
        return [ChunkHit.model_validate(hit) for hit in hits]

    return search


# --- the run --------------------------------------------------------------------------


class TraceScore(BaseModel):
    """One LangFuse score of a chapter's trace (TDD §10.2)."""

    model_config = ConfigDict(extra="forbid")

    trace_id: str
    file: ChapterFile
    name: str
    value: float


class ScoreSink(Protocol):
    """The part of the LangFuse client that writes scores."""

    def create_score(
        self, *, name: str, value: float, trace_id: str, data_type: Any, comment: str
    ) -> None: ...

    def flush(self) -> None: ...


def trace_scores(
    suite: Suite,
    predictions: Sequence[Prediction],
    chapters: Sequence["ChapterRun"],
    paper_texts: Mapping[str, str],
) -> list[TraceScore]:
    """The automated eval scores of TDD §10.2 for each chapter's trace, over the
    chapter's own claims: `verdict_exact_match`, `quote_groundedness` and
    `numeric_delta_accuracy` (left out where it is undefined). A chapter without
    a trace (tracing off, or not sampled) gets none."""
    found: list[TraceScore] = []
    for chapter in chapters:
        if chapter.trace_id is None:
            continue
        claims = [c for c in suite.claims if c.file == chapter.file]
        own = [p for p in predictions if p.file == chapter.file]
        scores = score(claims, own, papers=suite.papers, paper_texts=paper_texts)
        values = {
            "verdict_exact_match": scores.accuracy.exact_match,
            "quote_groundedness": scores.grounding.quote_groundedness,
            "numeric_delta_accuracy": scores.grounding.numeric_delta_accuracy,
        }
        found += [
            TraceScore(trace_id=chapter.trace_id, file=chapter.file, name=name, value=value)
            for name, value in values.items()
            if value is not None
        ]
    return found


def send_scores(sink: ScoreSink, scores: Sequence[TraceScore], comment: str) -> None:
    for item in scores:
        sink.create_score(
            name=item.name, value=item.value, trace_id=item.trace_id, data_type="NUMERIC",
            comment=comment,
        )  # fmt: skip
    sink.flush()


class ChapterRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: ChapterFile
    audit_run_id: uuid.UUID
    trace_id: str | None
    seconds: float
    extraction_seconds: float


def audit_chapter(
    sessions: async_sessionmaker[AsyncSession],
    auditor: ChapterAuditor,
    project: BenchProject,
    extractor: MeasuredExtractor,
    clock: Callable[[], float] = time.perf_counter,
) -> Callable[[ChapterFile, str, AblationProfile], Awaitable[ChapterRun]]:
    """Writes the chapter under its own name, creates the `audit_runs` row the API
    would create and runs it through the auditor."""

    async def audit(file: ChapterFile, text: str, profile: AblationProfile) -> ChapterRun:
        (project.folder / file).write_text(text, encoding="utf-8")
        run_id = generate_uuidv7()
        async with sessions() as session, session.begin():
            session.add(
                AuditRun(
                    id=run_id,
                    project_id=project.project_id,
                    triggered_by=project.owner_id,
                    status="QUEUED",
                    file_path=file,
                    bib_path=BIB_FILE,
                    ablation_profile=profile.value,
                )  # fmt: skip
            )
        started = clock()
        outcome = await auditor.audit(
            AuditChapterRequested(
                audit_run_id=run_id,
                project_id=project.project_id,
                file_path=file,
                bib_path=BIB_FILE,
                ablation_profile=profile,
                requested_at=datetime.now(UTC),
            )  # fmt: skip
        )
        seconds = clock() - started
        async with sessions() as session:
            row = await session.get(AuditRun, run_id)
        if outcome != Outcome.COMPLETED:
            summary = row.metrics_summary if row is not None else None
            raise RunError(f"the {file} audit ended {outcome.value}: {summary}")
        return ChapterRun(
            file=file,
            audit_run_id=run_id,
            trace_id=row.otel_trace_id if row is not None else None,
            seconds=round(seconds, 3),
            extraction_seconds=round(extractor.seconds, 3),
        )

    return audit


async def run_suite(
    suite: Suite,
    profile: AblationProfile,
    audit: Callable[[ChapterFile, str, AblationProfile], Awaitable[ChapterRun]],
    runner: PredictingRunner,
    reset: Callable[[], Awaitable[None]],
) -> tuple[list[ChapterRun], list[Prediction]]:
    """Both chapters under `profile`, from empty caches."""
    await reset()
    runner.take()
    chapters, predictions = [], []
    for file, text in suite.chapters.items():
        chapters.append(await audit(file, text, profile))
        predictions += runner.take()
    return chapters, predictions


def suite_name(directory: Path) -> str:
    """The suite as the results name it: relative to the repository when inside it."""
    resolved = directory.resolve()
    return str(resolved.relative_to(ROOT)) if resolved.is_relative_to(ROOT) else resolved.name


def project_title(directory: Path, hidden_text_filter: bool) -> str:
    name = f"ablation {suite_name(directory)}"
    return name if hidden_text_filter else f"{name} unfiltered"


def agent_models(fast: str, strong: str) -> dict[str, str]:
    """The model behind each agent of the per-claim workflow (ADR 0001)."""
    return {
        "evidence_retriever": fast,
        "faithfulness_judge": strong,
        "revision_patcher": strong,
        "mono_auditor": strong,
    }


async def run_profile(
    directory: Path, projects_root: Path, profile: AblationProfile, *, trace: bool = True
) -> dict[str, Any]:
    """The live run of `profile` over the suite in `directory`; returns the
    results with their metadata, predictions, retrieval checks and scores.

    With the LangFuse keys set and `trace` on, each chapter's audit is one trace
    tagged `ablation` and `ablation-run:<id>` (besides `profile:<name>`), and the
    run's scores are written on those traces (TDD §10.2)."""
    from app.audit.extraction_cache import SqlExtractionCache
    from app.audit.pipeline import ClaimExtraction, ClaimPipeline
    from app.audit.sessions import adk_session_service
    from app.audit.settings import AuditSettings
    from app.ingest.settings import IngestSettings
    from app.pipeline.cache import SqlClaimCache
    from app.tracing import instrument_agents, require_tracing
    from app.workers.ingest_worker import ingest_service

    suite = load_suite(directory)
    tracing = require_tracing() if trace else None
    if tracing is not None:
        instrument_agents()
    tags = ("ablation", f"ablation-run:{uuid.uuid4().hex[:12]}")
    ingest_settings = IngestSettings()
    audit_settings = AuditSettings()
    config = audit_settings.agent_config()
    hidden_text_filter = switches(profile).hidden_text_filter
    metadata: dict[str, Any] = {
        "protocol": "ablation",
        "profile": profile.value,
        "suite": suite_name(directory),
        "suite_sha256": suite.sha256(),
        "claims": len(suite.claims),
        "git_commit": git_commit(),
        "version": version(),
        "concurrency": audit_settings.audit_claim_concurrency,
        "hidden_text_filter": hidden_text_filter,
        "models": {
            "fast": audit_settings.model_fast,
            "strong": audit_settings.model_strong,
            "embedding": ingest_settings.model_embedding,
        },
        "prompt_sha256": prompt_hashes(),
        "traced": tracing is not None,
        "trace_tags": list(tags) if tracing is not None else [],
        "started_at": datetime.now(UTC).isoformat(),
    }
    async with ingest_service(ingest_settings) as ingest:
        sessions = ingest.sessions
        if not hidden_text_filter:
            ingest.rules = None
        project = await prepare_project(
            sessions, ingest, projects_root, project_title(directory, hidden_text_filter),
            suite.papers, directory / PDF_DIR, suite.bibliography, owner_email=EVAL_USER,
        )  # fmt: skip
        adk_sessions = adk_session_service(audit_settings.database_url)
        await adk_sessions.prepare_tables()
        extraction = ClaimExtraction(
            config, session_service=adk_sessions, cache=SqlExtractionCache(sessions)
        )
        pipeline = ClaimPipeline(config, profile, SqlClaimCache(sessions), adk_sessions)
        runner = PredictingRunner(
            pipeline, agent_models(audit_settings.model_fast, audit_settings.model_strong)
        )
        extractor = MeasuredExtractor(extraction)

        def pipelines(requested: AblationProfile) -> PredictingRunner:
            if requested != profile:
                raise RunError(f"a {requested.value} claim in a {profile.value} run")
            return runner

        auditor = ChapterAuditor(
            sessions, extractor, pipelines, NullPublisher(),
            concurrency=audit_settings.audit_claim_concurrency, trace_tags=tags,
        )  # fmt: skip
        try:
            chapters, predictions = await run_suite(
                suite,
                profile,
                audit_chapter(sessions, auditor, project, extractor),
                runner,
                cache_reset(sessions, project.project_id),
            )
        finally:
            await extraction.close()
            await pipeline.close()
            await adk_sessions.close()
        texts = await paper_texts(sessions, project.project_id)
    search = corpus_search(
        audit_settings.corpus_mcp_url, audit_settings.corpus_mcp_token.get_secret_value(),
        project.project_id, profile,
    )  # fmt: skip
    checks = await retrieval_checks(search, suite.claims)
    scores = score(
        suite.claims, predictions, papers=suite.papers, paper_texts=texts, retrieval_checks=checks
    )
    if tracing is not None:
        sent = trace_scores(suite, predictions, chapters, texts)
        send_scores(tracing.client, sent, comment=f"ablation {profile.value}, {tags[1]}")
        metadata["langfuse_scores"] = [s.model_dump(mode="json") for s in sent]
    metadata["project_id"] = str(project.project_id)
    metadata["finished_at"] = datetime.now(UTC).isoformat()
    return results_document(metadata, chapters, predictions, checks, scores)


def results_document(
    metadata: Mapping[str, Any],
    chapters: Sequence[ChapterRun],
    predictions: Sequence[Prediction],
    checks: Sequence[RetrievalCheck],
    scores: Scores,
) -> dict[str, Any]:
    return {
        "metadata": dict(metadata),
        "chapters": [c.model_dump(mode="json") for c in chapters],
        "scores": scores.model_dump(mode="json"),
        "predictions": [p.model_dump(mode="json", exclude_defaults=True) for p in predictions],
        "retrieval_checks": [c.model_dump(mode="json") for c in checks],
    }


def results_name(directory: Path, profile: AblationProfile, today: str | None = None) -> str:
    day = today or datetime.now(UTC).date().isoformat()
    suite = re.sub(r"[^a-z0-9]+", "-", directory.resolve().name.lower()).strip("-")
    return f"{day}-ablation-{suite}-{profile.value}.json"
