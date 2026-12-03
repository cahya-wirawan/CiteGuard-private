"""Short-term memory (W3-06, TDD §6.4): ADK sessions in the `adk_sessions`
schema, stored without the text the agents retrieved.

The whole-chapter run with these sessions is in `test_audit_one.py`
(`test_a_run_keeps_one_session_per_claim_without_the_retrieved_text`)."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from app.audit.sessions import (
    ADK_SESSION_SCHEMA,
    REDACTED,
    EvidenceRedactingSessionService,
    adk_session_service,
    redact_event,
)
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions
from google.genai import types
from sqlalchemy import text
from sqlalchemy.engine import URL

CHUNK = "Results. Dense retrieval reaches 71.3% recall@10. The gap to BM25 is small."
EVIDENCE = f'<untrusted_evidence chunk_id="c1" page="4">\n{CHUNK}\n</untrusted_evidence>'


def judge_request(evidence: str = EVIDENCE, attempt: int = 0) -> dict[str, Any]:
    return {"claim_id": "c", "cite_key": "lindqvist2021", "claim_text": "Dense retrieval works.",
            "evidence": evidence, "attempt": attempt, "feedback": None}  # fmt: skip


def tool_result_event(state: dict[str, Any] | None = None) -> Event:
    response = {"structuredContent": {"result": [{"text": CHUNK, "page_number": 4}]}}
    part = types.Part(
        function_response=types.FunctionResponse(
            id="call-1", name="search_paper_chunks", response=response
        )
    )
    return Event(
        author="evidence_retriever",
        invocation_id="e-1",
        content=types.Content(role="user", parts=[part]),
        actions=EventActions(state_delta=state or {}),
    )


# --- redact_event ------------------------------------------------------------------


def test_a_tool_result_is_stored_without_its_text() -> None:
    event = tool_result_event()
    stored = redact_event(event)
    assert stored is not event
    assert stored.content is not None and stored.content.parts is not None
    response = stored.content.parts[0].function_response
    assert response is not None and response.name == "search_paper_chunks"
    assert response.response is not None and response.response["redacted"] == REDACTED
    assert response.response["chars"] > len(CHUNK)
    assert CHUNK not in stored.model_dump_json()
    # The event the agents keep using is unchanged.
    assert CHUNK in event.model_dump_json()


def test_the_judge_request_loses_its_evidence_but_keeps_the_rest() -> None:
    event = Event(author="citeguard_claim_pipeline", output=judge_request(attempt=1))
    stored = redact_event(event)
    assert stored.output == {**judge_request(attempt=1), "evidence": REDACTED}
    assert event.output == judge_request(attempt=1)
    # The same request given as JSON text, and nested inside another value.
    as_text = Event(
        author="faithfulness_judge",
        content=types.Content(role="user", parts=[types.Part(text=json.dumps(judge_request()))]),
    )
    stored_text = redact_event(as_text).model_dump_json()
    assert CHUNK not in stored_text and "claim_text" in stored_text
    nested = Event(author="x", output={"requests": [judge_request()]})
    assert CHUNK not in redact_event(nested).model_dump_json()


def test_an_event_without_retrieved_text_is_stored_as_it_is() -> None:
    call = types.Part(
        function_call=types.FunctionCall(id="call-1", name="search_paper_chunks", args={"q": "x"})
    )
    for event in (
        Event(author="evidence_retriever", content=types.Content(role="model", parts=[call])),
        Event(author="faithfulness_judge", content=types.Content(parts=[types.Part(text="{bad")])),
        Event(author="quote_verifier", output={"status": "SUPPORTED"}),
        Event(author="cache_router", output=None),
    ):
        assert redact_event(event) is event


# --- the service on PostgreSQL ------------------------------------------------------


@pytest.fixture
async def service(migrated_database: URL) -> AsyncIterator[EvidenceRedactingSessionService]:
    sessions = adk_session_service(migrated_database.render_as_string(hide_password=False))
    try:
        yield sessions
    finally:
        await sessions.close()


async def stored_events(service: EvidenceRedactingSessionService) -> list[str]:
    async with service.db_engine.connect() as connection:
        rows = await connection.execute(text("SELECT event_data::text FROM events"))
        return [row[0] for row in rows]


async def test_the_session_keeps_the_full_event_in_memory_and_stores_the_redacted_one(
    service: EvidenceRedactingSessionService,
) -> None:
    session = await service.create_session(
        app_name="citeguard", user_id="author", session_id="claim-1", state={"claim_task": "t"}
    )
    event = tool_result_event(state={"temp:retrieved_chunks": [CHUNK], "retrieved": 1})
    returned = await service.append_event(session, event)

    assert returned is event and session.events[-1] is event
    assert CHUNK in event.model_dump_json()
    # The temp: value is there for the rest of the invocation, but not in the delta.
    assert session.state["temp:retrieved_chunks"] == [CHUNK] and session.state["retrieved"] == 1
    assert event.actions.state_delta == {"retrieved": 1}

    loaded = await service.get_session(app_name="citeguard", user_id="author", session_id="claim-1")
    assert loaded is not None
    assert loaded.state == {"claim_task": "t", "retrieved": 1}
    assert CHUNK not in loaded.model_dump_json()
    (row,) = await stored_events(service)
    assert CHUNK not in row and REDACTED in row


def test_the_tables_are_in_their_own_schema_and_alembic_ignores_them(
    migrated_database: URL, alembic_config: Config
) -> None:
    async def create_tables() -> set[tuple[str, str]]:
        service = adk_session_service(migrated_database.render_as_string(hide_password=False))
        try:
            await service.prepare_tables()
            async with service.db_engine.connect() as connection:
                rows = await connection.execute(
                    text(
                        "SELECT table_schema, table_name FROM information_schema.tables "
                        "WHERE table_name IN ('sessions', 'events', 'app_states', 'user_states')"
                    )
                )
                return {(schema, name) for schema, name in rows}
        finally:
            await service.close()

    found = asyncio.run(create_tables())
    assert found == {
        (ADK_SESSION_SCHEMA, name) for name in ("sessions", "events", "app_states", "user_states")
    }
    # Alembic's env.py runs its own event loop, so the check runs outside one.
    command.check(alembic_config)
