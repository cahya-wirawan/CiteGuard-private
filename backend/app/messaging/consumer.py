"""Helpers for the workers that consume the command queues."""

from typing import Any

from aio_pika.abc import AbstractIncomingMessage


def delivery_count(message: AbstractIncomingMessage) -> int:
    """Failed deliveries before this one, as counted by the quorum queue
    (`x-delivery-count`): 0 on the first delivery, `DELIVERY_LIMIT` on the last."""
    value: Any = (message.headers or {}).get("x-delivery-count", 0)
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
