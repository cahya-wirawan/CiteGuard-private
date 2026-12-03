"""Progress events (TDD §7.2) as they travel through RabbitMQ and SSE."""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from citeguard_contracts import (
    AgentStep,
    CacheHit,
    ClaimExtracted,
    PatchReady,
    ProgressEvent,
    RunCompleted,
    RunFailed,
    VerdictReady,
    is_terminal,
    parse_progress_event,
)
from pydantic import ValidationError

RUN = uuid.uuid4()
CLAIM = uuid.uuid4()
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
BASE: dict[str, Any] = {"run_id": RUN, "emitted_at": NOW}

EVENTS: list[ProgressEvent] = [
    ClaimExtracted(
        **BASE, seq=0, claim_id=CLAIM, file_path="ch.tex", line_start=3, line_end=3, cite_key="k"
    ),
    AgentStep(**BASE, seq=1, claim_id=CLAIM, agent="faithfulness_judge", tokens=1234),
    CacheHit(**BASE, seq=1, claim_id=CLAIM),
    VerdictReady(**BASE, seq=2, claim_id=CLAIM, status="CONTRADICTED", confidence=0.9),  # type: ignore[arg-type]
    PatchReady(**BASE, seq=3, claim_id=CLAIM, patch_id=uuid.uuid4()),
    RunCompleted(**BASE, seq=4, claims_total=1, cache_hits=1),
    RunFailed(**BASE, seq=4, error="worker crashed"),
]


def test_every_event_type_is_covered() -> None:
    assert {e.type for e in EVENTS} == {
        "CLAIM_EXTRACTED",
        "AGENT_STEP",
        "CACHE_HIT",
        "VERDICT_READY",
        "PATCH_READY",
        "RUN_COMPLETED",
        "RUN_FAILED",
    }


@pytest.mark.parametrize("event", EVENTS, ids=lambda e: e.type)
def test_events_round_trip_through_json_to_the_right_class(event: ProgressEvent) -> None:
    parsed = parse_progress_event(event.model_dump_json().encode())
    assert type(parsed) is type(event)
    assert parsed == event


def test_only_run_completed_and_run_failed_end_a_run() -> None:
    assert [is_terminal(e) for e in EVENTS] == [False, False, False, False, False, True, True]


def body(**fields: Any) -> str:
    return json.dumps(
        {"run_id": str(RUN), "seq": 0, "emitted_at": "2026-12-02T12:00:00Z", **fields}
    )


@pytest.mark.parametrize(
    "raw",
    [
        body(type="RUN_STARTED"),
        body(type="CACHE_HIT", claim_id=str(CLAIM), emitted_at="2026-12-02T12:00:00"),
        body(type="CACHE_HIT", claim_id=str(CLAIM), seq=-1),
        body(claim_id=str(CLAIM)),
        "not json",
        body(type="AGENT_STEP", claim_id=str(CLAIM), agent="result_emitter"),
        body(type="AGENT_STEP", claim_id=str(CLAIM), agent="quote_verifier", tokens=-1),
    ],
    ids=[
        "unknown-type",
        "naive-time",
        "negative-seq",
        "no-type",
        "not-json",
        "unknown-agent",
        "negative-tokens",
    ],
)
def test_invalid_events_are_rejected(raw: str) -> None:
    with pytest.raises(ValidationError):
        parse_progress_event(raw)


def test_an_agent_step_counts_no_tokens_by_default() -> None:
    step = parse_progress_event(body(type="AGENT_STEP", claim_id=str(CLAIM), agent="cache_router"))
    assert isinstance(step, AgentStep) and step.tokens == 0


def test_events_are_immutable() -> None:
    event = EVENTS[2]
    with pytest.raises(ValidationError):
        event.seq = 99
