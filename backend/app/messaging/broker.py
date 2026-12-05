"""Publishing commands to RabbitMQ.

The connection is opened lazily, on the first publish or readiness check, so the
API starts while RabbitMQ is still coming up (like the database engine). Messages
are persistent and published with publisher confirms and `mandatory`, so
`publish` returns only once RabbitMQ has taken responsibility for the message,
and raises `BrokerUnavailable` otherwise.
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import ClassVar, Protocol

import aio_pika
from aio_pika.abc import (
    AbstractChannel,
    AbstractExchange,
    AbstractRobustConnection,
    HeadersType,
)

from app.messaging.topology import declare_topology
from app.tracing import inject_context

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_SECONDS = 5.0
PUBLISH_TIMEOUT_SECONDS = 5.0


class BrokerUnavailable(Exception):
    """RabbitMQ could not be reached or did not confirm the message."""


class Command(Protocol):
    ROUTING_KEY: ClassVar[str]

    def model_dump_json(self) -> str: ...


class Broker:
    def __init__(self, url: str) -> None:
        self.url = url
        self._connection: AbstractRobustConnection | None = None
        self._channel: AbstractChannel | None = None
        self._commands: AbstractExchange | None = None
        self._lock = asyncio.Lock()

    async def _exchange(self) -> AbstractExchange:
        async with self._lock:
            if self._commands is not None and self._channel and not self._channel.is_closed:
                return self._commands
            try:
                connection = await self._connect()
                self._channel = await connection.channel(publisher_confirms=True)
                topology = await declare_topology(self._channel)
            except Exception as error:
                # The URL holds credentials, so it is not logged.
                logger.warning("RabbitMQ is unavailable: %s", type(error).__name__)
                raise BrokerUnavailable from error
            self._commands = topology.commands
            return self._commands

    async def _connect(self) -> AbstractRobustConnection:
        if self._connection is None or self._connection.is_closed:
            self._connection = await aio_pika.connect_robust(
                self.url, timeout=CONNECT_TIMEOUT_SECONDS
            )
        return self._connection

    async def open_channel(self) -> AbstractChannel:
        """A new channel on the shared connection, for a consumer such as the
        progress stream of one audit (W3-01). The caller closes it."""
        async with self._lock:
            try:
                connection = await self._connect()
                return await connection.channel()
            except Exception as error:
                logger.warning("RabbitMQ is unavailable: %s", type(error).__name__)
                raise BrokerUnavailable from error

    async def publish(self, command: Command, message_id: str | None = None) -> None:
        exchange = await self._exchange()
        trace_headers: HeadersType = dict(inject_context())
        message = aio_pika.Message(
            command.model_dump_json().encode(),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=message_id,
            type=command.ROUTING_KEY,
            timestamp=datetime.now(UTC),
            # The W3C trace context, so that the consumer's spans join the
            # request's trace (TDD §10.2); empty without tracing.
            headers=trace_headers or None,
        )
        try:
            await exchange.publish(
                message,
                routing_key=command.ROUTING_KEY,
                mandatory=True,
                timeout=PUBLISH_TIMEOUT_SECONDS,
            )
        except Exception as error:
            logger.warning("publishing %s failed: %s", command.ROUTING_KEY, type(error).__name__)
            raise BrokerUnavailable from error

    async def consumers(self, queue: str) -> int:
        """How many consumers `queue` has now, from a passive declare on a channel
        of its own (a failed declare closes its channel). The topology is
        declared first, so the queue exists even before the first publish."""
        await self._exchange()
        channel = await self.open_channel()
        try:
            declared = await channel.declare_queue(queue, passive=True)
            return declared.declaration_result.consumer_count or 0
        except Exception as error:
            logger.warning("RabbitMQ did not report %s: %s", queue, type(error).__name__)
            raise BrokerUnavailable from error
        finally:
            if not channel.is_closed:
                await channel.close()

    async def ping(self) -> bool:
        try:
            await self._exchange()
        except BrokerUnavailable:
            return False
        return True

    async def close(self) -> None:
        if self._connection is not None and not self._connection.is_closed:
            await self._connection.close()
        self._connection = self._channel = self._commands = None


class Publisher(Protocol):
    """What the routes need; tests substitute a recorder."""

    async def publish(self, command: Command, message_id: str | None = None) -> None: ...

    async def ping(self) -> bool: ...
