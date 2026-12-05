"""The ablation runner's model-free parts (W3-09): the suite, predictions from a
claim's result and events, the run over both chapters, the retrieval checks and
the comparison of results files. Nothing here calls a model; the per-claim
workflow runs with scripted stand-ins for the agents."""

import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from app.pipeline.cache import MemoryClaimCache
from app.pipeline.nodes import build_deterministic_nodes
from app.pipeline.state import PATCH, RETRIEVED_CHUNKS, ClaimResult, ClaimTask, initial_state
from app.pipeline.workflow import build_claim_workflow
from citeguard_bench.__main__ import main
from citeguard_bench.ablation.compare import NotComparable, comparison_table
from citeguard_bench.ablation.runner import (
    ChapterRun,
    PredictingRunner,
    RunError,
    agent_models,
    load_suite,
    measures_retrieval,
    prediction,
    query_text,
    results_document,
    results_name,
    retrieval_checks,
    run_suite,
    send_scores,
    trace_scores,
)
from citeguard_bench.ablation.scoring import ChapterFile, Prediction, score
from citeguard_contracts import (
    AblationProfile,
    ClaimVerificationVerdict,
    EntailmentStatus,
    ExtractedClaim,
)
from citeguard_contracts.tools import ChunkHit
from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.runners import InMemoryRunner
from google.adk.workflow import FunctionNode
from google.genai import types

MINI = Path(__file__).parent / "fixtures" / "mini"
DOC = "a" * 64
CHUNK = uuid.UUID("01900000-0000-7000-8000-000000000001")
QUOTE = "the adapter model obtains 81.4 EM on ReadSet"
HIT = ChunkHit(
    chunk_id=CHUNK, cite_key="almeida2024", doc_sha256=DOC, page_number=6,
    text=f"With only 0.8% of parameters updated, {QUOTE}.", score=0.03,
)  # fmt: skip


@pytest.fixture
def suite_dir(tmp_path: Path) -> Path:
    target = tmp_path / "suite"
    shutil.copytree(MINI, target)
    papers = target / "papers.csv"
    lines = papers.read_text().splitlines()
    papers.write_text("\n".join([lines[0]] + [f"{line}{'c' * 64}" for line in lines[1:]]) + "\n")
    return target


def task(line: int = 3, file: str = "chapter_clean.tex", key: str = "almeida2024") -> ClaimTask:
    return ClaimTask(
        claim_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        claim=ExtractedClaim(
            claim_text=f"A claim \\citep{{{key}}}.", cite_key=key, line_start=line, line_end=line
        ),
        doc_sha256=DOC,
        file_path=file,
    )


def judge_answer(status: str = "CONTRADICTED", quote: str | None = QUOTE) -> dict[str, Any]:
    return {
        "claim_id": "x", "cite_key": "almeida2024", "status": status,
        "exact_source_quote": quote,
        "evidence_ref": {
            "doc_sha256": DOC, "cite_key": "almeida2024", "page_number": 6, "chunk_id": str(CHUNK),
        },
        "numeric_mismatch": "claim 84.9 vs paper 81.4",
        "reasoning": "The paper reports 81.4, not 84.9.", "confidence": 0.8,
    }  # fmt: skip


class ScriptedWorkflow:
    """`ClaimPipeline.run` over the real workflow, with function nodes for the
    agents: the judge answers from `answers` in turn, each model call reports
    usage, and the patcher proposes two candidate papers."""

    def __init__(self, answers: list[Any]) -> None:
        self.answers = answers

    async def run(self, claim: ClaimTask, on_event: Any = None) -> ClaimResult:
        answers = iter(self.answers)
        results: list[ClaimResult] = []

        async def retriever(ctx: Context, node_input: Any) -> str:
            ctx.state[RETRIEVED_CHUNKS] = [HIT.model_dump(mode="json")]
            return "retrieved"

        async def judge(ctx: Context, node_input: Any) -> Any:
            return next(answers)

        async def patcher(ctx: Context, node_input: Any) -> str:
            ctx.state[PATCH] = {
                "unified_diff": "--- a\n+++ b\n",
                "candidate_citations": [
                    {"source": "openalex", "title": "Long-Context Retrieval",
                     "arxiv_id": "2312.00002"},
                    {"source": "arxiv", "title": "Other"},
                ],
            }  # fmt: skip
            return "patched"

        async def collect(result: ClaimResult) -> None:
            results.append(result)

        workflow = build_claim_workflow(
            build_deterministic_nodes(MemoryClaimCache(), on_result=collect),
            evidence_retriever=FunctionNode(func=retriever, name="evidence_retriever"),
            faithfulness_judge=FunctionNode(func=judge, name="faithfulness_judge"),
            revision_patcher=FunctionNode(func=patcher, name="revision_patcher"),
        )
        runner = InMemoryRunner(node=workflow, app_name="bench")
        session = await runner.session_service.create_session(
            app_name="bench", user_id="u", state=initial_state(claim)
        )
        message = types.Content(role="user", parts=[types.Part(text="audit")])
        async for event in runner.run_async(
            user_id="u", session_id=session.id, new_message=message
        ):
            await on_event(event)
        for author, prompt in (("evidence_retriever", 900), ("faithfulness_judge", 400)):
            usage = types.GenerateContentResponseUsageMetadata(
                prompt_token_count=prompt, candidates_token_count=prompt // 10
            )
            await on_event(Event(author=author, usage_metadata=usage))
        return results[0]


MODELS = {
    "evidence_retriever": "fast",
    "faithfulness_judge": "strong",
    "revision_patcher": "strong",
}


# --- predictions -----------------------------------------------------------------------


async def test_a_claim_becomes_a_prediction_with_its_judge_responses_and_tokens() -> None:
    answers: list[Any] = ["no JSON at all", judge_answer(quote="not in the paper"), judge_answer()]
    now = [10.0]

    def clock() -> float:
        now[0] += 1.5
        return now[0]

    runner = PredictingRunner(ScriptedWorkflow(answers), MODELS, clock=clock)
    await runner.run(task())
    (found,) = runner.take()
    # Response 1 is no verdict (a schema failure), response 2 validates but
    # misquotes (quote_verifier retries it), response 3 is grounded.
    assert found.judge_responses == [False, True, True]
    assert found.status is EntailmentStatus.CONTRADICTED
    assert found.exact_source_quote == QUOTE
    assert found.evidence_page == 6
    assert found.numeric_mismatch == "claim 84.9 vs paper 81.4"
    assert [c.arxiv_id for c in found.candidates] == ["2312.00002", None]
    assert found.seconds == 1.5
    assert found.tokens["fast"].prompt == 900 and found.tokens["strong"].completion == 40
    assert (found.file, found.line_start, found.cache_hit, found.ungrounded) == (
        "chapter_clean.tex", 3, False, False,
    )  # fmt: skip
    assert runner.take() == []


async def test_a_first_valid_answer_is_one_valid_judge_response() -> None:
    runner = PredictingRunner(ScriptedWorkflow([judge_answer("SUPPORTED")]), MODELS)
    await runner.run(task())
    (found,) = runner.take()
    assert found.judge_responses == [True]
    assert found.candidates == []  # supported: no patch


async def test_predictions_come_out_in_document_order() -> None:
    runner = PredictingRunner(ScriptedWorkflow([judge_answer("SUPPORTED")] * 3), MODELS)
    for claim in (task(9), task(3, "chapter_corrupted.tex"), task(5)):
        runner.pipeline = ScriptedWorkflow([judge_answer("SUPPORTED")])
        await runner.run(claim)
    assert [(p.file, p.line_start) for p in runner.take()] == [
        ("chapter_clean.tex", 5), ("chapter_clean.tex", 9), ("chapter_corrupted.tex", 3),
    ]  # fmt: skip


def test_a_claim_outside_the_benchmark_chapters_is_refused() -> None:
    claim = task(file="notes.tex")
    result = ClaimResult(
        claim_id=claim.claim_id, cite_key=claim.cite_key, claim_fingerprint=None,
        verdict=ClaimVerificationVerdict(
            claim_id="x", cite_key="almeida2024", status=EntailmentStatus.NOT_FOUND,
            reasoning="Nothing in the paper.", confidence=0.3,
        ),
    )  # fmt: skip
    with pytest.raises(RunError, match="no benchmark chapter"):
        prediction(claim, result, seconds=None)


# --- the suite and the run ---------------------------------------------------------------


def test_the_suite_loads_both_chapters(suite_dir: Path) -> None:
    suite = load_suite(suite_dir)
    assert list(suite.chapters) == ["chapter_clean.tex", "chapter_corrupted.tex"]
    assert len(suite.claims) == 3
    hashes = suite.sha256()
    assert set(hashes) == {"claims.jsonl", "chapter_clean.tex", "chapter_corrupted.tex", "papers"}


def test_a_suite_without_claims_or_hashes_is_refused(suite_dir: Path) -> None:
    (suite_dir / "claims.jsonl").write_text("")
    with pytest.raises(RunError, match="no claims yet"):
        load_suite(suite_dir)
    shutil.copy(MINI / "claims.jsonl", suite_dir / "claims.jsonl")
    shutil.copy(MINI / "papers.csv", suite_dir / "papers.csv")
    with pytest.raises(RunError, match="without a sha256"):
        load_suite(suite_dir)


async def test_a_run_resets_the_caches_once_and_audits_each_chapter(suite_dir: Path) -> None:
    suite = load_suite(suite_dir)
    runner = PredictingRunner(ScriptedWorkflow([]), MODELS)
    calls: list[str] = []

    async def reset() -> None:
        calls.append("reset")

    async def audit(file: ChapterFile, text: str, profile: AblationProfile) -> ChapterRun:
        calls.append(file)
        assert profile is AblationProfile.DENSE_ONLY
        assert text == suite.chapters[file]
        runner.pipeline = ScriptedWorkflow([judge_answer("SUPPORTED")])
        await runner.run(task(3, file))
        return ChapterRun(
            file=file, audit_run_id=uuid.uuid4(), trace_id=None, seconds=1.0, extraction_seconds=0.2
        )

    chapters, predictions = await run_suite(suite, AblationProfile.DENSE_ONLY, audit, runner, reset)
    assert calls == ["reset", "chapter_clean.tex", "chapter_corrupted.tex"]
    assert [c.file for c in chapters] == ["chapter_clean.tex", "chapter_corrupted.tex"]
    assert [p.file for p in predictions] == ["chapter_clean.tex", "chapter_corrupted.tex"]


async def test_retrieval_is_checked_with_the_claims_text_where_the_paper_holds_the_evidence(
    suite_dir: Path,
) -> None:
    suite = load_suite(suite_dir)
    asked: list[tuple[str, str, int]] = []

    async def search(cite_key: str, query: str, top_k: int) -> list[ChunkHit]:
        asked.append((cite_key, query, top_k))
        return [HIT]

    checks = await retrieval_checks(search, suite.claims)
    assert [c.claim_id for c in checks] == [c.claim_id for c in suite.claims]
    assert all(top_k == 5 for _, _, top_k in asked)
    assert all("\\cite" not in query for _, query, _ in asked)
    assert checks[0].chunks[0].page == 6
    swap = suite.claims[0].model_copy(update={"failure_mode": "citation_key_swap"})
    fabricated = suite.claims[0].model_copy(update={"failure_mode": "fabricated_metric"})
    assert not measures_retrieval(swap) and not measures_retrieval(fabricated)


def test_the_query_drops_citation_commands() -> None:
    assert (
        query_text("Adapters reach 81.4 EM \\citep[p.~6]{almeida2024}.")
        == "Adapters reach 81.4 EM ."
    )


# --- results files -------------------------------------------------------------------------


def document(suite_dir: Path, profile: str, predictions: list[Prediction]) -> dict[str, Any]:
    suite = load_suite(suite_dir)
    texts = {"almeida2024": f"... {QUOTE} ...", "okafor2023": "Recall falls beyond 16k tokens."}
    scores = score(suite.claims, predictions, papers=suite.papers, paper_texts=texts)
    metadata = {"profile": profile, "suite_sha256": suite.sha256(), "models": {"strong": "s"}}
    return results_document(metadata, [], predictions, [], scores)


def claim_verdicts(suite_dir: Path, status: str) -> list[Prediction]:
    return [
        Prediction(
            file=c.file,
            line_start=c.line,
            line_end=c.line,
            cite_key=c.cite_key,
            status=EntailmentStatus(status if not c.is_clean else "SUPPORTED"),
            exact_source_quote=QUOTE,
            evidence_page=c.gold_page,
        )  # fmt: skip
        for c in load_suite(suite_dir).claims
    ]


def test_two_profiles_side_by_side(suite_dir: Path) -> None:
    full = document(suite_dir, "full", claim_verdicts(suite_dir, "CONTRADICTED"))
    control = document(suite_dir, "dense-only", claim_verdicts(suite_dir, "SUPPORTED"))
    table = comparison_table([full, control])
    assert table.splitlines()[0] == "| Metric | `full` | `dense-only` |"
    detection = next(line for line in table.splitlines() if line.startswith("| Error detection F1"))
    assert detection == "| Error detection F1 | 1.000 | 0.000 |"
    assert "different models" not in table


DASHBOARD_FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "frontend"
    / "src"
    / "test"
    / "fixtures"
    / "ablation-results"
)


def test_the_dashboard_fixtures_are_real_results_files(suite_dir: Path) -> None:
    """The benchmark dashboard (W4-07) reads results files as the runner writes them;
    its tests use these, recorded here from the fictional suite. `UPDATE_GOLDEN=1`
    writes them again."""
    runs = {
        "full-1": ("full", "2026-12-01", claim_verdicts(suite_dir, "CONTRADICTED")),
        "full-2": ("full", "2026-12-02", claim_verdicts(suite_dir, "PARTIALLY_SUPPORTED")),
        "dense-only": ("dense-only", "2026-12-03", claim_verdicts(suite_dir, "SUPPORTED")),
    }
    for name, (profile, day, predictions) in runs.items():
        result = document(suite_dir, profile, predictions)
        result["metadata"] = {
            "protocol": "ablation", "profile": profile, "suite": "fictional-suite",
            "suite_sha256": result["metadata"]["suite_sha256"], "claims": 4,
            "git_commit": "0" * 40, "version": "0.0.0", "concurrency": 4,
            "hidden_text_filter": True,
            "models": {"fast": "fixture/fast", "strong": "fixture/strong",
                       "embedding": "fixture/embed"},
            "prompt_sha256": {}, "traced": False, "trace_tags": [],
            "started_at": f"{day}T10:00:00+00:00",
        }  # fmt: skip
        check_golden(DASHBOARD_FIXTURES / f"{day}-ablation-fictional-{name}.json", result)


def check_golden(path: Path, document: Any) -> None:
    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    if os.environ.get("UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert path.read_text() == text, "run with UPDATE_GOLDEN=1 to record it again"


def test_files_of_different_suites_are_not_compared(suite_dir: Path) -> None:
    full = document(suite_dir, "full", claim_verdicts(suite_dir, "CONTRADICTED"))
    other = json.loads(json.dumps(full))
    other["metadata"]["suite_sha256"]["claims.jsonl"] = "0" * 64
    with pytest.raises(NotComparable):
        comparison_table([full, other])
    other = json.loads(json.dumps(full))
    other["metadata"]["models"] = {"strong": "another"}
    assert "different models" in comparison_table([full, other])


def test_the_compare_command(
    suite_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = []
    for profile, status in (("full", "CONTRADICTED"), ("free-json", "NOT_FOUND")):
        path = tmp_path / f"{profile}.json"
        path.write_text(json.dumps(document(suite_dir, profile, claim_verdicts(suite_dir, status))))
        paths.append(str(path))
    assert main(["ablation", "compare", *paths]) == 0
    assert "| Metric | `full` | `free-json` |" in capsys.readouterr().out


def test_the_single_agent_counts_on_the_strong_model() -> None:
    assert agent_models("f", "s")["mono_auditor"] == "s"


def test_the_results_file_is_named_by_date_suite_and_profile(tmp_path: Path) -> None:
    name = results_name(tmp_path / "Data", AblationProfile.NO_CACHE, today="2026-12-05")
    assert name == "2026-12-05-ablation-data-no-cache.json"


class ScriptedMono:
    """`ClaimPipeline.run` under `mono`: the real mono workflow with a function
    node in place of the single agent, answering `answer`."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer

    async def run(self, claim: ClaimTask, on_event: Any = None) -> ClaimResult:
        from app.pipeline.mono import build_mono_workflow

        results: list[ClaimResult] = []

        async def mono_auditor(ctx: Context, node_input: Any) -> Any:
            return self.answer

        async def collect(result: ClaimResult) -> None:
            results.append(result)

        workflow = build_mono_workflow(
            build_deterministic_nodes(MemoryClaimCache(), on_result=collect),
            mono_auditor=FunctionNode(func=mono_auditor, name="mono_auditor"),
        )
        runner = InMemoryRunner(node=workflow, app_name="bench")
        session = await runner.session_service.create_session(
            app_name="bench", user_id="u", state=initial_state(claim)
        )
        message = types.Content(role="user", parts=[types.Part(text="audit")])
        async for event in runner.run_async(
            user_id="u", session_id=session.id, new_message=message
        ):
            await on_event(event)
        return results[0]


@pytest.mark.parametrize(
    ("answer", "responses", "ungrounded"),
    [(judge_answer(), [True], False), (judge_answer("SUPPORTED", quote=None), [False], True)],
)
async def test_the_single_agents_answer_is_its_one_judge_response(
    answer: dict[str, Any], responses: list[bool], ungrounded: bool
) -> None:
    claim = task().model_copy(update={"ablation_profile": AblationProfile.MONO})
    runner = PredictingRunner(ScriptedMono(answer), MODELS)
    await runner.run(claim)
    (found,) = runner.take()
    assert found.judge_responses == responses
    assert found.ungrounded is ungrounded


class RecordingSink:
    def __init__(self) -> None:
        self.scores: list[dict[str, Any]] = []
        self.flushed = 0

    def create_score(
        self, *, name: str, value: float, trace_id: str, data_type: Any, comment: str
    ) -> None:
        self.scores.append(
            {
                "name": name,
                "value": value,
                "trace_id": trace_id,
                "type": data_type,
                "comment": comment,
            }
        )

    def flush(self) -> None:
        self.flushed += 1


def test_each_chapters_trace_gets_its_own_scores(suite_dir: Path) -> None:
    suite = load_suite(suite_dir)
    texts = {"almeida2024": f"... {QUOTE} ...", "okafor2023": "Recall falls beyond 16k tokens."}
    # Clean chapter: both right, one quote invented. Corrupted chapter: the drift
    # is called SUPPORTED.
    predictions = claim_verdicts(suite_dir, "SUPPORTED")
    predictions[1] = predictions[1].model_copy(update={"exact_source_quote": "invented"})
    chapters = [
        ChapterRun(file="chapter_clean.tex", audit_run_id=uuid.uuid4(), trace_id="t-clean",
                   seconds=1, extraction_seconds=0.1),
        ChapterRun(file="chapter_corrupted.tex", audit_run_id=uuid.uuid4(), trace_id="t-bad",
                   seconds=1, extraction_seconds=0.1),
    ]  # fmt: skip
    found = {
        (s.trace_id, s.name): s.value for s in trace_scores(suite, predictions, chapters, texts)
    }
    assert found == {
        ("t-clean", "verdict_exact_match"): 1.0,
        ("t-clean", "quote_groundedness"): 0.5,
        ("t-bad", "verdict_exact_match"): 0.0,
        ("t-bad", "quote_groundedness"): 1.0,
    }  # numeric delta accuracy is undefined: no drift was labelled CONTRADICTED
    untraced = [chapters[0].model_copy(update={"trace_id": None}), chapters[1]]
    assert {s.trace_id for s in trace_scores(suite, predictions, untraced, texts)} == {"t-bad"}

    sink = RecordingSink()
    send_scores(sink, trace_scores(suite, predictions, chapters, texts), comment="ablation full")
    assert len(sink.scores) == 4 and sink.flushed == 1
    assert all(s["type"] == "NUMERIC" and s["comment"] == "ablation full" for s in sink.scores)
