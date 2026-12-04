"""The memory protocol (EVALUATION.md, "Memory protocol"; W4-04), without a model.

One repetition is three audits of the same project:

1. **cold**: the claim and extraction caches emptied, the clean chapter;
2. **warm**: 15% of the claims replaced by their corrupted twin (chosen with a
   fixed seed), the caches kept;
3. **no-cache**: the same edited chapter under the `no-cache` profile, the
   control for Q5.

Each audit is measured per claim, around the per-claim workflow, the call the
`citeguard.claim` span covers: the seconds from `cache_router` to
`result_emitter` and the tokens its model calls reported. This module chooses
the edit, runs the three audits through an `Audit` function and computes what
EVALUATION.md reports: latency p50 and p95, tokens, cache hit rate, warm token
savings and cache consistency. The live audits are in `memory.runner`.
"""

import hashlib
import math
import random
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from typing import Final

from citeguard_contracts import AblationProfile
from pydantic import BaseModel, ConfigDict

from citeguard_bench.dev.chapter import apply_errors
from citeguard_bench.dev.records import SeededError

FRACTION: Final = 0.15
COLD, WARM, CONTROL = "cold", "warm", "no-cache"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ClaimMeasurement(_Model):
    """One claim of one audit."""

    line_start: int
    line_end: int
    cite_key: str
    fingerprint: str
    status: str
    cache_hit: bool
    ungrounded: bool
    seconds: float
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class RunMeasurement(_Model):
    """One audit: the chapter's wall-clock time (extraction included) and its claims."""

    label: str
    profile: AblationProfile
    chapter_sha256: str
    seconds: float
    extraction_seconds: float
    claims: list[ClaimMeasurement]


class RunSummary(_Model):
    label: str
    profile: AblationProfile
    claims: int
    cache_hits: int
    hit_rate: float | None
    latency_p50: float | None
    latency_p95: float | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    seconds: float
    statuses: dict[str, int]


class Comparison(_Model):
    """The warm run against the cold run of the same repetition."""

    expected_hits: int
    """Cold claims on lines the edit left unchanged, less the ungrounded ones
    (never cached): what the cache can serve."""
    warm_hits: int
    warm_token_savings: float | None
    """`1 − warm_tokens / cold_tokens` (LangFuse score `warm_cache_token_savings_pct`)."""
    control_token_savings: float | None
    """The same for the `no-cache` run, which should be near zero."""
    cache_consistency: float | None
    """Share of the warm run's cache hits whose verdict equals the cold run's."""
    inconsistent: list[str]
    """Fingerprints of the cache hits whose verdict changed (must be empty)."""


class Repetition(_Model):
    repetition: int
    edits: list[str]
    edited_lines: list[int]
    runs: list[RunMeasurement]
    summaries: list[RunSummary]
    comparison: Comparison


# Audits `text` (the whole chapter) under `profile`; `label` names the run.
Audit = Callable[[str, AblationProfile, str], Awaitable[RunMeasurement]]
# Empties the project's claim and extraction caches before a cold run.
Reset = Callable[[], Awaitable[None]]


def percentile(values: Sequence[float], q: float) -> float | None:
    """The q-th percentile (0 to 100) by linear interpolation between the closest
    ranks, as numpy's default; None without values."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * min(max(q, 0.0), 100.0) / 100
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def summarise(run: RunMeasurement) -> RunSummary:
    seconds = [claim.seconds for claim in run.claims]
    hits = sum(claim.cache_hit for claim in run.claims)
    p50, p95 = percentile(seconds, 50), percentile(seconds, 95)
    return RunSummary(
        label=run.label,
        profile=run.profile,
        claims=len(run.claims),
        cache_hits=hits,
        hit_rate=round(hits / len(run.claims), 4) if run.claims else None,
        latency_p50=round(p50, 3) if p50 is not None else None,
        latency_p95=round(p95, 3) if p95 is not None else None,
        prompt_tokens=sum(claim.prompt_tokens for claim in run.claims),
        completion_tokens=sum(claim.completion_tokens for claim in run.claims),
        total_tokens=sum(claim.total_tokens for claim in run.claims),
        seconds=round(run.seconds, 3),
        statuses=dict(sorted(Counter(claim.status for claim in run.claims).items())),
    )


def edit_count(claims: int, fraction: float = FRACTION) -> int:
    """How many claims the edit replaces: 15% of the cold run's claims, at least one."""
    return max(1, round(fraction * claims))


def choose_edits(
    errors: Sequence[SeededError], claims: int, fraction: float = FRACTION, seed: int = 0
) -> list[SeededError]:
    """The corrupted twins that replace `fraction` of the claims, drawn with `seed`
    from all of them in ID order, so the same files and seed give the same edit."""
    wanted = edit_count(claims, fraction)
    if wanted > len(errors):
        raise ValueError(
            f"the edit needs {wanted} corrupted claims ({fraction:.0%} of {claims}), "
            f"only {len(errors)} are available"
        )
    pool = sorted(errors, key=lambda error: error.error_id)
    chosen = random.Random(seed).sample(pool, wanted)
    return sorted(chosen, key=lambda error: error.error_id)


def apply_edits(text: str, edits: Sequence[SeededError]) -> tuple[str, list[int]]:
    """The edited chapter and the lines the edit changed."""
    edited, placed = apply_errors(text, list(edits))
    return edited, sorted(line.line for line in placed)


def _total(run: RunMeasurement) -> int:
    return sum(claim.total_tokens for claim in run.claims)


def _savings(run: RunMeasurement, cold: RunMeasurement) -> float | None:
    base = _total(cold)
    return round(1 - _total(run) / base, 4) if base else None


def compare(
    cold: RunMeasurement, warm: RunMeasurement, control: RunMeasurement, edited_lines: list[int]
) -> Comparison:
    changed = set(edited_lines)
    expected = sum(
        1
        for claim in cold.claims
        if not claim.ungrounded
        and not changed.intersection(range(claim.line_start, claim.line_end + 1))
    )
    cold_status = {claim.fingerprint: claim.status for claim in cold.claims}
    hits = [claim for claim in warm.claims if claim.cache_hit]
    inconsistent = sorted(
        claim.fingerprint for claim in hits if cold_status.get(claim.fingerprint) != claim.status
    )
    consistency = round(1 - len(inconsistent) / len(hits), 4) if hits else None
    return Comparison(
        expected_hits=expected,
        warm_hits=len(hits),
        warm_token_savings=_savings(warm, cold),
        control_token_savings=_savings(control, cold),
        cache_consistency=consistency,
        inconsistent=inconsistent,
    )


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def run_protocol(
    audit: Audit,
    reset: Reset,
    clean: str,
    errors: Sequence[SeededError],
    *,
    fraction: float = FRACTION,
    seed: int = 0,
    repetitions: int = 1,
) -> list[Repetition]:
    """`repetitions` times: empty the caches, audit the clean chapter cold, edit
    it, audit it warm and under `no-cache`. Every repetition makes the same edit,
    so they differ only in what the models and the machine do."""
    if repetitions < 1:
        raise ValueError("repetitions must be at least 1")
    results: list[Repetition] = []
    for repetition in range(1, repetitions + 1):
        await reset()
        cold = await audit(clean, AblationProfile.FULL, COLD)
        edits = choose_edits(errors, len(cold.claims), fraction, seed)
        edited, lines = apply_edits(clean, edits)
        warm = await audit(edited, AblationProfile.FULL, WARM)
        control = await audit(edited, AblationProfile.NO_CACHE, CONTROL)
        runs = [cold, warm, control]
        results.append(
            Repetition(
                repetition=repetition,
                edits=[error.error_id for error in edits],
                edited_lines=lines,
                runs=runs,
                summaries=[summarise(run) for run in runs],
                comparison=compare(cold, warm, control, lines),
            )
        )
    return results


def _cell(value: float | int | None, suffix: str = "") -> str:
    if value is None:
        return "–"
    return f"{value}{suffix}"


def markdown_table(repetitions: Sequence[Repetition]) -> str:
    """The memory table (EVALUATION.md, "Reporting", item 4), one block per repetition."""
    lines = [
        "| Rep. | Run | Claims | Cache hits | p50 (s) | p95 (s) | Tokens | Chapter (s) |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    notes: list[str] = []
    for rep in repetitions:
        for summary in rep.summaries:
            lines.append(
                f"| {rep.repetition} | {summary.label} | {summary.claims} | {summary.cache_hits} | "
                f"{_cell(summary.latency_p50)} | {_cell(summary.latency_p95)} | "
                f"{summary.total_tokens} | {summary.seconds} |"
            )
        c = rep.comparison
        notes.append(
            f"- Repetition {rep.repetition}: edit {', '.join(rep.edits)} on lines "
            f"{', '.join(map(str, rep.edited_lines))}; warm hits {c.warm_hits} of "
            f"{c.expected_hits} expected; warm token savings {_percent(c.warm_token_savings)}, "
            f"no-cache {_percent(c.control_token_savings)}; cache consistency "
            f"{_percent(c.cache_consistency)}."
        )
    return "\n".join(lines + [""] + notes) + "\n"


def _percent(value: float | None) -> str:
    return "–" if value is None else f"{value * 100:.1f}%"
