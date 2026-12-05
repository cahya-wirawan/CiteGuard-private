"""Results files of several profiles side by side (TDD §12, the ablation matrix).

Files are comparable when they scored the same suite: the same claims, chapters
and papers (`suite_sha256`) and the same models. `comparison_table` refuses
files that differ in the suite and notes a difference in the models.
"""

from collections.abc import Callable, Sequence
from typing import Any, Final

from citeguard_bench.ablation.scoring import Scores

Row = tuple[str, Callable[[Scores], float | int | None], str]

ROWS: Final[tuple[Row, ...]] = (
    ("Macro-F1", lambda s: s.accuracy.macro_f1, "ratio"),
    ("Exact match", lambda s: s.accuracy.exact_match, "ratio"),
    ("Error detection F1", lambda s: s.accuracy.error_detection.f1, "ratio"),
    ("Pair accuracy", lambda s: s.accuracy.pair_accuracy, "ratio"),
    ("Extraction recall", lambda s: s.accuracy.extraction_recall, "ratio"),
    ("Lines without a verdict", lambda s: s.accuracy.errors, "count"),
    ("Quote groundedness", lambda s: s.grounding.quote_groundedness, "ratio"),
    ("Evidence page accuracy", lambda s: s.grounding.evidence_page_accuracy, "ratio"),
    ("Numeric delta accuracy", lambda s: s.grounding.numeric_delta_accuracy, "ratio"),
    ("Ungrounded rate", lambda s: s.grounding.ungrounded_rate, "ratio"),
    ("Citation recovery@5", lambda s: s.grounding.citation_recovery_at_5, "ratio"),
    ("Schema pass@1", lambda s: s.structured_output.schema_pass_at_1, "ratio"),
    ("Parse retries per 100 claims", lambda s: s.structured_output.parse_retries_per_100, "number"),
    ("Recall@5", lambda s: s.retrieval.recall_at_5, "ratio"),
    ("Recall@5, numeric drift", lambda s: s.retrieval.recall_at_5_numeric_drift, "ratio"),
    ("Contradiction detection", lambda s: s.retrieval.contradiction_detection_rate, "ratio"),
    (
        "Contradiction false positives",
        lambda s: s.retrieval.contradiction_false_positive_rate,
        "ratio",
    ),
    ("Latency p50 (s)", lambda s: s.efficiency.latency_p50, "number"),
    ("Latency p95 (s)", lambda s: s.efficiency.latency_p95, "number"),
    ("Tokens per claim", lambda s: s.efficiency.tokens_per_claim, "count"),
    ("Cost per 100 claims (USD)", lambda s: s.efficiency.cost_per_100_claims, "money"),
)


class NotComparable(ValueError):
    """The files scored different suites."""


def _cell(value: float | int | None, kind: str) -> str:
    if value is None:
        return "–"
    if kind == "ratio":
        return f"{value:.3f}"
    if kind == "count":
        return f"{value:,.0f}"
    if kind == "money":
        return f"{value:.2f}"
    return f"{value:.2f}"


def comparison_table(documents: Sequence[dict[str, Any]]) -> str:
    """A Markdown table with one column per results file, in the given order."""
    if not documents:
        raise ValueError("no results to compare")
    suites = {str(sorted(d["metadata"]["suite_sha256"].items())) for d in documents}
    if len(suites) > 1:
        raise NotComparable("the files scored different suites (suite_sha256 differs)")
    scores = [Scores.model_validate(d["scores"]) for d in documents]
    names = [d["metadata"]["profile"] for d in documents]
    lines = [
        "| Metric | " + " | ".join(f"`{n}`" for n in names) + " |",
        "| :--- | " + " | ".join("---:" for _ in names) + " |",
    ]
    for label, metric, kind in ROWS:
        lines.append(f"| {label} | " + " | ".join(_cell(metric(s), kind) for s in scores) + " |")
    models = {str(sorted(d["metadata"]["models"].items())) for d in documents}
    if len(models) > 1:
        lines.append("")
        lines.append(
            "Note: the files used different models, so they are not a controlled ablation."
        )
    return "\n".join(lines) + "\n"
