"""Short-term memory: ADK sessions in PostgreSQL (TDD §6.4, W3-06).

The audit worker and the one-claim command keep every ADK session in the
`adk_sessions` schema of the application database. ADK's
`DatabaseSessionService` has no schema option, so its engine connects with
`search_path = adk_sessions` and creates its tables there on first use
(`prepare_tables`); migration `0001` creates the schema, and Alembic only
inspects `public`, so the tables never show up as drift.

What is stored, per claim and run: one session whose ID is the claim's (the
`claim_audits` row of the run), its state (the `ClaimTask`, the verdict, the
patch, the `ClaimResult` and the bookkeeping of TDD §3.4), and its events.
`temp:` state is never stored (ADK drops it from each event before writing),
and `quote_verifier` clears it once the claim leaves the judge loop.

The events would still carry the text the agents read, because ADK stores
each event whole: the MCP tool results (paper chunks, page windows, graph
context, abstracts, the chapter's sentences) and the `JudgeRequest` that
hands the judge its evidence. `EvidenceRedactingSessionService` stores a
redacted copy of such events instead, while the session in memory keeps the
original for the rest of the invocation, so the agents still see their tool
results and the judge its evidence. The stored events keep who did what: the
authors, the tool calls with their arguments, the model answers, node
outputs and routes.
"""

import json
from typing import Any, Final, override

from google.adk.events.event import Event
from google.adk.sessions.database_session_service import DatabaseSessionService
from google.adk.sessions.session import Session
from google.genai import types

ADK_SESSION_SCHEMA: Final = "adk_sessions"
REDACTED: Final = "kept out of adk_sessions (TDD 6.4)"
# The fields of a JudgeRequest (app.pipeline.state) that identify one.
_JUDGE_REQUEST_FIELDS: Final = frozenset({"claim_id", "cite_key", "claim_text", "evidence"})


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _redact_judge_requests(value: Any) -> tuple[Any, bool]:
    """Replaces the evidence of every JudgeRequest-shaped mapping inside `value`."""
    if isinstance(value, dict):
        changed = False
        result: dict[Any, Any] = {}
        for key, item in value.items():
            new, did = _redact_judge_requests(item)
            result[key] = new
            changed = changed or did
        if _JUDGE_REQUEST_FIELDS <= result.keys() and result["evidence"] != REDACTED:
            result["evidence"] = REDACTED
            changed = True
        return (result, True) if changed else (value, False)
    if isinstance(value, list):
        pairs = [_redact_judge_requests(item) for item in value]
        if any(did for _, did in pairs):
            return [new for new, _ in pairs], True
        return value, False
    return value, False


def _redact_text(text: str) -> str | None:
    """The text of a part, if it is a JudgeRequest as JSON, with its evidence redacted."""
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    redacted, changed = _redact_judge_requests(parsed)
    return json.dumps(redacted, ensure_ascii=False) if changed else None


def _redact_part(part: types.Part) -> types.Part | None:
    if part.function_response is not None:
        response = part.function_response.response
        if response is None or response.get("redacted") == REDACTED:
            return None
        function_response = part.function_response.model_copy(
            update={"response": {"redacted": REDACTED, "chars": _size(response)}}
        )
        return part.model_copy(update={"function_response": function_response})
    if part.text:
        text = _redact_text(part.text)
        if text is not None:
            return part.model_copy(update={"text": text})
    return None


def redact_event(event: Event) -> Event:
    """What is stored for `event`: the event itself when it carries no
    retrieved text, otherwise a copy without it. `event` is not changed."""
    update: dict[str, Any] = {}
    if event.content is not None and event.content.parts:
        parts = [_redact_part(part) for part in event.content.parts]
        if any(part is not None for part in parts):
            new_parts = [
                new if new is not None else old
                for new, old in zip(parts, event.content.parts, strict=True)
            ]
            update["content"] = event.content.model_copy(update={"parts": new_parts})
    output, changed = _redact_judge_requests(event.output)
    if changed:
        update["output"] = output
    if not update:
        return event
    # The actions are copied, so trimming the copy's temp: state leaves the
    # original's untouched until append_event hands it back.
    update["actions"] = event.actions.model_copy(deep=True)
    return event.model_copy(update=update)


class EvidenceRedactingSessionService(DatabaseSessionService):
    """`DatabaseSessionService` that stores events without the retrieved text
    (see the module docstring) and keeps the full event in memory."""

    @override
    async def append_event(self, session: Session, event: Event) -> Event:
        stored = redact_event(event)
        if stored is event:
            return await super().append_event(session, event)
        await super().append_event(session, stored)
        # The stored copy had its temp: state applied to the session and then
        # trimmed; the original gets the same trimmed delta, and takes the
        # copy's place in memory so later model calls see the full text.
        event.actions.state_delta = stored.actions.state_delta
        session.events[-1] = event
        return event


def adk_session_service(database_url: str) -> EvidenceRedactingSessionService:
    """The session service of the audit worker and the one-claim command, on
    the application database (`DATABASE_URL`, an asyncpg URL) in the
    `adk_sessions` schema."""
    return EvidenceRedactingSessionService(
        database_url,
        connect_args={"server_settings": {"search_path": ADK_SESSION_SCHEMA}},
    )
