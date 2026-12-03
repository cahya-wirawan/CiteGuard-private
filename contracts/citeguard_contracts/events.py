"""Audit progress events, published on `citeguard.events` with routing key
`audit.{run_id}.progress` (TDD §7.2) and relayed to the browser over SSE.

Every event carries the run and a sequence number that increases by one per
event of that run, so a subscriber that connects late can replay the earlier
events and drop duplicates (W3-01). `type` is the discriminator:

    event = parse_progress_event(body)      # bytes or str from the queue
    body = event.model_dump_json()
"""

import uuid
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter

from citeguard_contracts.verdict import EntailmentStatus


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: uuid.UUID
    seq: int = Field(..., ge=0, description="0, 1, 2, … within one run")
    emitted_at: AwareDatetime


class ClaimExtracted(_Event):
    type: Literal["CLAIM_EXTRACTED"] = "CLAIM_EXTRACTED"
    claim_id: uuid.UUID
    file_path: str
    line_start: int = Field(..., ge=1)
    line_end: int = Field(..., ge=1)
    cite_key: str


class CacheHit(_Event):
    type: Literal["CACHE_HIT"] = "CACHE_HIT"
    claim_id: uuid.UUID


class VerdictReady(_Event):
    type: Literal["VERDICT_READY"] = "VERDICT_READY"
    claim_id: uuid.UUID
    status: EntailmentStatus
    confidence: float = Field(..., ge=0.0, le=1.0)
    cache_hit: bool = False
    ungrounded: bool = Field(
        default=False, description="Quote retries exhausted; reported for manual review"
    )
    suppressed: bool = Field(
        default=False,
        description="A finding the author asked to remember as an exception (W3-05): "
        "shown as remembered, its patch stored as dismissed, no PATCH_READY",
    )


# The nodes of the per-claim workflow that report a finished step (TDD §3.1),
# by their node names. `result_emitter`, always the last, is left out: its
# result is the VERDICT_READY that follows.
PipelineStep = Literal[
    "cache_router",
    "evidence_retriever",
    "evidence_sanitizer",
    "faithfulness_judge",
    "quote_verifier",
    "revision_patcher",
    "cache_writer",
]


class AgentStep(_Event):
    """One node of a claim's workflow finished (W3-03): the telemetry drawer's
    agent transitions. A judge retried after a failed quote check appears again
    after `quote_verifier`. `tokens` counts the step's model calls as the model
    reported them (0 for a deterministic node or when no usage was reported)."""

    type: Literal["AGENT_STEP"] = "AGENT_STEP"
    claim_id: uuid.UUID
    agent: PipelineStep
    tokens: int = Field(default=0, ge=0)


class PatchReady(_Event):
    type: Literal["PATCH_READY"] = "PATCH_READY"
    claim_id: uuid.UUID
    patch_id: uuid.UUID


class RunCompleted(_Event):
    type: Literal["RUN_COMPLETED"] = "RUN_COMPLETED"
    claims_total: int = Field(..., ge=0)
    cache_hits: int = Field(..., ge=0)


class RunFailed(_Event):
    type: Literal["RUN_FAILED"] = "RUN_FAILED"
    error: str = Field(..., description="Short, safe to show; details stay in the logs")


ProgressEvent = Annotated[
    ClaimExtracted | AgentStep | CacheHit | VerdictReady | PatchReady | RunCompleted | RunFailed,
    Field(discriminator="type"),
]

_adapter: TypeAdapter[ProgressEvent] = TypeAdapter(ProgressEvent)


def parse_progress_event(data: str | bytes) -> ProgressEvent:
    """Parse one event from JSON. Raises pydantic.ValidationError."""
    return _adapter.validate_json(data)


def progress_event_from_dict(data: Mapping[str, Any]) -> ProgressEvent:
    """Parse one event from its JSON-mode dict, as stored in `audit_events.payload`."""
    return _adapter.validate_python(data)


def is_terminal(event: ProgressEvent) -> bool:
    """True for the last event of a run, after which a subscriber can stop."""
    return isinstance(event, RunCompleted | RunFailed)
