"""The memory protocol (W4-04) without a model: the edit, the metrics, the order
of the three audits, and the measuring wrappers around the real pipeline's
interfaces. The live run (`memory run`) needs the stack and LiteLLM."""

import hashlib
import json
import re
import uuid
from pathlib import Path

import pytest
from app.agents.claim_extractor import ExtractionRequest, GroundedClaims
from app.pipeline.state import ClaimResult, ClaimTask
from citeguard_bench.__main__ import main
from citeguard_bench.dev.records import CHAPTER, CHAPTER_CLEAN, SeededError, load_seeded_errors
from citeguard_bench.memory.protocol import (
    COLD,
    CONTROL,
    WARM,
    ClaimMeasurement,
    Repetition,
    RunMeasurement,
    apply_edits,
    choose_edits,
    compare,
    edit_count,
    markdown_table,
    percentile,
    run_protocol,
    summarise,
)
from citeguard_bench.memory.runner import MeasuredExtractor, MeasuredRunner, OnEvent
from citeguard_contracts import (
    AblationProfile,
    ClaimVerificationVerdict,
    EntailmentStatus,
    ExtractedClaim,
    ExtractedClaimBatch,
)
from google.adk.events.event import Event
from google.genai import types

DEV = Path(__file__).resolve().parents[1] / "dev"

CHAPTER_TEXT = "\n".join(
    [
        r"\section{Results}",
        r"Method A reaches 71.3\% recall \cite{a2020}.",
        r"Method B is faster \cite{b2021}.",
        r"Plain sentence without a citation.",
        r"Method C halves the cost \cite{c2022}.",
        r"Method D improves accuracy \cite{d2023}.",
        r"Method E is robust \cite{e2024}.",
    ]
)
ERRORS = [
    SeededError(error_id="S01", failure_mode="numeric_drift", find="71.3", replace="77.3",
                note="the paper reports 71.3"),
    SeededError(error_id="S02", failure_mode="polarity_inversion", find="is faster",
                replace="is slower", note="the paper says faster"),
    SeededError(error_id="S03", failure_mode="scope_inflation", find="is robust",
                replace="is always robust", note="no such claim"),
]  # fmt: skip


def claim(line: int, status: str = "SUPPORTED", hit: bool = False, tokens: int = 100,
          seconds: float = 1.0, fingerprint: str | None = None) -> ClaimMeasurement:  # fmt: skip
    return ClaimMeasurement(
        line_start=line, line_end=line, cite_key=f"k{line}",
        fingerprint=fingerprint or f"f{line}", status=status, cache_hit=hit, ungrounded=False,
        seconds=seconds, prompt_tokens=tokens, completion_tokens=0,
    )  # fmt: skip


def run(label: str, claims: list[ClaimMeasurement]) -> RunMeasurement:
    profile = AblationProfile.NO_CACHE if label == CONTROL else AblationProfile.FULL
    return RunMeasurement(
        label=label, profile=profile, chapter_sha256="0" * 64, seconds=5.0,
        extraction_seconds=1.0, claims=claims,
    )  # fmt: skip


# --- metrics --------------------------------------------------------------------------


def test_percentiles_interpolate_between_ranks() -> None:
    assert percentile([], 50) is None
    assert percentile([2.0], 95) == 2.0
    assert percentile([4.0, 1.0, 3.0, 2.0], 50) == 2.5
    assert percentile([1.0, 2.0, 3.0, 4.0], 95) == pytest.approx(3.85)
    assert percentile([1.0, 2.0, 3.0, 4.0], 100) == 4.0


def test_a_run_summary_counts_hits_latency_and_tokens() -> None:
    summary = summarise(
        run(
            WARM,
            [
                claim(2, hit=True, tokens=0, seconds=0.1),
                claim(3, seconds=2.0),
                claim(5, "CONTRADICTED", seconds=4.0),
            ],
        )  # fmt: skip
    )
    assert (summary.claims, summary.cache_hits, summary.hit_rate) == (3, 1, 0.3333)
    assert (summary.latency_p50, summary.latency_p95) == (2.0, 3.8)
    assert summary.total_tokens == 200
    assert summary.statuses == {"CONTRADICTED": 1, "SUPPORTED": 2}


def test_the_comparison_reports_savings_and_a_changed_cached_verdict() -> None:
    cold = run(COLD, [claim(2), claim(3), claim(5)])
    warm = run(WARM, [claim(2, hit=True, tokens=0), claim(3, "CONTRADICTED", hit=True, tokens=0),
                      claim(5, fingerprint="edited")])  # fmt: skip
    control = run(CONTROL, [claim(2), claim(3), claim(5, fingerprint="edited")])
    result = compare(cold, warm, control, edited_lines=[5])
    assert (result.expected_hits, result.warm_hits) == (2, 2)
    assert result.warm_token_savings == pytest.approx(2 / 3, abs=1e-4)
    assert result.control_token_savings == 0.0
    assert result.cache_consistency == 0.5
    assert result.inconsistent == ["f3"]


# --- the edit -------------------------------------------------------------------------


def test_an_ungrounded_cold_claim_is_not_expected_from_the_cache() -> None:
    ungrounded = claim(4).model_copy(update={"ungrounded": True})
    cold = run(COLD, [claim(2), ungrounded])
    warm = run(WARM, [claim(2, hit=True, tokens=0), claim(4)])
    result = compare(cold, warm, run(CONTROL, [claim(2), claim(4)]), edited_lines=[])
    assert (result.expected_hits, result.warm_hits) == (1, 1)


def test_the_edit_replaces_fifteen_percent_of_the_claims_at_least_one() -> None:
    assert [edit_count(n) for n in (1, 5, 7, 20, 90)] == [1, 1, 1, 3, 14]


def test_the_edit_is_drawn_with_the_seed_and_refuses_more_than_there_are() -> None:
    first = choose_edits(ERRORS, claims=14, seed=3)
    assert len(first) == 2
    assert first == choose_edits(list(reversed(ERRORS)), claims=14, seed=3)
    assert [e.error_id for e in first] == sorted(e.error_id for e in first)
    with pytest.raises(ValueError, match="only 3 are available"):
        choose_edits(ERRORS, claims=40)


def test_the_development_sets_seeded_errors_make_the_edit() -> None:
    errors = load_seeded_errors(DEV)
    clean = (DEV / CHAPTER / CHAPTER_CLEAN).read_text(encoding="utf-8")
    edits = choose_edits(errors, claims=20, seed=0)
    edited, lines = apply_edits(clean, edits)
    assert len(lines) == 3
    assert len(edited.splitlines()) == len(clean.splitlines())
    for line in lines:
        assert edited.splitlines()[line - 1] != clean.splitlines()[line - 1]


# --- the protocol over a simulated cache ---------------------------------------------


class FakeProduct:
    """Audits each cited line as one claim, with a claim cache keyed by the line's
    text: a miss costs 100 tokens and 2 s, a hit nothing and 0.01 s."""

    def __init__(self) -> None:
        self.cache: dict[str, str] = {}
        self.calls: list[tuple[str, AblationProfile]] = []
        self.resets = 0

    async def reset(self) -> None:
        self.resets += 1
        self.cache.clear()

    async def audit(self, text: str, profile: AblationProfile, label: str) -> RunMeasurement:
        self.calls.append((label, profile))
        claims = []
        for number, line in enumerate(text.splitlines(), start=1):
            keys = re.findall(r"\\cite\{([^}]+)\}", line)
            if not keys:
                continue
            fingerprint = hashlib.sha256(line.encode()).hexdigest()
            use_cache = profile == AblationProfile.FULL
            if use_cache and fingerprint in self.cache:
                status, hit = self.cache[fingerprint], True
            else:
                status = "CONTRADICTED" if any(e.replace in line for e in ERRORS) else "SUPPORTED"
                hit = False
                if use_cache:
                    self.cache[fingerprint] = status
            claims.append(
                claim(
                    number,
                    status,
                    hit,
                    tokens=0 if hit else 100,
                    seconds=0.01 if hit else 2.0,
                    fingerprint=fingerprint,
                )  # fmt: skip
            )
        return run(label, claims)


async def test_cold_then_warm_then_no_cache_on_the_same_edit() -> None:
    product = FakeProduct()
    results = await run_protocol(
        product.audit, product.reset, CHAPTER_TEXT, ERRORS, seed=1, repetitions=2
    )
    assert product.resets == 2
    assert product.calls == [
        (COLD, AblationProfile.FULL), (WARM, AblationProfile.FULL),
        (CONTROL, AblationProfile.NO_CACHE),
    ] * 2  # fmt: skip
    first, second = results
    assert first.edits == second.edits and len(first.edits) == 1
    cold, warm, control = first.summaries
    assert (cold.claims, cold.cache_hits) == (5, 0)
    assert (warm.cache_hits, control.cache_hits) == (4, 0)
    assert first.comparison.expected_hits == first.comparison.warm_hits == 4
    assert first.comparison.cache_consistency == 1.0
    assert first.comparison.warm_token_savings == 0.8
    assert first.comparison.control_token_savings == 0.0
    assert warm.latency_p50 == 0.01
    table = markdown_table(results)
    assert "| 1 | warm | 5 | 4 |" in table
    assert "warm token savings 80.0%" in table


async def test_the_table_command_reads_a_results_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    product = FakeProduct()
    results = await run_protocol(product.audit, product.reset, CHAPTER_TEXT, ERRORS)
    path = tmp_path / "memory.json"
    reps = [rep.model_dump(mode="json") for rep in results]
    path.write_text(json.dumps({"metadata": {}, "repetitions": reps}), encoding="utf-8")
    assert main(["memory", "table", str(path)]) == 0
    assert "| 1 | no-cache | 5 | 0 |" in capsys.readouterr().out
    assert Repetition.model_validate(reps[0]) == results[0]


# --- the wrappers ---------------------------------------------------------------------


def _task(line: int) -> ClaimTask:
    return ClaimTask(
        claim_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        claim=ExtractedClaim(
            claim_text=f"Claim on line {line}.",
            cite_key="a2020",
            line_start=line,
            line_end=line,
            section="Results",
        ),  # fmt: skip
        doc_sha256="a" * 64,
    )


def _usage(prompt: int, completion: int | None) -> Event:
    return Event(
        author="faithfulness_judge",
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt, candidates_token_count=completion
        ),
    )


class ScriptedPipeline:
    """`ClaimPipeline.run`'s interface: emits events with usage, returns a result."""

    def __init__(self, clock: list[float]) -> None:
        self.clock = clock

    async def run(self, task: ClaimTask, on_event: OnEvent | None = None) -> ClaimResult:
        assert on_event is not None
        for event in (_usage(1000, 50), Event(author="cache_router"), _usage(400, None)):
            await on_event(event)
        self.clock[0] += 3.5
        return ClaimResult(
            claim_id=task.claim_id,
            cite_key=task.cite_key,
            claim_fingerprint=task.fingerprint(),
            verdict=ClaimVerificationVerdict(
                claim_id=str(task.claim_id),
                cite_key=task.cite_key,
                status=EntailmentStatus.NOT_FOUND,
                reasoning="No evidence.",
                confidence=0.4,
            ),  # fmt: skip
        )


async def test_the_measured_runner_times_each_claim_and_sums_its_tokens() -> None:
    now = [100.0]
    runner = MeasuredRunner(ScriptedPipeline(now), clock=lambda: now[0])
    late, early = _task(9), _task(4)
    await runner.run(late)
    await runner.run(early)
    claims = runner.take()
    assert [c.line_start for c in claims] == [4, 9]
    first = claims[0]
    assert (first.prompt_tokens, first.completion_tokens, first.total_tokens) == (1400, 50, 1450)
    assert first.seconds == 3.5
    assert first.fingerprint == early.fingerprint()
    assert (first.status, first.cache_hit) == ("NOT_FOUND", False)
    assert runner.take() == []


class SlowExtractor:
    def __init__(self, clock: list[float]) -> None:
        self.clock = clock

    async def extract(self, request: ExtractionRequest) -> GroundedClaims:
        self.clock[0] += 7.25
        return GroundedClaims(ExtractedClaimBatch(file_path="chapter.tex", claims=[]), [])


async def test_the_measured_extractor_times_the_extraction() -> None:
    now = [0.0]
    extractor = MeasuredExtractor(SlowExtractor(now), clock=lambda: now[0])
    request = ExtractionRequest(project_id=uuid.uuid4(), file_path="chapter.tex")
    await extractor.extract(request)
    assert extractor.seconds == 7.25
