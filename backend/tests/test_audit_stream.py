"""The progress stream of an audit (W3-01): `GET /api/v1/audits/{run_id}/stream`,
against a real uvicorn server, PostgreSQL and RabbitMQ.

"Done when" of W3-01: a client that connects mid-run receives the earlier
events, then live ones (`test_a_late_subscriber_gets_the_earlier_events_then_live_ones`).
The events are emitted by the worker's own `RunEvents`, which stores each one
in `audit_events` and publishes it on `citeguard.events`. The server runs in a
thread, because the ASGI test transports buffer a response instead of
streaming it; the tests check that each live event arrives before the next one
is emitted.
"""

import asyncio
import contextlib
import os
import socket
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import aio_pika
import httpx
import pytest
import uvicorn
from app.audit.events import AmqpEventPublisher, RunEvents
from app.audit.stream import relay, stored_events
from app.db.models import AuditRun, Project, User
from app.factory import create_app
from app.messaging.progress import ProgressInbox
from app.messaging.topology import declare_topology, progress_routing_key
from app.settings import Settings
from citeguard_contracts import (
    CacheHit,
    ClaimExtracted,
    ProgressEvent,
    RunCompleted,
    RunFailed,
    VerdictReady,
)
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

pytestmark = pytest.mark.usefixtures("clean_env")

SECRET = "s" * 40
UNREACHABLE_MQ = "amqp://citeguard:x@127.0.0.1:1/"
CHAPTER = "chapters/related-work.tex"


# --- a real server ---------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@contextlib.contextmanager
def serve(database: URL, rabbitmq_url: str, tmp_path: Path) -> Iterator[str]:
    settings = Settings(
        database_url=database.render_as_string(hide_password=False),
        rabbitmq_url=rabbitmq_url,
        paper_storage_dir=tmp_path / "papers",
        jwt_secret_key=SecretStr(SECRET),
    )
    port = free_port()
    config = uvicorn.Config(
        create_app(settings), host="127.0.0.1", port=port, log_level="warning", lifespan="on"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        threading.Event().wait(0.05)
    assert server.started, "uvicorn did not start"
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def base_url(
    migrated_database: URL, rabbitmq: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    # Heartbeats every fraction of a second, not 15 s. Catch-up readings of the
    # table only after 30 s, so a live event within the tests' 5 s came
    # through RabbitMQ.
    monkeypatch.setattr("fastapi.routing._PING_INTERVAL", 0.3)
    monkeypatch.setattr("app.audit.stream.CATCH_UP_SECONDS", 30.0)
    with serve(migrated_database, rabbitmq, tmp_path) as url:
        yield url


async def user(base_url: str, email: str) -> httpx.AsyncClient:
    client = httpx.AsyncClient(base_url=base_url, timeout=10)
    response = await client.post(
        "/api/v1/auth/dev/register", json={"email": email, "password": "correct horse"}
    )
    assert response.status_code == 201, response.text
    return client


async def start_run(client: httpx.AsyncClient) -> uuid.UUID:
    project = await client.post("/api/v1/projects", json={"title": "Thesis"})
    assert project.status_code == 201, project.text
    run = await client.post(
        f"/api/v1/projects/{project.json()['id']}/audits", json={"file_path": CHAPTER}
    )
    assert run.status_code == 202, run.text
    return uuid.UUID(run.json()["id"])


# --- reading the stream ------------------------------------------------------------


@dataclass
class Sse:
    event: str | None = None
    id: str | None = None
    data: str | None = None
    retry: int | None = None
    comments: list[str] = field(default_factory=list)


class Stream:
    """An open event stream, read one event at a time."""

    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        self.lines = response.aiter_lines()
        self.comments: list[str] = []

    async def next(self, timeout: float = 5.0) -> Sse | None:
        """The next event that has data, or None when the stream ended."""
        return await asyncio.wait_for(self._next(), timeout)

    async def _next(self) -> Sse | None:
        current = Sse()
        async for line in self.lines:
            if line == "":
                if current.data is not None:
                    return current
                current = Sse()
            elif line.startswith(":"):
                self.comments.append(line[1:].strip())
            else:
                name, _, value = line.partition(":")
                value = value.removeprefix(" ")
                if name == "retry":
                    current.retry = int(value)
                elif name in ("event", "id", "data"):
                    setattr(current, name, value)
        return None

    async def rest(self) -> list[Sse]:
        events = []
        while (event := await self.next()) is not None:
            events.append(event)
        return events


@contextlib.asynccontextmanager
async def open_stream(
    client: httpx.AsyncClient, run_id: uuid.UUID, **headers: str
) -> AsyncIterator[Stream]:
    async with client.stream("GET", f"/api/v1/audits/{run_id}/stream", headers=headers) as response:
        assert response.status_code == 200, await response.aread()
        assert response.headers["content-type"].startswith("text/event-stream")
        yield Stream(response)


# --- emitting events like the worker -----------------------------------------------


@contextlib.asynccontextmanager
async def worker_events(
    sessions: async_sessionmaker[AsyncSession], rabbitmq: str, run_id: uuid.UUID
) -> AsyncIterator[tuple[RunEvents, aio_pika.abc.AbstractExchange]]:
    connection = await aio_pika.connect(rabbitmq)
    async with connection:
        channel = await connection.channel(publisher_confirms=True)
        events = (await declare_topology(channel)).events
        yield await RunEvents.open(run_id, sessions, AmqpEventPublisher(events)), events


def extracted(n: int) -> dict[str, Any]:
    return {
        "claim_id": uuid.UUID(int=n),
        "file_path": CHAPTER,
        "line_start": n + 1,
        "line_end": n + 1,
        "cite_key": f"key{n}",
    }


async def publish_raw(exchange: aio_pika.abc.AbstractExchange, event: ProgressEvent) -> None:
    """A message on the exchange that is not stored: a duplicate, or a stray."""
    await exchange.publish(
        aio_pika.Message(event.model_dump_json().encode(), content_type="application/json"),
        routing_key=progress_routing_key(event.run_id),
    )


def seqs(events: list[Sse]) -> list[int]:
    return [int(e.id) for e in events if e.id is not None]


async def mark(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID, status: str) -> None:
    async with sessions() as session, session.begin():
        await session.execute(update(AuditRun).where(AuditRun.id == run_id).values(status=status))


def management(rabbitmq: str) -> tuple[httpx.AsyncClient, str]:
    url = urlsplit(rabbitmq)
    port = os.environ.get("RABBITMQ_MGMT_HOST_PORT") or "15672"
    client = httpx.AsyncClient(
        base_url=f"http://{url.hostname}:{port}/api",
        auth=(unquote(url.username or ""), unquote(url.password or "")),
        timeout=5,
    )
    return client, url.path.lstrip("/")


async def subscriber_queues(rabbitmq: str) -> list[str]:
    """The server-named queues in the test's virtual host: one per open stream."""
    client, vhost = management(rabbitmq)
    async with client:
        response = await client.get(f"/queues/{vhost}")
        response.raise_for_status()
        # Server-named queues are `amq_<hex>` in RabbitMQ 4 (`amq.gen-…` before).
        return [q["name"] for q in response.json() if q["name"].startswith("amq")]


async def eventually(check: Any, timeout: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not await check():
        assert asyncio.get_running_loop().time() < deadline, "condition not met in time"
        await asyncio.sleep(0.2)


# --- the "done when" ---------------------------------------------------------------


async def test_a_late_subscriber_gets_the_earlier_events_then_live_ones(
    base_url: str, sessions: async_sessionmaker[AsyncSession], rabbitmq: str
) -> None:
    alice = await user(base_url, "alice@example.org")
    run_id = await start_run(alice)
    await mark(sessions, run_id, "RUNNING")
    async with worker_events(sessions, rabbitmq, run_id) as (events, exchange):
        # Before anyone listens: stored, and published to no queue.
        for n in range(3):
            await events.emit(ClaimExtracted, **extracted(n))

        async with open_stream(alice, run_id) as stream:
            earlier = [await stream.next() for _ in range(3)]
            assert [e.event for e in earlier if e] == ["CLAIM_EXTRACTED"] * 3
            assert [e.id for e in earlier if e] == ["0", "1", "2"]

            # Live: each event arrives before the next one is emitted, so the
            # response really streams.
            await events.emit(CacheHit, claim_id=uuid.UUID(int=0))
            live = await stream.next()
            assert live is not None and (live.event, live.id) == ("CACHE_HIT", "3")
            assert CacheHit.model_validate_json(live.data or "").claim_id == uuid.UUID(int=0)

            # A duplicate of an event already sent is dropped.
            await publish_raw(
                exchange,
                ClaimExtracted(run_id=run_id, seq=1, emitted_at=datetime.now(UTC), **extracted(1)),
            )
            await events.emit(
                VerdictReady, claim_id=uuid.UUID(int=1), status="SUPPORTED", confidence=0.9
            )
            verdict = await stream.next()
            assert verdict is not None and (verdict.event, verdict.id) == ("VERDICT_READY", "4")

            await events.emit(RunCompleted, claims_total=3, cache_hits=1)
            rest = await stream.rest()
            assert [(e.event, e.id) for e in rest] == [("RUN_COMPLETED", "5")]
            # The connection was opened with the reconnect delay.
            assert stream.comments[0] == "audit progress"

    # Closing the stream removed its queue.
    async def no_queues() -> bool:
        return await subscriber_queues(rabbitmq) == []

    await eventually(no_queues)
    await alice.aclose()


# --- resuming, ended runs, access ---------------------------------------------------


async def test_last_event_id_and_after_resume_where_the_client_left_off(
    base_url: str, sessions: async_sessionmaker[AsyncSession], rabbitmq: str
) -> None:
    alice = await user(base_url, "alice@example.org")
    run_id = await start_run(alice)
    await mark(sessions, run_id, "RUNNING")
    async with worker_events(sessions, rabbitmq, run_id) as (events, _):
        for n in range(4):
            await events.emit(ClaimExtracted, **extracted(n))
        async with open_stream(alice, run_id, **{"Last-Event-ID": "1"}) as stream:
            assert [(await stream.next()).id for _ in range(2)] == ["2", "3"]  # type: ignore[union-attr]
        # A new EventSource cannot set the header; `?after=` does the same.
        async with alice.stream("GET", f"/api/v1/audits/{run_id}/stream?after=2") as response:
            assert response.status_code == 200
            stream = Stream(response)
            first = await stream.next()
            assert first is not None and first.id == "3"
    await alice.aclose()


async def test_an_ended_run_is_replayed_then_closed_and_then_answers_204(
    base_url: str, sessions: async_sessionmaker[AsyncSession], rabbitmq: str
) -> None:
    alice = await user(base_url, "alice@example.org")
    run_id = await start_run(alice)
    async with worker_events(sessions, rabbitmq, run_id) as (events, _):
        await events.emit(ClaimExtracted, **extracted(0))
        await events.emit(RunFailed, error="latex-mcp: no such file")
    await mark(sessions, run_id, "FAILED")

    async with open_stream(alice, run_id) as stream:
        assert await subscriber_queues(rabbitmq) == []  # an ended run needs no queue
        replay = await stream.rest()
    assert [(e.event, e.id) for e in replay] == [("CLAIM_EXTRACTED", "0"), ("RUN_FAILED", "1")]

    # What a browser does next: reconnect with the last id. 204 stops it.
    response = await alice.get(f"/api/v1/audits/{run_id}/stream", headers={"Last-Event-ID": "1"})
    assert response.status_code == 204
    assert response.content == b""
    await alice.aclose()


async def test_a_run_that_ended_without_a_final_event_closes_the_stream(
    base_url: str,
    sessions: async_sessionmaker[AsyncSession],
    rabbitmq: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run failed from outside (the DLQ path) has no RUN_FAILED event; the
    catch-up reading notices."""
    monkeypatch.setattr("app.audit.stream.CATCH_UP_SECONDS", 0.5)
    alice = await user(base_url, "alice@example.org")
    run_id = await start_run(alice)
    await mark(sessions, run_id, "RUNNING")
    async with worker_events(sessions, rabbitmq, run_id) as (events, _):
        await events.emit(ClaimExtracted, **extracted(0))
    async with open_stream(alice, run_id) as stream:
        first = await stream.next()
        assert first is not None and first.id == "0"
        await mark(sessions, run_id, "FAILED")
        assert await stream.next(timeout=10) is None
    await alice.aclose()


async def test_another_users_run_and_an_unknown_run_answer_404(
    base_url: str, sessions: async_sessionmaker[AsyncSession]
) -> None:
    alice = await user(base_url, "alice@example.org")
    run_id = await start_run(alice)
    bob = await user(base_url, "bob@example.org")
    for client, path in (
        (bob, f"/api/v1/audits/{run_id}/stream"),
        (alice, f"/api/v1/audits/{uuid.uuid4()}/stream"),
    ):
        response = await client.get(path)
        assert response.status_code == 404
        assert response.json()["code"] == "audit_not_found"
    anonymous = httpx.AsyncClient(base_url=base_url)
    async with anonymous:
        assert (await anonymous.get(f"/api/v1/audits/{run_id}/stream")).status_code == 401
    await alice.aclose()
    await bob.aclose()


async def test_heartbeats_keep_an_idle_stream_open_and_a_disconnect_frees_the_queue(
    base_url: str, sessions: async_sessionmaker[AsyncSession], rabbitmq: str
) -> None:
    alice = await user(base_url, "alice@example.org")
    run_id = await start_run(alice)
    await mark(sessions, run_id, "RUNNING")
    async with open_stream(alice, run_id) as stream:

        async def one_queue() -> bool:
            return len(await subscriber_queues(rabbitmq)) == 1

        await eventually(one_queue)
        with pytest.raises(TimeoutError):
            await stream.next(timeout=1.5)  # no event, only heartbeats
        assert "ping" in stream.comments
    # The client went away mid-run; the server notices on its next write.

    async def no_queues() -> bool:
        return await subscriber_queues(rabbitmq) == []

    await eventually(no_queues)
    await alice.aclose()


async def test_without_rabbitmq_the_stream_is_served_from_the_database(
    migrated_database: URL,
    sessions: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.audit.stream.POLL_SECONDS_WITHOUT_BROKER", 0.2)
    with serve(migrated_database, UNREACHABLE_MQ, tmp_path) as url:
        alice = await user(url, "alice@example.org")
        project = await alice.post("/api/v1/projects", json={"title": "Thesis"})
        me = await alice.get("/api/v1/auth/me")
        run_id = uuid.uuid4()
        async with sessions() as session, session.begin():
            session.add(
                AuditRun(
                    id=run_id,
                    project_id=uuid.UUID(project.json()["id"]),
                    triggered_by=uuid.UUID(me.json()["id"]),
                    status="RUNNING",
                    file_path=CHAPTER,
                )
            )
        events = RunEvents(run_id, sessions, NoPublisher())
        await events.emit(ClaimExtracted, **extracted(0))
        async with open_stream(alice, run_id) as stream:
            first = await stream.next()
            assert first is not None and first.id == "0"
            await events.emit(RunCompleted, claims_total=1, cache_hits=0)
            assert seqs(await stream.rest()) == [1]
        await alice.aclose()


class NoPublisher:
    async def publish(self, event: ProgressEvent) -> None:
        raise ConnectionError("RabbitMQ is down")


# --- the relay: races and gaps, without a server ------------------------------------


async def stored_run(sessions: async_sessionmaker[AsyncSession]) -> RunEvents:
    owner_id, project_id, run_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with sessions() as session, session.begin():
        session.add(
            User(id=owner_id, email=f"{owner_id.hex}@example.org", auth_provider="dev_local")
        )
        await session.flush()
        session.add(
            Project(
                id=project_id,
                owner_id=owner_id,
                title="Thesis",
                lightrag_workspace=f"p{project_id.hex}",
            )
        )
        await session.flush()
        session.add(
            AuditRun(
                id=run_id,
                project_id=project_id,
                triggered_by=owner_id,
                status="RUNNING",
                file_path=CHAPTER,
            )
        )
    return RunEvents(run_id, sessions, NoPublisher())


async def collect(stream: AsyncIterator[ProgressEvent]) -> list[int]:
    return [event.seq async for event in stream]


async def test_an_event_published_while_the_replay_is_read_is_sent_once(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    """Subscribed first, then the table read: an event stored and published in
    between is both in the table and in the queue."""
    events = await stored_run(sessions)
    for n in range(3):
        await events.emit(ClaimExtracted, **extracted(n))
    stored, _ = await stored_events(sessions, events.run_id, -1)
    inbox = ProgressInbox()
    inbox.put(stored[2].model_dump_json().encode())  # the racing one, already in the table
    final = await events.emit(RunCompleted, claims_total=3, cache_hits=0)
    inbox.put(final.model_dump_json().encode())
    assert await collect(relay(events.run_id, sessions, inbox, catch_up_seconds=1)) == [
        0,
        1,
        2,
        3,
    ]


async def test_a_gap_in_the_live_events_is_filled_from_the_table(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    events = await stored_run(sessions)
    inbox = ProgressInbox()
    first = await events.emit(ClaimExtracted, **extracted(0))
    stream = relay(events.run_id, sessions, inbox, catch_up_seconds=5)
    assert (await anext(stream)).seq == 0
    # seq 1 was stored, but its publish failed; seq 2 arrives live.
    await events.emit(CacheHit, claim_id=first.claim_id)
    second = await events.emit(RunCompleted, claims_total=1, cache_hits=1)
    inbox.put(b"not json")  # ignored
    inbox.put(second.model_dump_json().encode())
    assert await collect(stream) == [1, 2]


async def test_events_whose_publish_failed_are_found_by_the_catch_up_reading(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    events = await stored_run(sessions)
    inbox = ProgressInbox()
    await events.emit(ClaimExtracted, **extracted(0))
    stream = relay(events.run_id, sessions, inbox, catch_up_seconds=0.2)
    assert (await anext(stream)).seq == 0
    await events.emit(RunCompleted, claims_total=1, cache_hits=0)  # never published
    assert await collect(stream) == [1]
