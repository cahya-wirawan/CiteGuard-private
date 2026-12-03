"""The deterministic nodes of the per-claim workflow (TDD §3.1, §3.2).

`build_deterministic_nodes` returns the five `FunctionNode`s, bound to a claim
cache and an optional result callback (the audit worker persists and publishes
each `ClaimResult` through it). Each node reads the `ClaimTask` from the session
state and the run's ablation switches from its profile:

* `cache_router` computes the fingerprint and routes `CACHE_HIT` with the
  cached verdict, or `CACHE_MISS` with the task for `evidence_retriever`.
  `no-cache`: never looks up.
* `evidence_sanitizer` cleans and wraps the retrieved chunks and hands the
  judge a `JudgeRequest`. `unsanitized`: passes the text through unchanged.
* `quote_verifier` checks the judge's verdict (its output, or the answer it
  left under `JUDGE_OUTPUT`) and routes `VERIFIED_OK`
  (`SUPPORTED`), `NEEDS_PATCH` (any other status), `RETRY_JUDGE` (at most
  `MAX_QUOTE_RETRIES` times) or `UNGROUNDED`. It clears the `temp:` evidence
  once the claim leaves the judge loop.
* `cache_writer` stores the verdict and any patch. It never stores an
  ungrounded verdict. A claim whose paper is not indexed is stored under the
  empty document hash (`ClaimTask.fingerprint`). `no-cache`: never stores.
* `result_emitter` assembles the `ClaimResult` from the state, keeps it under
  `RESULT` and hands it to the callback.
"""

from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from citeguard_contracts import ChunkHit, ClaimVerificationVerdict, EntailmentStatus, switches
from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions
from google.adk.sessions.state import State
from google.adk.workflow import FunctionNode

from app.pipeline.cache import ClaimCache
from app.pipeline.sanitizer import sanitize_evidence
from app.pipeline.state import (
    CACHE_HIT,
    CACHE_HIT_FLAG,
    CACHE_MISS,
    EVIDENCE,
    FINGERPRINT,
    GRAPH_CONTEXT,
    JUDGE_OUTPUT,
    MAX_QUOTE_RETRIES,
    NEEDS_PATCH,
    PATCH,
    QUOTE_RETRIES,
    RESULT,
    RETRIEVED_CHUNKS,
    RETRY_JUDGE,
    SANITIZED_CHUNKS,
    SCHEMA_FAILURES,
    TASK,
    TEMP_KEYS,
    UNGROUNDED,
    UNGROUNDED_FLAG,
    UNGROUNDED_REASON,
    VERDICT,
    VERIFIED_OK,
    CachedResult,
    ClaimResult,
    ClaimTask,
    JudgeRequest,
    SanitizedChunk,
)
from app.pipeline.verification import ungrounded_verdict, verify_verdict

ResultSink = Callable[[ClaimResult], Awaitable[None]]


@dataclass(frozen=True)
class DeterministicNodes:
    cache_router: FunctionNode
    evidence_sanitizer: FunctionNode
    quote_verifier: FunctionNode
    cache_writer: FunctionNode
    result_emitter: FunctionNode


def _routed(output: Any, route: str) -> Event:
    return Event(output=output, actions=EventActions(route=route))


def read_task(state: State) -> ClaimTask:
    payload = state.get(TASK)
    if payload is None:
        raise KeyError(f"the session state has no {TASK!r}; start the claim with initial_state()")
    return ClaimTask.model_validate(payload)


def _judge_request(task: ClaimTask, evidence: str, attempt: int, feedback: str | None) -> Any:
    request = JudgeRequest(
        claim_id=task.claim_id,
        cite_key=task.cite_key,
        claim_text=task.claim.claim_text,
        evidence=evidence,
        attempt=attempt,
        feedback=feedback,
    )
    return request.model_dump(mode="json")


def _clear_evidence(state: State) -> None:
    for key in TEMP_KEYS:
        state[key] = None


def build_deterministic_nodes(
    cache: ClaimCache, on_result: ResultSink | None = None
) -> DeterministicNodes:
    async def cache_router(ctx: Context, node_input: Any) -> AsyncGenerator[Event, None]:
        task = read_task(ctx.state)
        fingerprint = task.fingerprint()
        ctx.state.update(
            {
                FINGERPRINT: fingerprint,
                VERDICT: None,
                PATCH: None,
                CACHE_HIT_FLAG: False,
                UNGROUNDED_FLAG: False,
                UNGROUNDED_REASON: None,
                QUOTE_RETRIES: 0,
                SCHEMA_FAILURES: 0,
            }
        )
        cached = None
        if fingerprint is not None and switches(task.ablation_profile).claim_cache:
            cached = await cache.lookup(task.project_id, fingerprint)
        if cached is None:
            yield _routed(task.model_dump(mode="json"), CACHE_MISS)
            return
        verdict = cached.verdict.model_copy(update={"claim_id": str(task.claim_id)})
        payload = verdict.model_dump(mode="json")
        ctx.state.update({VERDICT: payload, PATCH: cached.patch, CACHE_HIT_FLAG: True})
        yield _routed(payload, CACHE_HIT)

    async def evidence_sanitizer(ctx: Context, node_input: Any) -> Any:
        task = read_task(ctx.state)
        hits = [ChunkHit.model_validate(hit) for hit in ctx.state.get(RETRIEVED_CHUNKS) or []]
        graph = [str(text) for text in ctx.state.get(GRAPH_CONTEXT) or []]
        evidence = sanitize_evidence(
            hits, graph, enabled=switches(task.ablation_profile).sanitize_evidence
        )
        ctx.state[SANITIZED_CHUNKS] = [chunk.model_dump(mode="json") for chunk in evidence.chunks]
        ctx.state[EVIDENCE] = evidence.rendered
        return _judge_request(task, evidence.rendered, attempt=0, feedback=None)

    async def quote_verifier(ctx: Context, node_input: Any) -> AsyncGenerator[Event, None]:
        task = read_task(ctx.state)
        chunks = [SanitizedChunk.model_validate(c) for c in ctx.state.get(SANITIZED_CHUNKS) or []]
        # An answer the judge could not give as its output (app.pipeline.state).
        answer = node_input if node_input is not None else ctx.state.get(JUDGE_OUTPUT)
        ctx.state[JUDGE_OUTPUT] = None
        check = verify_verdict(answer, task, chunks)
        if check.verdict is not None:
            payload = check.verdict.model_dump(mode="json")
            ctx.state[VERDICT] = payload
            _clear_evidence(ctx.state)
            supported = check.verdict.status == EntailmentStatus.SUPPORTED
            yield _routed(payload, VERIFIED_OK if supported else NEEDS_PATCH)
            return
        if check.schema_failure:
            ctx.state[SCHEMA_FAILURES] = int(ctx.state.get(SCHEMA_FAILURES) or 0) + 1
        retries = int(ctx.state.get(QUOTE_RETRIES) or 0)
        if retries < MAX_QUOTE_RETRIES:
            ctx.state[QUOTE_RETRIES] = retries + 1
            evidence = str(ctx.state.get(EVIDENCE) or "")
            request = _judge_request(task, evidence, attempt=retries + 1, feedback=check.problem)
            yield _routed(request, RETRY_JUDGE)
            return
        payload = ungrounded_verdict(task).model_dump(mode="json")
        ctx.state.update(
            {VERDICT: payload, UNGROUNDED_FLAG: True, UNGROUNDED_REASON: check.problem}
        )
        _clear_evidence(ctx.state)
        yield _routed(payload, UNGROUNDED)

    async def cache_writer(ctx: Context, node_input: Any) -> Any:
        task = read_task(ctx.state)
        fingerprint = ctx.state.get(FINGERPRINT)
        if (
            fingerprint is not None
            and not ctx.state.get(UNGROUNDED_FLAG)
            and switches(task.ablation_profile).claim_cache
        ):
            verdict = ClaimVerificationVerdict.model_validate(ctx.state.get(VERDICT))
            entry = CachedResult(verdict=verdict, patch=ctx.state.get(PATCH))
            await cache.store(task.project_id, fingerprint, task.doc_sha256 or "", entry)
        return node_input

    async def result_emitter(ctx: Context, node_input: Any) -> Any:
        task = read_task(ctx.state)
        result = ClaimResult(
            claim_id=task.claim_id,
            cite_key=task.cite_key,
            claim_fingerprint=ctx.state.get(FINGERPRINT),
            verdict=ClaimVerificationVerdict.model_validate(ctx.state.get(VERDICT)),
            cache_hit=bool(ctx.state.get(CACHE_HIT_FLAG)),
            ungrounded=bool(ctx.state.get(UNGROUNDED_FLAG)),
            ungrounded_reason=ctx.state.get(UNGROUNDED_REASON),
            quote_retry_count=int(ctx.state.get(QUOTE_RETRIES) or 0),
            schema_failure_count=int(ctx.state.get(SCHEMA_FAILURES) or 0),
            patch=ctx.state.get(PATCH),
        )
        payload = result.model_dump(mode="json")
        ctx.state[RESULT] = payload
        if on_result is not None:
            await on_result(result)
        return payload

    return DeterministicNodes(
        cache_router=FunctionNode(func=cache_router, name="cache_router"),
        evidence_sanitizer=FunctionNode(func=evidence_sanitizer, name="evidence_sanitizer"),
        quote_verifier=FunctionNode(func=quote_verifier, name="quote_verifier"),
        cache_writer=FunctionNode(func=cache_writer, name="cache_writer"),
        result_emitter=FunctionNode(func=result_emitter, name="result_emitter"),
    )
