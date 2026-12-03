"""The ingest worker: `python -m app.workers.ingest_worker` (TDD §7.2, §11.3).

Consumes `q.ingest.paper` with prefetch 4 and runs `IngestService` per message:

- indexed, already indexed, or no papers row after the wait: ack;
- the message is not a valid `IngestPaperRequested`: dead-letter it;
- `PermanentIngestError`: mark the paper `FAILED` and dead-letter the message;
- any other error: reject it for redelivery. RabbitMQ counts the rejections in
  `x-delivery-count`; on the last delivery (count 3, the fourth delivery) the
  worker marks the paper `FAILED` and dead-letters the message itself.
"""

import asyncio
import contextlib
import logging
import signal
from typing import Any

import aio_pika
from aio_pika.abc import AbstractIncomingMessage
from citeguard_contracts import IngestPaperRequested
from pydantic import ValidationError

from app.db.session import create_engine, create_session_factory
from app.embeddings import LiteLlmEmbedder
from app.ingest.parsing import PdfParser
from app.ingest.service import IngestService, Outcome, PermanentIngestError
from app.ingest.settings import IngestSettings
from app.messaging.topology import DELIVERY_LIMIT, INGEST_PAPER, declare_topology

logger = logging.getLogger("app.workers.ingest_worker")

PREFETCH = 4


def delivery_count(message: AbstractIncomingMessage) -> int:
    """Failed deliveries before this one, as counted by the quorum queue."""
    value: Any = (message.headers or {}).get("x-delivery-count", 0)
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


async def handle(service: IngestService, message: AbstractIncomingMessage) -> None:
    try:
        request = IngestPaperRequested.model_validate_json(message.body)
    except ValidationError:
        logger.error("dead-lettering an invalid ingest message (id %s)", message.message_id)
        await message.reject(requeue=False)
        return
    paper = f"paper {request.paper_id} ({request.cite_key})"
    try:
        result = await service.ingest(request)
    except PermanentIngestError as error:
        logger.error("%s failed: %s", paper, error)
        await _fail(service, request, message)
        return
    except Exception:
        attempt = delivery_count(message)
        if attempt >= DELIVERY_LIMIT:
            logger.exception("%s failed on the last delivery", paper)
            await _fail(service, request, message)
        else:
            logger.exception("%s failed (delivery %d), will be retried", paper, attempt + 1)
            await message.reject(requeue=True)
        return
    if result.outcome is Outcome.NO_ROW:
        logger.warning("%s has no papers row; dropping the message", paper)
    elif result.outcome is Outcome.INDEXED:
        timings = ", ".join(f"{k} {v:.1f}s" for k, v in (result.seconds or {}).items())
        logger.info(
            "%s indexed: %d pages, %d chunks (%s)", paper, result.pages, result.chunks, timings
        )
    await message.ack()


async def _fail(
    service: IngestService, request: IngestPaperRequested, message: AbstractIncomingMessage
) -> None:
    try:
        await service.mark_failed(request.paper_id)
    except Exception:
        # The status stays PENDING; the message is still dead-lettered for inspection.
        logger.exception("could not mark paper %s FAILED", request.paper_id)
    await message.reject(requeue=False)


def docling_parser() -> PdfParser:
    from app.ingest.parsing import DoclingParser

    return DoclingParser()


async def run(settings: IngestSettings, stop: asyncio.Event) -> None:
    engine = create_engine(settings.database_url)
    assert settings.litellm_base_url and settings.litellm_api_key  # checked by the settings
    embedder = LiteLlmEmbedder(
        settings.litellm_base_url,
        settings.litellm_api_key.get_secret_value(),
        settings.model_embedding,
    )
    logger.info("loading Docling")
    service = IngestService(
        create_session_factory(engine),
        settings.paper_storage_dir,
        await asyncio.to_thread(docling_parser),
        embedder,
        settings.visibility_rules if settings.hidden_text_filter else None,
    )
    if not settings.hidden_text_filter:
        logger.warning("HIDDEN_TEXT_FILTER is off: hidden PDF text will be indexed")
    connection = await aio_pika.connect_robust(settings.rabbitmq_url)
    try:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=PREFETCH)
        topology = await declare_topology(channel)
        queue = topology.queues[INGEST_PAPER.name]

        async def on_message(message: AbstractIncomingMessage) -> None:
            await handle(service, message)

        tag = await queue.consume(on_message)
        logger.info("consuming %s", INGEST_PAPER.name)
        await stop.wait()
        await queue.cancel(tag)
        logger.info("stopped")
    finally:
        await connection.close()
        await embedder.close()
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = IngestSettings()
    stop = asyncio.Event()

    async def serve() -> None:
        loop = asyncio.get_running_loop()
        for name in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(name, stop.set)
        await run(settings, stop)

    asyncio.run(serve())


if __name__ == "__main__":
    main()
