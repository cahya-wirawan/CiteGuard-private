"""A run's progress events (TDD §7.2): numbered, stored, then published.

`RunEvents.emit` gives each event the run's next `seq`, writes it to
`audit_events` and publishes it on `citeguard.events` with the routing key
`audit.{run_id}.progress`, all under one lock, so the events of a run are
published in `seq` order even when several claims finish at once. The stored
row comes first: it is the record a late subscriber replays (W3-01), and a
worker that takes over a run started by another one continues the numbering
from it (`RunEvents.open`).

A failed publish is logged and does not stop the run: the event is already
stored, and a subscriber that sees a gap in `seq` can replay it from there.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol, TypeVar

import aio_pika
from aio_pika.abc import AbstractExchange
from citeguard_contracts import (
    AgentStep,
    CacheHit,
    ClaimExtracted,
    PatchReady,
    ProgressEvent,
    RunCompleted,
    RunFailed,
    VerdictReady,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AuditEvent
from app.db.repositories import AuditEventRepository
from app.messaging.topology import progress_routing_key

logger = logging.getLogger(__name__)

PUBLISH_TIMEOUT_SECONDS = 5.0

E = TypeVar(
    "E", ClaimExtracted, AgentStep, CacheHit, VerdictReady, PatchReady, RunCompleted, RunFailed
)


class EventPublisher(Protocol):
    async def publish(self, event: ProgressEvent) -> None: ...


class AmqpEventPublisher:
    """Publishes on the `citeguard.events` exchange of a channel with publisher
    confirms. Not `mandatory`: a run nobody watches has no queue bound."""

    def __init__(self, exchange: AbstractExchange) -> None:
        self.exchange = exchange

    async def publish(self, event: ProgressEvent) -> None:
        message = aio_pika.Message(
            event.model_dump_json().encode(),
            content_type="application/json",
            message_id=f"{event.run_id}:{event.seq}",
            type=event.type,
            timestamp=event.emitted_at,
        )
        await self.exchange.publish(
            message, routing_key=progress_routing_key(event.run_id), timeout=PUBLISH_TIMEOUT_SECONDS
        )


class RunEvents:
    def __init__(
        self,
        run_id: uuid.UUID,
        sessions: async_sessionmaker[AsyncSession],
        publisher: EventPublisher,
        next_seq: int = 0,
    ) -> None:
        self.run_id = run_id
        self.sessions = sessions
        self.publisher = publisher
        self.next_seq = next_seq
        self._lock = asyncio.Lock()

    @classmethod
    async def open(
        cls,
        run_id: uuid.UUID,
        sessions: async_sessionmaker[AsyncSession],
        publisher: EventPublisher,
    ) -> "RunEvents":
        """Continues after the run's stored events."""
        async with sessions() as session:
            next_seq = await AuditEventRepository(session).next_seq(run_id)
        return cls(run_id, sessions, publisher, next_seq)

    async def emit(self, kind: type[E], **fields: Any) -> E:
        async with self._lock:
            event = kind(
                run_id=self.run_id, seq=self.next_seq, emitted_at=datetime.now(UTC), **fields
            )
            async with self.sessions() as session, session.begin():
                session.add(
                    AuditEvent(
                        audit_run_id=self.run_id,
                        seq=event.seq,
                        event_type=event.type,
                        payload=event.model_dump(mode="json"),
                    )
                )
            self.next_seq += 1
            try:
                await self.publisher.publish(event)
            except Exception as error:
                logger.warning(
                    "publishing %s (seq %d) of run %s failed: %s",
                    event.type,
                    event.seq,
                    self.run_id,
                    type(error).__name__,
                )
            return event
