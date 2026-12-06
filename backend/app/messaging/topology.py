"""The RabbitMQ topology (TDD §7.2), declared in code by every process that uses it.

    citeguard.commands  direct  audit.chapter.requested  -> q.audit.chapter
                                ingest.paper.requested   -> q.ingest.paper
                                graph.paper.requested    -> q.graph.paper
    citeguard.events    topic   audit.{run_id}.progress  (queues per subscriber, W3-01)
    citeguard.dlx       direct  dlq                      -> q.citeguard.dlq

The command queues are quorum queues with `x-delivery-limit: 3`: a message is
dead-lettered to `q.citeguard.dlq` when its delivery count exceeds 3, that is
after the first delivery and 3 retries (4 deliveries). Only `basic.reject` (and
a consumer that dies holding the message) counts as a failed delivery; a
`basic.nack` requeue does not, so consumers reject a message they failed on.

Declaring is idempotent. A queue that already exists with other arguments makes
the declaration fail (PRECONDITION_FAILED), which is intended: the arguments of
a quorum queue cannot be changed in place.
"""

from dataclasses import dataclass
from typing import Any

from aio_pika import ExchangeType
from aio_pika.abc import AbstractChannel, AbstractExchange, AbstractQueue

COMMANDS = "citeguard.commands"
EVENTS = "citeguard.events"
DEAD_LETTERS = "citeguard.dlx"
DEAD_LETTER_QUEUE = "q.citeguard.dlq"
DEAD_LETTER_ROUTING_KEY = "dlq"
DELIVERY_LIMIT = 3


@dataclass(frozen=True)
class CommandQueue:
    name: str
    routing_key: str


AUDIT_CHAPTER = CommandQueue("q.audit.chapter", "audit.chapter.requested")
INGEST_PAPER = CommandQueue("q.ingest.paper", "ingest.paper.requested")
# A paper's knowledge graph, built after its chunks; consumed by the ingest worker.
GRAPH_PAPER = CommandQueue("q.graph.paper", "graph.paper.requested")
COMMAND_QUEUES = (AUDIT_CHAPTER, INGEST_PAPER, GRAPH_PAPER)


def progress_routing_key(run_id: object) -> str:
    """The routing key of a run's progress events on `citeguard.events`."""
    return f"audit.{run_id}.progress"


def command_queue_arguments() -> dict[str, Any]:
    return {
        "x-queue-type": "quorum",
        "x-delivery-limit": DELIVERY_LIMIT,
        "x-dead-letter-exchange": DEAD_LETTERS,
        "x-dead-letter-routing-key": DEAD_LETTER_ROUTING_KEY,
    }


@dataclass(frozen=True)
class Topology:
    commands: AbstractExchange
    events: AbstractExchange
    dead_letters: AbstractExchange
    queues: dict[str, AbstractQueue]


async def declare_topology(channel: AbstractChannel) -> Topology:
    commands = await channel.declare_exchange(COMMANDS, ExchangeType.DIRECT, durable=True)
    events = await channel.declare_exchange(EVENTS, ExchangeType.TOPIC, durable=True)
    dead_letters = await channel.declare_exchange(DEAD_LETTERS, ExchangeType.DIRECT, durable=True)
    queues: dict[str, AbstractQueue] = {}
    # Quorum queues are always durable; RabbitMQ refuses a transient one.
    dlq = await channel.declare_queue(
        DEAD_LETTER_QUEUE, durable=True, arguments={"x-queue-type": "quorum"}
    )
    await dlq.bind(dead_letters, DEAD_LETTER_ROUTING_KEY)
    queues[DEAD_LETTER_QUEUE] = dlq
    for command in COMMAND_QUEUES:
        queue = await channel.declare_queue(
            command.name, durable=True, arguments=command_queue_arguments()
        )
        await queue.bind(commands, command.routing_key)
        queues[command.name] = queue
    return Topology(commands, events, dead_letters, queues)
