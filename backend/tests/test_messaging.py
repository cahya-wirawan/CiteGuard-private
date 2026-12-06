"""The RabbitMQ topology (TDD §7.2) and the broker client, against a real RabbitMQ."""

import asyncio
import uuid
from datetime import UTC, datetime

import aio_pika
import pytest
from aio_pika.abc import AbstractChannel
from app.messaging.broker import Broker, BrokerUnavailable
from app.messaging.topology import (
    DEAD_LETTER_QUEUE,
    DELIVERY_LIMIT,
    INGEST_PAPER,
    declare_topology,
)
from citeguard_contracts import IngestPaperRequested


def command() -> IngestPaperRequested:
    project_id, paper_id = uuid.uuid4(), uuid.uuid4()
    return IngestPaperRequested(
        paper_id=paper_id,
        project_id=project_id,
        lightrag_workspace=f"p{project_id.hex}",
        cite_key="vaswani2017attention",
        pdf_path=f"{project_id}/{paper_id}.pdf",
        doc_sha256="0" * 64,
        requested_at=datetime.now(UTC),
    )


async def channel_for(url: str) -> tuple[aio_pika.abc.AbstractConnection, AbstractChannel]:
    connection = await aio_pika.connect(url)
    return connection, await connection.channel()


async def test_declaring_twice_is_idempotent(rabbitmq: str) -> None:
    connection, channel = await channel_for(rabbitmq)
    async with connection:
        first = await declare_topology(channel)
        second = await declare_topology(channel)
        assert (
            set(first.queues)
            == set(second.queues)
            == {
                "q.audit.chapter",
                "q.ingest.paper",
                "q.graph.paper",
                "q.citeguard.dlq",
            }
        )


async def test_a_published_command_is_queued(rabbitmq: str) -> None:
    broker = Broker(rabbitmq)
    sent = command()
    try:
        await broker.publish(sent, message_id=str(sent.paper_id))
    finally:
        await broker.close()
    connection, channel = await channel_for(rabbitmq)
    async with connection:
        queue = await channel.get_queue(INGEST_PAPER.name)
        message = await queue.get(timeout=5)
        await message.ack()
    assert IngestPaperRequested.model_validate_json(message.body) == sent
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert message.message_id == str(sent.paper_id)
    assert message.content_type == "application/json"


async def test_a_poisoned_message_is_dead_lettered_after_three_retries(rabbitmq: str) -> None:
    """A consumer that fails on a message rejects it with requeue. The quorum
    queue counts those failures and, past `x-delivery-limit` (3), moves the
    message to q.citeguard.dlq: 1 delivery and 3 retries."""
    connection, channel = await channel_for(rabbitmq)
    async with connection:
        topology = await declare_topology(channel)
        await topology.commands.publish(
            aio_pika.Message(b"{not json", delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
            routing_key=INGEST_PAPER.routing_key,
        )
        queue = topology.queues[INGEST_PAPER.name]
        deliveries = 0
        while (message := await queue.get(timeout=5, fail=False)) is not None:
            deliveries += 1
            with pytest.raises(ValueError):
                IngestPaperRequested.model_validate_json(message.body)
            await message.reject(requeue=True)
            assert deliveries <= DELIVERY_LIMIT + 1, "the message was never dead-lettered"
        dead = None
        for _ in range(50):  # dead-lettering is asynchronous
            dead = await topology.queues[DEAD_LETTER_QUEUE].get(fail=False)
            if dead is not None:
                break
            await asyncio.sleep(0.1)
        assert dead is not None
        await dead.ack()
    assert deliveries == DELIVERY_LIMIT + 1
    assert dead.body == b"{not json"
    assert dead.headers["x-first-death-queue"] == INGEST_PAPER.name
    assert dead.headers["x-first-death-reason"] == "delivery_limit"


async def test_publishing_without_rabbitmq_fails_cleanly() -> None:
    broker = Broker("amqp://citeguard:secret@127.0.0.1:1/")
    with pytest.raises(BrokerUnavailable):
        await broker.publish(command())
    assert await broker.ping() is False
