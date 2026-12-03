"""Listening to one run's progress events on `citeguard.events` (TDD §7.2).

Each subscriber gets its own server-named queue, exclusive and auto-deleted,
bound with the run's routing key `audit.{run_id}.progress` on a channel of its
own. Closing the channel cancels the consumer, and RabbitMQ deletes the queue.
Messages are consumed without acknowledgements: an event lost here is found
again in `audit_events`, which the stream reads to fill gaps (W3-01).

    async with subscribe_progress(broker, run_id) as inbox:
        body = await inbox.get(timeout=10.0)   # bytes, or None after the timeout
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator

import anyio
from aio_pika import ExchangeType
from aio_pika.abc import AbstractIncomingMessage

from app.messaging.broker import Broker, BrokerUnavailable
from app.messaging.topology import EVENTS, progress_routing_key

logger = logging.getLogger(__name__)

CLOSE_TIMEOUT_SECONDS = 5.0


class ProgressInbox:
    """The message bodies received so far, in the order RabbitMQ delivered them."""

    def __init__(self) -> None:
        self._bodies: asyncio.Queue[bytes] = asyncio.Queue()

    def put(self, body: bytes) -> None:
        self._bodies.put_nowait(body)

    async def get(self, timeout: float) -> bytes | None:
        try:
            return await asyncio.wait_for(self._bodies.get(), timeout)
        except TimeoutError:
            return None


@contextlib.asynccontextmanager
async def subscribe_progress(broker: Broker, run_id: uuid.UUID) -> AsyncIterator[ProgressInbox]:
    """Raises `BrokerUnavailable` when the queue cannot be set up. Bound before
    the caller reads the stored events, so no event falls between the two."""
    channel = await broker.open_channel()
    try:
        inbox = ProgressInbox()

        async def receive(message: AbstractIncomingMessage) -> None:
            inbox.put(message.body)

        try:
            events = await channel.declare_exchange(EVENTS, ExchangeType.TOPIC, durable=True)
            queue = await channel.declare_queue(exclusive=True, auto_delete=True)
            await queue.bind(events, progress_routing_key(run_id))
            await queue.consume(receive, no_ack=True)
        except Exception as error:
            logger.warning("subscribing to run %s failed: %s", run_id, type(error).__name__)
            raise BrokerUnavailable from error
        yield inbox
    finally:
        # The stream ends by cancellation when the client goes away; the
        # channel is closed all the same, so the queue does not outlive it.
        with anyio.CancelScope(shield=True), contextlib.suppress(Exception):
            with anyio.fail_after(CLOSE_TIMEOUT_SECONDS):
                await channel.close()
