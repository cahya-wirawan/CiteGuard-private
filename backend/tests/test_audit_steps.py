"""A claim's finished workflow steps (`app.audit.steps`, W3-03), from ADK events."""

import pytest
from app.audit.steps import StepTracker, listening_to_steps
from google.adk.events.event import Event, NodeInfo
from google.genai import types

WORKFLOW = "citeguard_claim_pipeline"


def event(node: str, tokens: int | None = None, author: str = WORKFLOW) -> Event:
    usage = (
        types.GenerateContentResponseUsageMetadata(total_token_count=tokens)
        if tokens is not None
        else None
    )
    return Event(
        author=author,
        node_info=NodeInfo(path=f"{WORKFLOW}@1/{node}"),
        usage_metadata=usage,
    )


class Steps:
    def __init__(self) -> None:
        self.seen: list[tuple[str, int]] = []

    async def __call__(self, agent: str, tokens: int) -> None:
        self.seen.append((agent, tokens))


async def track(events: list[Event], listener: Steps) -> None:
    tracker = StepTracker(listener)
    for e in events:
        await tracker.observe(e)
    await tracker.finish()


async def test_each_node_run_is_one_step_with_its_tokens() -> None:
    steps = Steps()
    await track(
        [
            event("cache_router@1"),
            event("evidence_retriever@1", 120, author="evidence_retriever"),
            event("evidence_retriever@1", 80, author="evidence_retriever"),
            event("evidence_sanitizer@1"),
            event("faithfulness_judge@1", 900, author="faithfulness_judge"),
            event("quote_verifier@1"),
            # The quote check failed: the judge runs again.
            event("faithfulness_judge@2", 950, author="faithfulness_judge"),
            event("quote_verifier@2"),
            event("cache_writer@1"),
            event("result_emitter@1"),
        ],
        steps,
    )
    assert steps.seen == [
        ("cache_router", 0),
        ("evidence_retriever", 200),
        ("evidence_sanitizer", 0),
        ("faithfulness_judge", 900),
        ("quote_verifier", 0),
        ("faithfulness_judge", 950),
        ("quote_verifier", 0),
        ("cache_writer", 0),
    ]


async def test_nodes_outside_the_reported_steps_are_left_out() -> None:
    steps = Steps()
    await track([event("cache_router@1"), event("something_else@1"), event("result_emitter@1")],
                steps)  # fmt: skip
    assert steps.seen == [("cache_router", 0)]


async def test_the_listener_comes_from_the_context() -> None:
    steps = Steps()
    with listening_to_steps(steps):
        tracker = StepTracker()
    await tracker.observe(event("cache_router@1"))
    await tracker.finish()
    assert steps.seen == [("cache_router", 0)]
    # Outside the block there is no listener, and nothing is reported.
    silent = StepTracker()
    await silent.observe(event("cache_router@1"))
    await silent.finish()
    assert steps.seen == [("cache_router", 0)]


async def test_a_failing_listener_does_not_fail_the_claim(caplog: pytest.LogCaptureFixture) -> None:
    async def broken(agent: str, tokens: int) -> None:
        raise RuntimeError("database gone")

    tracker = StepTracker(broken)
    await tracker.observe(event("cache_router@1"))
    await tracker.observe(event("result_emitter@1"))
    await tracker.finish()
    assert "reporting the step cache_router failed" in caplog.text
