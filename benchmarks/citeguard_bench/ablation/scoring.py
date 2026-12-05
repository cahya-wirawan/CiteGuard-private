"""Scoring one run of the benchmark (EVALUATION.md, "Metrics").

The input is what a run produced, as `Prediction`s (one per verdict the system
returned, with its file and line span), plus what the evaluator measures itself:
the full text of each cited paper, for quote groundedness, and the tool-level
retrieval checks, for Recall@5. Nothing here calls a model.

The scoring rules, as the protocol states them:

- A prediction is matched to a benchmark claim by file and line: it matches
  every benchmark line its span covers.
- A benchmark line without a verdict is `ERROR`, which is wrong for every class
  and never leaves a denominator. In the binary error-detection view it counts
  against the system too: a missed corruption on a corrupted line, a false alarm
  on a clean one.
- Several verdicts on one line (the extractor split it): the most severe counts,
  `CONTRADICTED`, then `NOT_FOUND`, `PARTIALLY_SUPPORTED`, `SUPPORTED`.
- An `UNGROUNDED` result counts as its reported status, `NOT_FOUND`; the
  ungrounded rate is reported separately.
- Verdicts on lines that are no benchmark claim are counted, not scored.

Where the protocol leaves a detail open, this module decides it, and says so
where it does: an undefined precision or F1 is 0; evidence page accuracy
leaves out claims whose correct label is `NOT_FOUND`, which have no evidence to
point at; a retrieved chunk overlaps the gold quote when it contains the whole
quote or a run of `OVERLAP_WORDS` of its words.
"""

import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Final, Literal

from citeguard_contracts import EntailmentStatus
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt

from citeguard_bench.dataset import longest_shared_run, number_in
from citeguard_bench.memory.protocol import percentile
from citeguard_bench.quotes import normalize_quote
from citeguard_bench.schema import CORRUPTION_TARGETS, ClaimRecord, PaperRecord

LABELS: Final[tuple[str, ...]] = tuple(status.value for status in EntailmentStatus)
ERROR: Final = "ERROR"
# Most severe first (EVALUATION.md, "Scoring rules").
SEVERITY: Final[tuple[str, ...]] = ("CONTRADICTED", "NOT_FOUND", "PARTIALLY_SUPPORTED", "SUPPORTED")
OVERLAP_WORDS: Final = 8
TOP_K: Final = 5
RECOVERY_K: Final = 5
ChapterFile = Literal["chapter_clean.tex", "chapter_corrupted.tex"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Candidate(_Model):
    """A candidate citation the patcher proposed, in its order."""

    arxiv_id: str | None = None
    title: str = ""


class TokenUsage(_Model):
    prompt: NonNegativeInt = 0
    completion: NonNegativeInt = 0


class Prediction(_Model):
    """One verdict of the run, as the audit report gives it, with what the runner
    measured around it."""

    file: ChapterFile
    line_start: Annotated[int, Field(ge=1)]
    line_end: Annotated[int, Field(ge=1)]
    cite_key: str
    status: EntailmentStatus
    ungrounded: bool = False
    exact_source_quote: str | None = None
    evidence_page: Annotated[int, Field(ge=1)] | None = None
    numeric_mismatch: str | None = None
    graph_conflict_detected: bool = False
    candidates: list[Candidate] = Field(default_factory=list)
    cache_hit: bool = False
    seconds: Annotated[float, Field(ge=0)] | None = None
    # Tokens per model name, summed over the claim's model calls.
    tokens: dict[str, TokenUsage] = Field(default_factory=dict)
    # Whether each judge response validated (schema and grounding rule), in order.
    judge_responses: list[bool] = Field(default_factory=list)

    def covers(self, file: str, line: int) -> bool:
        return self.file == file and self.line_start <= line <= self.line_end


class RetrievedChunk(_Model):
    page: Annotated[int, Field(ge=1)]
    text: str


class RetrievalCheck(_Model):
    """`search_paper_chunks` called with the claim's text and gold cite key, as
    the protocol measures retrieval: the chunks in rank order."""

    claim_id: str
    chunks: list[RetrievedChunk]


class Price(_Model):
    """List prices on the run date, per million tokens."""

    prompt: Annotated[float, Field(ge=0)]
    completion: Annotated[float, Field(ge=0)]


# --- results ------------------------------------------------------------------------


class ClassScores(_Model):
    precision: float
    recall: float
    f1: float
    support: int


class BinaryScores(_Model):
    precision: float
    recall: float
    f1: float


class Accuracy(_Model):
    macro_f1: float
    # The share of claims whose label is exactly the gold label (LangFuse's
    # `verdict_exact_match`, TDD §10.2); a line without a verdict is wrong.
    exact_match: float | None
    per_class: dict[str, ClassScores]
    # confusion[gold][predicted], predicted including ERROR.
    confusion: dict[str, dict[str, int]]
    error_detection: BinaryScores
    detection_rate: dict[str, float | None]
    pair_accuracy: float | None
    extraction_recall: float | None
    errors: int
    extra_verdicts: int


class Grounding(_Model):
    quote_groundedness: float | None
    quotes: int
    evidence_page_accuracy: float | None
    numeric_delta_accuracy: float | None
    ungrounded_rate: float | None
    citation_recovery_at_5: float | None


class StructuredOutput(_Model):
    schema_pass_at_1: float | None
    parse_retries_per_100: float | None


class Retrieval(_Model):
    recall_at_5: float | None
    recall_at_5_numeric_drift: float | None
    contradiction_detection_rate: float | None
    contradiction_false_positive_rate: float | None


class Efficiency(_Model):
    latency_p50: float | None
    latency_p95: float | None
    tokens_per_claim: float | None
    cost_per_100_claims: float | None
    cache_hit_rate: float | None
    unpriced_models: list[str]


class Scores(_Model):
    claims: int
    accuracy: Accuracy
    grounding: Grounding
    structured_output: StructuredOutput
    retrieval: Retrieval
    efficiency: Efficiency


# --- matching -----------------------------------------------------------------------


def _share(hits: int, total: int) -> float | None:
    return hits / total if total else None


def _f1(precision: float, recall: float) -> float:
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def match(
    claims: Sequence[ClaimRecord], predictions: Sequence[Prediction]
) -> tuple[dict[str, list[Prediction]], int]:
    """Each benchmark claim's verdicts, and the number of verdicts on no benchmark line."""
    matched: dict[str, list[Prediction]] = {}
    used: set[int] = set()
    for claim in claims:
        on_line = [p for p in predictions if p.covers(claim.file, claim.line)]
        matched[claim.claim_id] = on_line
        used.update(id(p) for p in on_line)
    return matched, sum(1 for p in predictions if id(p) not in used)


def decisive(verdicts: Sequence[Prediction]) -> Prediction | None:
    """The verdict that counts for a line: the most severe one."""
    if not verdicts:
        return None
    return min(verdicts, key=lambda p: SEVERITY.index(p.status.value))


def predicted_label(verdicts: Sequence[Prediction]) -> str:
    chosen = decisive(verdicts)
    return ERROR if chosen is None else chosen.status.value


# --- the metrics --------------------------------------------------------------------


def accuracy(claims: Sequence[ClaimRecord], matched: Mapping[str, list[Prediction]]) -> Accuracy:
    predicted = {c.claim_id: predicted_label(matched[c.claim_id]) for c in claims}
    confusion = {gold: dict.fromkeys((*LABELS, ERROR), 0) for gold in LABELS}
    for claim in claims:
        confusion[claim.label][predicted[claim.claim_id]] += 1
    per_class: dict[str, ClassScores] = {}
    for label in LABELS:
        tp = confusion[label][label]
        predicted_as = sum(confusion[gold][label] for gold in LABELS)
        support = sum(confusion[label].values())
        precision = tp / predicted_as if predicted_as else 0.0
        recall = tp / support if support else 0.0
        per_class[label] = ClassScores(
            precision=precision, recall=recall, f1=_f1(precision, recall), support=support
        )

    def flagged(claim: ClaimRecord) -> bool:
        label = predicted[claim.claim_id]
        if label == ERROR:  # wrong either way
            return claim.is_clean
        return label != "SUPPORTED"

    corrupted = [c for c in claims if not c.is_clean]
    true_flags = sum(1 for c in corrupted if flagged(c))
    all_flags = sum(1 for c in claims if flagged(c))
    precision = true_flags / all_flags if all_flags else 0.0
    recall = true_flags / len(corrupted) if corrupted else 0.0
    modes: dict[str, float | None] = {}
    for mode in CORRUPTION_TARGETS:
        of_mode = [c for c in corrupted if c.failure_mode == mode]
        detected = sum(1 for c in of_mode if predicted[c.claim_id] not in {ERROR, "SUPPORTED"})
        modes[mode] = _share(detected, len(of_mode))
    pairs: dict[str, list[bool]] = {}
    for claim in claims:
        pairs.setdefault(claim.pair_id, []).append(predicted[claim.claim_id] == claim.label)
    complete = [results for results in pairs.values() if len(results) == 2]
    extracted = sum(1 for c in claims if any(p.cite_key == c.cite_key for p in matched[c.claim_id]))
    return Accuracy(
        macro_f1=sum(s.f1 for s in per_class.values()) / len(LABELS),
        exact_match=_share(sum(confusion[label][label] for label in LABELS), len(claims)),
        per_class=per_class,
        confusion=confusion,
        error_detection=BinaryScores(precision=precision, recall=recall, f1=_f1(precision, recall)),
        detection_rate=modes,
        pair_accuracy=_share(sum(1 for r in complete if all(r)), len(complete)),
        extraction_recall=_share(extracted, len(claims)),
        errors=sum(1 for label in predicted.values() if label == ERROR),
        extra_verdicts=0,
    )


def _arxiv_base(identifier: str | None) -> str | None:
    if not identifier:
        return None
    return re.sub(r"v\d+$", "", identifier.strip().lower().removeprefix("arxiv:"))


def _title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def recovered(
    candidates: Sequence[Candidate], paper: PaperRecord | None, k: int = RECOVERY_K
) -> bool:
    """Whether `paper` is among the first `k` candidates, by arXiv ID or title."""
    if paper is None:
        return False
    wanted_id, wanted_title = _arxiv_base(paper.arxiv_id), _title_key(paper.title)
    return any(
        (_arxiv_base(c.arxiv_id) == wanted_id) or (c.title and _title_key(c.title) == wanted_title)
        for c in candidates[:k]
    )


def grounding(
    claims: Sequence[ClaimRecord],
    matched: Mapping[str, list[Prediction]],
    paper_texts: Mapping[str, str],
    papers: Sequence[PaperRecord],
) -> Grounding:
    normalised = {key: normalize_quote(text) for key, text in paper_texts.items()}
    by_key = {p.cite_key: p for p in papers}
    quoted = [p for c in claims for p in matched[c.claim_id] if p.exact_source_quote is not None]
    missing = sorted({p.cite_key for p in quoted} - normalised.keys())
    if missing:
        raise ValueError(f"no full text for {', '.join(missing)}: quote groundedness needs it")
    grounded = sum(
        1 for p in quoted if normalize_quote(p.exact_source_quote or "") in normalised[p.cite_key]
    )
    chosen = {c.claim_id: decisive(matched[c.claim_id]) for c in claims}
    correct: list[tuple[ClaimRecord, Prediction]] = []
    for claim in claims:
        verdict = chosen[claim.claim_id]
        if verdict is not None and verdict.status.value == claim.label:
            correct.append((claim, verdict))
    with_evidence = [(c, p) for c, p in correct if c.label != "NOT_FOUND"]
    on_page = sum(
        1
        for c, p in with_evidence
        if p.evidence_page is not None and abs(p.evidence_page - c.gold_page) <= 1
    )
    # "Of the numeric-drift claims labelled CONTRADICTED": labelled so by the system.
    drift_found = [
        (c, p)
        for c in claims
        if c.failure_mode == "numeric_drift"
        and (p := chosen[c.claim_id]) is not None
        and p.status.value == "CONTRADICTED"
    ]
    delta = sum(
        1
        for c, p in drift_found
        if p.numeric_mismatch
        and c.gold_value_claim
        and c.gold_value_paper
        and number_in(c.gold_value_claim, p.numeric_mismatch)
        and number_in(c.gold_value_paper, p.numeric_mismatch)
    )
    swaps = [c for c in claims if c.failure_mode == "citation_key_swap"]
    recovered_swaps = sum(
        1
        for c in swaps
        if (p := chosen[c.claim_id]) is not None
        and recovered(p.candidates, by_key.get(c.gold_cite_key or ""))
    )
    ungrounded = sum(1 for p in chosen.values() if p is not None and p.ungrounded)
    return Grounding(
        quote_groundedness=_share(grounded, len(quoted)),
        quotes=len(quoted),
        evidence_page_accuracy=_share(on_page, len(with_evidence)),
        numeric_delta_accuracy=_share(delta, len(drift_found)),
        ungrounded_rate=_share(ungrounded, len(claims)),
        citation_recovery_at_5=_share(recovered_swaps, len(swaps)),
    )


def structured_output(
    claims: Sequence[ClaimRecord], matched: Mapping[str, list[Prediction]]
) -> StructuredOutput:
    judged = [p for c in claims for p in matched[c.claim_id] if p.judge_responses]
    first_valid = sum(1 for p in judged if p.judge_responses[0])
    retries = sum(sum(1 for valid in p.judge_responses[:-1] if not valid) for p in judged)
    return StructuredOutput(
        schema_pass_at_1=_share(first_valid, len(judged)),
        parse_retries_per_100=100 * retries / len(claims) if claims else None,
    )


def overlaps(chunk: str, quote: str, words: int = OVERLAP_WORDS) -> bool:
    """The chunk contains the quote, or a run of `words` of its words (fewer for
    a shorter quote: then the whole quote)."""
    a, b = normalize_quote(chunk), normalize_quote(quote)
    if b in a:
        return True
    needed = min(words, len(re.findall(r"\S+", b)))
    return needed > 0 and longest_shared_run(a, b) >= needed


def retrieval(
    claims: Sequence[ClaimRecord],
    matched: Mapping[str, list[Prediction]],
    checks: Sequence[RetrievalCheck],
) -> Retrieval:
    by_claim = {check.claim_id: check for check in checks}

    def hit(claim: ClaimRecord) -> bool:
        check = by_claim[claim.claim_id]
        return any(
            chunk.page == claim.gold_page and overlaps(chunk.text, claim.gold_quote)
            for chunk in check.chunks[:TOP_K]
        )

    # Swaps cite a paper that does not hold their evidence, and fabricated
    # metrics have none: retrieval is measured where the gold evidence is in the
    # cited paper.
    measurable = [
        c
        for c in claims
        if c.claim_id in by_claim
        and c.failure_mode not in {"citation_key_swap", "fabricated_metric"}
    ]
    drift = [c for c in measurable if c.failure_mode == "numeric_drift"]
    clean = [c for c in claims if c.is_clean]
    probes = [c for c in clean if c.graph_conflict_expected]
    others = [c for c in clean if not c.graph_conflict_expected]

    def conflict(claim: ClaimRecord) -> bool:
        return any(p.graph_conflict_detected for p in matched[claim.claim_id])

    return Retrieval(
        recall_at_5=_share(sum(hit(c) for c in measurable), len(measurable)),
        recall_at_5_numeric_drift=_share(sum(hit(c) for c in drift), len(drift)),
        contradiction_detection_rate=_share(sum(conflict(c) for c in probes), len(probes)),
        contradiction_false_positive_rate=_share(sum(conflict(c) for c in others), len(others)),
    )


def efficiency(
    claims: Sequence[ClaimRecord],
    matched: Mapping[str, list[Prediction]],
    prices: Mapping[str, Price],
) -> Efficiency:
    verdicts = [p for c in claims for p in matched[c.claim_id]]
    seconds = [p.seconds for p in verdicts if p.seconds is not None]
    tokens = [sum(u.prompt + u.completion for u in p.tokens.values()) for p in verdicts]
    models = {model for p in verdicts for model in p.tokens}
    unpriced = sorted(models - prices.keys())
    cost = None
    if verdicts and not unpriced:
        total = sum(
            usage.prompt * prices[model].prompt + usage.completion * prices[model].completion
            for p in verdicts
            for model, usage in p.tokens.items()
        )
        cost = 100 * total / 1_000_000 / len(claims)
    return Efficiency(
        latency_p50=percentile(seconds, 50),
        latency_p95=percentile(seconds, 95),
        tokens_per_claim=sum(tokens) / len(claims) if claims else None,
        cost_per_100_claims=cost,
        cache_hit_rate=_share(sum(1 for p in verdicts if p.cache_hit), len(verdicts)),
        unpriced_models=unpriced,
    )


def score(
    claims: Sequence[ClaimRecord],
    predictions: Sequence[Prediction],
    *,
    papers: Sequence[PaperRecord],
    paper_texts: Mapping[str, str],
    retrieval_checks: Sequence[RetrievalCheck] = (),
    prices: Mapping[str, Price] | None = None,
) -> Scores:
    """Every metric of EVALUATION.md for one run over `claims`."""
    matched, extra = match(claims, predictions)
    result = accuracy(claims, matched)
    result.extra_verdicts = extra
    return Scores(
        claims=len(claims),
        accuracy=result,
        grounding=grounding(claims, matched, paper_texts, papers),
        structured_output=structured_output(claims, matched),
        retrieval=retrieval(claims, matched, retrieval_checks),
        efficiency=efficiency(claims, matched, prices or {}),
    )
