"""The per-claim workflow of the `mono` profile (EVALUATION.md, Q2; W3-09).

    mono_start → mono_auditor → mono_finisher → result_emitter

`mono_start` resets the claim's state as `cache_router` does and hands the
`ClaimTask` to the single agent (app.agents.mono_auditor). `mono_finisher`
takes the agent's answer as it is: it checks the schema and the grounding rule
(`validate_verdict`), but not whether the quote occurs in the evidence, and it
does not retry. An answer that is no valid verdict counts as one schema
failure and becomes an ungrounded `NOT_FOUND`, as retries exhausted do in
`full`. A verdict other than `SUPPORTED` gets the diff and the first candidate
papers the agent's tools returned as its patch. `result_emitter` is the one of
`full`.

`mono` never reads or writes the claim cache: the cache key does not contain
the profile, so a verdict of the control would otherwise be served to `full`.
"""

from typing import Any, Final

from citeguard_contracts import (
    CandidateCitation,
    ClaimVerificationVerdict,
    EntailmentStatus,
    RevisionPatch,
    UnifiedDiff,
)
from citeguard_contracts.patches import MAX_RECOMMENDED
from google.adk.agents.context import Context
from google.adk.workflow import START, BaseNode, FunctionNode, Workflow

from app.pipeline.nodes import DeterministicNodes, read_task
from app.pipeline.state import (
    CACHE_HIT_FLAG,
    FINGERPRINT,
    MONO_OUTPUT,
    MONO_TOOL_CALLS,
    PATCH,
    PATCH_CANDIDATES,
    PATCH_DIFF,
    QUOTE_RETRIES,
    SCHEMA_FAILURES,
    TEMP_KEYS,
    UNGROUNDED_FLAG,
    UNGROUNDED_REASON,
    VERDICT,
    ClaimTask,
)
from app.pipeline.verification import validate_verdict

WORKFLOW_NAME: Final = "citeguard_mono_pipeline"
MONO_KEYS: Final = (MONO_OUTPUT, MONO_TOOL_CALLS, PATCH_DIFF, PATCH_CANDIDATES)


def invalid_verdict(task: ClaimTask) -> ClaimVerificationVerdict:
    """What an answer that is no valid verdict is reported as: `NOT_FOUND` with
    confidence 0, for manual review."""
    return ClaimVerificationVerdict(
        claim_id=str(task.claim_id),
        cite_key=task.cite_key,
        status=EntailmentStatus.NOT_FOUND,
        reasoning="The single agent's answer was not a valid verdict; "
        "the claim needs manual review.",
        confidence=0.0,
    )


def mono_patch(task: ClaimTask, state: Any) -> RevisionPatch | None:
    """The diff and the first candidates the agent's tools returned, or None."""
    raw = state.get(PATCH_DIFF)
    diff = UnifiedDiff.model_validate(raw) if raw else None
    candidates = [CandidateCitation.model_validate(c) for c in state.get(PATCH_CANDIDATES) or []][
        :MAX_RECOMMENDED
    ]
    if diff is None and not candidates:
        return None
    return RevisionPatch(
        file_path=diff.file_path if diff else task.file_path,
        line_start=task.claim.line_start,
        line_end=task.claim.line_end,
        unified_diff=diff.diff if diff else None,
        candidate_citations=candidates,
    )


async def mono_start(ctx: Context, node_input: Any) -> Any:
    task = read_task(ctx.state)
    ctx.state.update(
        {
            FINGERPRINT: task.fingerprint(),
            VERDICT: None,
            PATCH: None,
            CACHE_HIT_FLAG: False,
            UNGROUNDED_FLAG: False,
            UNGROUNDED_REASON: None,
            QUOTE_RETRIES: 0,
            SCHEMA_FAILURES: 0,
        }
    )
    return task.model_dump(mode="json")


async def mono_finisher(ctx: Context, node_input: Any) -> Any:
    task = read_task(ctx.state)
    answer = node_input if node_input not in (None, "") else ctx.state.get(MONO_OUTPUT)
    check = validate_verdict(answer, task)
    if check.verdict is None:
        payload = invalid_verdict(task).model_dump(mode="json")
        ctx.state.update(
            {
                VERDICT: payload,
                SCHEMA_FAILURES: 1 if check.schema_failure else 0,
                UNGROUNDED_FLAG: True,
                UNGROUNDED_REASON: check.problem,
            }
        )
    else:
        payload = check.verdict.model_dump(mode="json")
        ctx.state[VERDICT] = payload
        if check.verdict.status != EntailmentStatus.SUPPORTED:
            patch = mono_patch(task, ctx.state)
            ctx.state[PATCH] = patch.model_dump(mode="json") if patch else None
    for key in (*TEMP_KEYS, *MONO_KEYS):
        ctx.state[key] = None
    return payload


def build_mono_workflow(
    nodes: DeterministicNodes, *, mono_auditor: BaseNode, name: str = WORKFLOW_NAME
) -> Workflow:
    """The graph above; of `nodes` only `result_emitter` is used."""
    return Workflow(
        name=name,
        edges=[
            (
                START,
                FunctionNode(func=mono_start, name="mono_start"),
                mono_auditor,
                FunctionNode(func=mono_finisher, name="mono_finisher"),
                nodes.result_emitter,
            ),
        ],
    )
