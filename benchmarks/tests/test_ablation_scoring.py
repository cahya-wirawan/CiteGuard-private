"""The benchmark scorer (EVALUATION.md, "Metrics"; W3-09) on invented claims and
predictions. Nothing here calls a model."""

from typing import Any

import pytest
from citeguard_bench.ablation.scoring import (
    ERROR,
    Candidate,
    Prediction,
    Price,
    RetrievalCheck,
    RetrievedChunk,
    TokenUsage,
    overlaps,
    recovered,
    score,
)
from citeguard_bench.schema import ClaimRecord, PaperRecord
from citeguard_contracts import EntailmentStatus

PAPERS = [
    PaperRecord(cite_key="almeida2024", arxiv_id="2401.00001v2", title="Sparse Adapters",
                year=2024, licence="CC-BY-4.0"),
    PaperRecord(cite_key="okafor2023", arxiv_id="2312.00002v1", title="Long-Context Retrieval",
                year=2023, licence="CC-BY-4.0"),
    PaperRecord(cite_key="brook2022", arxiv_id="2201.00003v3", title="A Brook of Tokens",
                year=2022, licence="CC-BY-4.0"),
]  # fmt: skip
TEXTS = {
    "almeida2024": "Intro. With only 0.8% of parameters updated, the adapter model obtains "
    "81.4 EM on ReadSet. The efﬁcient variant converges in four epochs. Retrieval helps.",
    "okafor2023": "Beyond 16k tokens, recall falls monotonically for every retriever we test.",
    "brook2022": "Brook reports token statistics only.",
}
QUOTE_A = "With only 0.8% of parameters updated, the adapter model obtains 81.4 EM on ReadSet."
QUOTE_O = "Beyond 16k tokens, recall falls monotonically for every retriever we test."


def record(claim_id: str, line: int, **fields: Any) -> ClaimRecord:
    clean = claim_id.endswith("a")
    base: dict[str, Any] = {
        "claim_id": claim_id, "pair_id": claim_id[:-1],
        "file": "chapter_clean.tex" if clean else "chapter_corrupted.tex", "line": line,
        "claim_text": f"Claim {claim_id} \\citep{{almeida2024}}.", "cite_key": "almeida2024",
        "label": "SUPPORTED", "is_numeric": False, "gold_quote": QUOTE_A, "gold_page": 6,
        "gold_section": "4", "gold_in_table": False, "annotator": "A",
    }  # fmt: skip
    return ClaimRecord.model_validate(base | fields)


NUMERIC = {"is_numeric": True, "gold_value_paper": "81.4", "gold_value_claim": "81.4"}
CLAIMS = [
    record("C001a", 3, **NUMERIC),
    record("C001b", 3, label="CONTRADICTED", failure_mode="numeric_drift",
           **(NUMERIC | {"gold_value_claim": "84.9"})),
    record("C002a", 4, cite_key="okafor2023", gold_quote=QUOTE_O, gold_page=4,
           claim_text="Claim C002a \\citep{okafor2023}."),
    record("C002b", 4, label="NOT_FOUND", failure_mode="citation_key_swap",
           cite_key="brook2022", gold_cite_key="okafor2023", gold_quote=QUOTE_O, gold_page=4,
           claim_text="Claim C002b \\citep{brook2022}."),
    record("C003a", 5),
    record("C003b", 5, label="CONTRADICTED", failure_mode="polarity_inversion"),
    record("C004a", 6, graph_conflict_expected=True,
           graph_conflict={"cite_key": "okafor2023", "quote": "79.0 EM.", "page": 9}),
    record("C004b", 6, label="PARTIALLY_SUPPORTED", failure_mode="scope_inflation"),
]  # fmt: skip


def verdict(claim: ClaimRecord, status: str | None = None, **fields: Any) -> Prediction:
    """A correct prediction for `claim`, or with `status`."""
    label = status or claim.label
    quoted = label != "NOT_FOUND"
    base: dict[str, Any] = {
        "file": claim.file, "line_start": claim.line, "line_end": claim.line,
        "cite_key": claim.cite_key, "status": label,
        "exact_source_quote": claim.gold_quote if quoted else None,
        "evidence_page": claim.gold_page if quoted else None,
    }  # fmt: skip
    return Prediction.model_validate(base | fields)


def perfect() -> list[Prediction]:
    return [verdict(c) for c in CLAIMS]


def run(predictions: list[Prediction], **options: Any) -> Any:
    return score(CLAIMS, predictions, papers=PAPERS, paper_texts=TEXTS, **options)


def replace(
    predictions: list[Prediction], claim_id: str, new: Prediction | None
) -> list[Prediction]:
    """The predictions without those on `claim_id`'s line, plus `new`."""
    target = claim(claim_id)
    rest = [p for p in predictions if not p.covers(target.file, target.line)]
    return rest if new is None else [*rest, new]


def claim(claim_id: str) -> ClaimRecord:
    return next(c for c in CLAIMS if c.claim_id == claim_id)


# --- accuracy --------------------------------------------------------------------------


def test_a_perfect_run() -> None:
    scores = run(perfect())
    accuracy = scores.accuracy
    assert accuracy.macro_f1 == 1.0 and accuracy.exact_match == 1.0
    assert accuracy.error_detection.precision == accuracy.error_detection.recall == 1.0
    assert accuracy.pair_accuracy == 1.0 and accuracy.extraction_recall == 1.0
    assert accuracy.detection_rate == {
        "numeric_drift": 1.0, "polarity_inversion": 1.0, "scope_inflation": 1.0,
        "citation_key_swap": 1.0, "fabricated_metric": None,
    }  # fmt: skip
    assert accuracy.errors == 0 and accuracy.extra_verdicts == 0
    assert scores.grounding.quote_groundedness == 1.0


def test_one_wrong_label_by_hand() -> None:
    # The polarity inversion is called SUPPORTED.
    predictions = replace(perfect(), "C003b", verdict(claim("C003b"), "SUPPORTED"))
    accuracy = run(predictions).accuracy
    # SUPPORTED: 4 of 5 predictions right, all 4 found; CONTRADICTED: 1 of 1, 1 of 2.
    assert accuracy.per_class["SUPPORTED"].precision == pytest.approx(0.8)
    assert accuracy.per_class["SUPPORTED"].recall == 1.0
    assert accuracy.per_class["CONTRADICTED"].recall == 0.5
    f1_supported, f1_contradicted = 2 * 0.8 / 1.8, 2 * 0.5 / 1.5
    assert accuracy.macro_f1 == pytest.approx((f1_supported + f1_contradicted + 1 + 1) / 4)
    assert accuracy.confusion["CONTRADICTED"]["SUPPORTED"] == 1
    assert accuracy.exact_match == pytest.approx(7 / 8)
    assert accuracy.detection_rate["polarity_inversion"] == 0.0
    assert accuracy.pair_accuracy == 0.75
    assert accuracy.error_detection.recall == 0.75 and accuracy.error_detection.precision == 1.0


def test_a_line_without_a_verdict_is_an_error_and_stays_in_every_denominator() -> None:
    predictions = replace(replace(perfect(), "C001b", None), "C003a", None)
    accuracy = run(predictions).accuracy
    assert accuracy.errors == 2
    assert accuracy.confusion["CONTRADICTED"][ERROR] == 1
    assert accuracy.confusion["SUPPORTED"][ERROR] == 1
    assert accuracy.per_class["SUPPORTED"].support == 4
    assert accuracy.per_class["SUPPORTED"].recall == 0.75
    # Binary view: the missing twin is a miss, the missing clean claim a false alarm.
    assert accuracy.error_detection.recall == 0.75
    assert accuracy.error_detection.precision == 0.75
    assert accuracy.detection_rate["numeric_drift"] == 0.0
    assert accuracy.extraction_recall == 0.75


def test_the_most_severe_of_several_verdicts_counts() -> None:
    c = claim("C001b")
    split = [verdict(c, "SUPPORTED"), verdict(c, "PARTIALLY_SUPPORTED"), verdict(c)]
    predictions = replace(perfect(), "C001b", None) + split
    assert run(predictions).accuracy.macro_f1 == 1.0
    first_only = replace(perfect(), "C001b", None) + split[:2]
    assert run(first_only).accuracy.confusion["CONTRADICTED"]["PARTIALLY_SUPPORTED"] == 1


def test_a_span_covering_the_line_matches_and_other_lines_are_extra() -> None:
    c = claim("C003a")
    wide = verdict(c, line_start=4, line_end=5)
    elsewhere = verdict(c, line_start=40, line_end=40)
    predictions = replace(perfect(), "C003a", wide) + [elsewhere]
    accuracy = run(predictions).accuracy
    assert accuracy.extra_verdicts == 1
    assert accuracy.confusion["SUPPORTED"]["SUPPORTED"] == 4


def test_the_extractor_must_find_the_right_cite_key() -> None:
    c = claim("C003a")
    predictions = replace(perfect(), "C003a", verdict(c, cite_key="okafor2023"))
    assert run(predictions).accuracy.extraction_recall == pytest.approx(7 / 8)


def test_an_ungrounded_result_scores_as_not_found() -> None:
    c = claim("C002b")
    predictions = replace(perfect(), "C002b", verdict(c, ungrounded=True))
    scores = run(predictions)
    assert scores.accuracy.macro_f1 == 1.0
    assert scores.grounding.ungrounded_rate == pytest.approx(1 / 8)


# --- grounding ---------------------------------------------------------------------------


def test_quote_groundedness_is_measured_against_the_whole_paper() -> None:
    c = claim("C003a")
    # Normalised: a ligature and spaces differ from the paper, and still match.
    spaced = verdict(c, exact_source_quote="The  efficient variant converges   in four epochs.")
    invented = verdict(claim("C003b"), exact_source_quote="The adapter wins every benchmark.")
    predictions = replace(replace(perfect(), "C003a", spaced), "C003b", invented)
    grounding = run(predictions).grounding
    # Every verdict but the swap's NOT_FOUND carries a quote; one is invented.
    assert grounding.quotes == 7
    assert grounding.quote_groundedness == pytest.approx(6 / 7)


def test_groundedness_needs_every_quoted_papers_text() -> None:
    with pytest.raises(ValueError, match="no full text for okafor2023"):
        score(CLAIMS, perfect(), papers=PAPERS, paper_texts={"almeida2024": TEXTS["almeida2024"]})


def test_evidence_page_accuracy_allows_one_page() -> None:
    near = verdict(claim("C001a"), evidence_page=7)
    far = verdict(claim("C003a"), evidence_page=9)
    none = verdict(claim("C004a"), evidence_page=None)
    predictions = replace(replace(replace(perfect(), "C001a", near), "C003a", far), "C004a", none)
    # Correct and not NOT_FOUND: 7 claims; two miss the page.
    assert run(predictions).grounding.evidence_page_accuracy == pytest.approx(5 / 7)


def test_numeric_delta_needs_both_values() -> None:
    c = claim("C001b")
    both = replace(perfect(), "C001b", verdict(c, numeric_mismatch="claim 84.9 vs paper 81.4"))
    assert run(both).grounding.numeric_delta_accuracy == 1.0
    one = replace(perfect(), "C001b", verdict(c, numeric_mismatch="the paper says 81.4"))
    assert run(one).grounding.numeric_delta_accuracy == 0.0
    missed = replace(perfect(), "C001b", verdict(c, "SUPPORTED"))
    assert run(missed).grounding.numeric_delta_accuracy is None


@pytest.mark.parametrize(
    ("candidates", "found"),
    [
        ([Candidate(arxiv_id="2312.00002v4", title="x")], True),  # another version
        ([Candidate(arxiv_id="arXiv:2312.00002")], True),
        ([Candidate(title="Long-context  retrieval!")], True),
        (
            [Candidate(title=f"Other {i}") for i in range(5)] + [Candidate(arxiv_id="2312.00002")],
            False,
        ),
        ([], False),
    ],
)
def test_citation_recovery_within_five(candidates: list[Candidate], found: bool) -> None:
    assert recovered(candidates, PAPERS[1]) is found
    predictions = replace(perfect(), "C002b", verdict(claim("C002b"), candidates=candidates))
    assert run(predictions).grounding.citation_recovery_at_5 == (1.0 if found else 0.0)


# --- structured output, retrieval, efficiency -------------------------------------------------


def test_schema_pass_at_1_and_retries() -> None:
    predictions = perfect()
    predictions[0] = predictions[0].model_copy(update={"judge_responses": [True]})
    predictions[1] = predictions[1].model_copy(update={"judge_responses": [False, False, True]})
    predictions[2] = predictions[2].model_copy(update={"judge_responses": [False, True]})
    structured = run(predictions).structured_output
    assert structured.schema_pass_at_1 == pytest.approx(1 / 3)
    assert structured.parse_retries_per_100 == pytest.approx(100 * 3 / 8)


def test_overlap_with_the_gold_quote() -> None:
    assert overlaps(f"Some text. {QUOTE_A} More.", QUOTE_A)
    assert overlaps("the adapter model obtains 81.4 EM on ReadSet in total", QUOTE_A)
    assert not overlaps("the adapter model obtains 79.0 EM elsewhere", QUOTE_A)
    assert overlaps("Short quote here.", "Short quote")


def test_recall_at_5_and_contradiction_rates() -> None:
    def check(claim_id: str, page: int, text: str, rank: int = 0) -> RetrievalCheck:
        chunks = [RetrievedChunk(page=1, text="filler")] * rank
        return RetrievalCheck(
            claim_id=claim_id, chunks=chunks + [RetrievedChunk(page=page, text=text)]
        )

    checks = [
        check("C001a", 6, QUOTE_A),
        check("C001b", 6, QUOTE_A, rank=4),  # fifth: still counts
        check("C003a", 6, QUOTE_A, rank=5),  # sixth: too late
        check("C004a", 2, QUOTE_A),  # wrong page
        check("C002b", 4, QUOTE_O),  # a swap: not measured
    ]
    probe = verdict(claim("C004a"), graph_conflict_detected=True)
    alarm = verdict(claim("C003a"), graph_conflict_detected=True)
    predictions = replace(replace(perfect(), "C004a", probe), "C003a", alarm)
    retrieval = run(predictions, retrieval_checks=checks).retrieval
    assert retrieval.recall_at_5 == 0.5
    assert retrieval.recall_at_5_numeric_drift == 1.0
    assert retrieval.contradiction_detection_rate == 1.0
    assert retrieval.contradiction_false_positive_rate == pytest.approx(1 / 3)


def test_latency_tokens_and_cost() -> None:
    predictions = [
        p.model_copy(
            update={
                "seconds": float(i + 1),
                "cache_hit": i < 2,
                "tokens": {
                    "fast": TokenUsage(prompt=1000, completion=100),
                    "strong": TokenUsage(prompt=500, completion=50),
                },
            }
        )  # fmt: skip
        for i, p in enumerate(perfect())
    ]
    prices = {"fast": Price(prompt=0.5, completion=2.0), "strong": Price(prompt=5, completion=20)}
    efficiency = run(predictions, prices=prices).efficiency
    assert efficiency.latency_p50 == pytest.approx(4.5)
    assert efficiency.latency_p95 == pytest.approx(7.65)
    assert efficiency.tokens_per_claim == 1650
    per_claim = (1000 * 0.5 + 100 * 2 + 500 * 5 + 50 * 20) / 1_000_000
    assert efficiency.cost_per_100_claims == pytest.approx(100 * per_claim)
    assert efficiency.cache_hit_rate == 0.25
    unpriced = run(predictions, prices={"fast": prices["fast"]}).efficiency
    assert unpriced.cost_per_100_claims is None and unpriced.unpriced_models == ["strong"]


def test_statuses_are_the_contract_labels() -> None:
    assert [s.value for s in EntailmentStatus] == [
        "SUPPORTED", "PARTIALLY_SUPPORTED", "CONTRADICTED", "NOT_FOUND",
    ]  # fmt: skip
