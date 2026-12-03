"""Ablation profiles (docs/EVALUATION.md, "Ablations"; TDD §12).

One audit run uses one profile. The profile is the only thing a component reads
to decide whether its feature is on: a node or server asks `switches(profile)`
instead of comparing profile names itself, so adding a profile changes this
file only. The profile travels with the run (the audit worker's per-claim
state), reaches the MCP servers as the `PROFILE_HEADER` request header and is
recorded on spans as the `SPAN_ATTRIBUTE` attribute.
"""

from dataclasses import dataclass
from enum import StrEnum


class AblationProfile(StrEnum):
    FULL = "full"
    MONO = "mono"
    FREE_JSON = "free-json"
    DENSE_ONLY = "dense-only"
    NO_CACHE = "no-cache"
    UNSANITIZED = "unsanitized"


PROFILE_HEADER = "X-CiteGuard-Ablation-Profile"
SPAN_ATTRIBUTE = "ablation_profile"


@dataclass(frozen=True)
class Switches:
    """Which components are on. `full` has every switch on; each other profile
    turns off exactly the factor its ablation measures."""

    multi_agent: bool = True
    """Separate agents with `quote_verifier` and `revision_patcher` (off: `mono`)."""
    constrained_output: bool = True
    """The judge's `output_schema` (off: `free-json`, lenient parsing instead)."""
    lexical_retrieval: bool = True
    """BM25 fused with dense search in `search_paper_chunks` (off: `dense-only`)."""
    graph_retrieval: bool = True
    """`query_lightrag_graph` available to `evidence_retriever` (off: `dense-only`)."""
    claim_cache: bool = True
    """`cache_router` looks up and `cache_writer` stores verdicts (off: `no-cache`)."""
    author_memory: bool = True
    """Remembered exceptions mark matching findings as suppressed (off: `no-cache`,
    the run without memory across runs). A suppression never changes a verdict and
    keeps the patch (dismissed), so it does not change what a benchmark scores."""
    sanitize_evidence: bool = True
    """`evidence_sanitizer` cleans and wraps chunks (off: `unsanitized`)."""
    judge_without_tools: bool = True
    """The judge holds no MCP tool (off: `unsanitized`, it gets the retriever's)."""
    hidden_text_filter: bool = True
    """The ingestion's visibility check removes hidden PDF text (off: `unsanitized`).
    It applies when a paper is ingested, not per run, so the `unsanitized` control
    runs on papers ingested again with `HIDDEN_TEXT_FILTER=false` (TDD §12)."""


_SWITCHES: dict[AblationProfile, Switches] = {
    AblationProfile.FULL: Switches(),
    AblationProfile.MONO: Switches(multi_agent=False),
    AblationProfile.FREE_JSON: Switches(constrained_output=False),
    AblationProfile.DENSE_ONLY: Switches(lexical_retrieval=False, graph_retrieval=False),
    AblationProfile.NO_CACHE: Switches(claim_cache=False, author_memory=False),
    AblationProfile.UNSANITIZED: Switches(
        sanitize_evidence=False, judge_without_tools=False, hidden_text_filter=False
    ),
}


def switches(profile: AblationProfile | str) -> Switches:
    """The switches of a profile. An unknown name raises `ValueError`: running a
    benchmark under a misspelt profile would silently measure `full`."""
    return _SWITCHES[parse_profile(profile)]


def parse_profile(value: AblationProfile | str | None) -> AblationProfile:
    """A profile from a header or setting; empty or missing means `full`."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return AblationProfile.FULL
    return AblationProfile(value.strip().lower())
