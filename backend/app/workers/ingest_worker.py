"""The ingest worker: `python -m app.workers.ingest_worker` (TDD §7.2, §11.3).

Consumes `q.ingest.paper` and `q.graph.paper`, each with prefetch 4. A paper's
message is ingested by `IngestService.ingest`, which stores its chunks, publishes
`BuildPaperGraphRequested` and marks the paper `INDEXED`; the graph's message is
handled by `IngestService.build_graph`, so a paper is searchable while its
knowledge graph is built. For a paper's message:

- indexed, already indexed, or no papers row after the wait: ack;
- the message is not a valid `IngestPaperRequested`: dead-letter it;
- `PermanentIngestError`: mark the paper `FAILED` with the error's sentence as its
  reason and dead-letter the message (a refused or impossible download among them:
  its sentence says why, without the server's response);
- any other error: reject it for redelivery. RabbitMQ counts the rejections in
  `x-delivery-count`; on the last delivery (count 3, the fourth delivery) the
  worker marks the paper `FAILED` and dead-letters the message itself. The reason
  shown to the author is then a fixed sentence: the exception (a database, LiteLLM
  or Neo4j error) goes to the log only.

A graph's message is handled the same way, except that a failure never touches
`ingest_status`: on the last delivery the worker sets `graph_status = 'FAILED'`
with a fixed sentence, and the paper stays searchable.
"""

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import AsyncIterator, Awaitable, Callable

import aio_pika
from aio_pika.abc import AbstractIncomingMessage
from citeguard_contracts import BuildPaperGraphRequested, IngestPaperRequested
from pydantic import ValidationError

from app.db.session import create_engine, create_session_factory
from app.embeddings import LiteLlmEmbedder
from app.ingest.download import DownloadFailed, PdfDownloader
from app.ingest.parsing import PdfParser
from app.ingest.service import GraphOutcome, IngestService, Outcome, PermanentIngestError
from app.ingest.settings import IngestSettings
from app.llm import LiteLlmChat
from app.messaging.broker import Broker
from app.messaging.consumer import delivery_count
from app.messaging.topology import DELIVERY_LIMIT, GRAPH_PAPER, INGEST_PAPER, declare_topology

logger = logging.getLogger("app.workers.ingest_worker")

PREFETCH = 4
RETRIES_EXHAUSTED = (
    f"Ingestion failed {DELIVERY_LIMIT + 1} times because of an error in CiteGuard's services, "
    "not in the PDF; the ingest worker's log has the details."
)
GRAPH_RETRIES_EXHAUSTED = (
    f"The knowledge graph failed {DELIVERY_LIMIT + 1} times because of an error in "
    "CiteGuard's services; the paper is still searchable, and the ingest worker's log "
    "has the details."
)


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
        await _fail(service, request, message, str(error))
        return
    except Exception as error:
        attempt = delivery_count(message)
        if attempt >= DELIVERY_LIMIT:
            logger.exception("%s failed on the last delivery", paper)
            # A download's own sentence (a timeout, a 503) is safe to show.
            reason = (
                f"The PDF could not be downloaded: {error}"
                if isinstance(error, DownloadFailed)
                else RETRIES_EXHAUSTED
            )
            await _fail(service, request, message, reason)
        else:
            logger.exception("%s failed (delivery %d), will be retried", paper, attempt + 1)
            await message.reject(requeue=True)
        return
    if result.outcome is Outcome.NO_ROW:
        logger.warning("%s has no papers row; dropping the message", paper)
    elif result.outcome is Outcome.INDEXED:
        timings = ", ".join(f"{k} {v:.1f}s" for k, v in (result.seconds or {}).items())
        logger.info(
            "%s indexed: %d pages, %d chunks, graph %s (%s)",
            paper,
            result.pages,
            result.chunks,
            "queued" if service.request_graph is not None else result.graph,
            timings,
        )
    await message.ack()


async def handle_graph(service: IngestService, message: AbstractIncomingMessage) -> None:
    try:
        request = BuildPaperGraphRequested.model_validate_json(message.body)
    except ValidationError:
        logger.error("dead-lettering an invalid graph message (id %s)", message.message_id)
        await message.reject(requeue=False)
        return
    paper = f"paper {request.paper_id} ({request.cite_key})"
    try:
        result = await service.build_graph(request)
    except Exception:
        attempt = delivery_count(message)
        if attempt >= DELIVERY_LIMIT:
            logger.exception("%s: the graph failed on the last delivery", paper)
            try:
                await service.mark_graph_failed(request.paper_id, GRAPH_RETRIES_EXHAUSTED)
            except Exception:
                logger.exception("could not mark the graph of paper %s FAILED", request.paper_id)
            await message.reject(requeue=False)
        else:
            logger.exception(
                "%s: the graph failed (delivery %d), will be retried", paper, attempt + 1
            )
            await message.reject(requeue=True)
        return
    if result.outcome is GraphOutcome.BUILT:
        logger.info("%s graph built: %s (graph %.1fs)", paper, result.graph, result.seconds)
    elif result.outcome is GraphOutcome.SKIPPED:
        logger.warning("%s has no indexed chunks; dropping its graph message", paper)
    await message.ack()


async def _fail(
    service: IngestService,
    request: IngestPaperRequested,
    message: AbstractIncomingMessage,
    reason: str,
) -> None:
    try:
        await service.mark_failed(request.paper_id, reason)
    except Exception:
        # The status stays PENDING; the message is still dead-lettered for inspection.
        logger.exception("could not mark paper %s FAILED", request.paper_id)
    await message.reject(requeue=False)


def docling_parser() -> PdfParser:
    from app.ingest.parsing import DoclingParser

    return DoclingParser()


@contextlib.asynccontextmanager
async def ingest_service(
    settings: IngestSettings,
    parser: PdfParser | None = None,
    request_graph: Callable[[BuildPaperGraphRequested], Awaitable[None]] | None = None,
) -> AsyncIterator[IngestService]:
    """The `IngestService` of the worker, with LiteLLM, Neo4j and LightRAG
    connected as the settings say; closed on exit. The benchmark runners
    (`citeguard_bench`) ingest their PDFs through it as well, without
    `request_graph`, so that each paper's graph exists before they audit."""
    # Imported here: the graph extra is only in the ingest image.
    from neo4j import AsyncGraphDatabase

    from app.graph.indexer import KnowledgeGraphIndexer
    from app.graph.lightrag_index import LightRagIndex
    from app.graph.metrics import PROMPT_SHA256, MetricExtractor
    from app.graph.store import GraphStore

    # LightRAG reads its connections from the environment (TDD §5.1).
    os.environ.update(settings.lightrag_environment())
    engine = create_engine(settings.database_url)
    sessions = create_session_factory(engine)
    assert settings.litellm_base_url and settings.litellm_api_key  # checked by the settings
    api_key = settings.litellm_api_key.get_secret_value()
    embedder = LiteLlmEmbedder(settings.litellm_base_url, api_key, settings.model_embedding)
    chat = LiteLlmChat(settings.litellm_base_url, api_key, settings.model_fast)
    driver = AsyncGraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_username, settings.neo4j_password.get_secret_value()),
    )
    lightrag: LightRagIndex | None = None
    try:
        store = GraphStore(driver)
        await store.ensure_schema()
        lightrag = LightRagIndex(
            chat=chat,
            embedder=embedder,
            embedding_model=settings.model_embedding,
            working_dir=settings.lightrag_working_dir,
            llm_max_async=settings.graph_llm_concurrency,
        )
        logger.info("result extraction prompt sha256 %s", PROMPT_SHA256[:12])
        logger.info("graph step: %d concurrent model calls", settings.graph_llm_concurrency)
        if parser is None:
            logger.info("loading Docling")
            parser = await asyncio.to_thread(docling_parser)
        if not settings.hidden_text_filter:
            logger.warning("HIDDEN_TEXT_FILTER is off: hidden PDF text will be indexed")
        yield IngestService(
            sessions,
            settings.paper_storage_dir,
            parser,
            embedder,
            settings.visibility_rules if settings.hidden_text_filter else None,
            graph=KnowledgeGraphIndexer(
                sessions,
                lightrag,
                MetricExtractor(chat, concurrency=settings.graph_llm_concurrency),
                store,
            ),
            download_dir=settings.paper_download_dir,
            downloader=PdfDownloader(settings.paper_max_mb * 1024 * 1024),
            request_graph=request_graph,
        )
    finally:
        if lightrag is not None:
            await lightrag.close()
        await driver.close()
        await chat.close()
        await embedder.close()
        await engine.dispose()


async def run(settings: IngestSettings, stop: asyncio.Event) -> None:
    broker = Broker(settings.rabbitmq_url)

    async def request_graph(command: BuildPaperGraphRequested) -> None:
        await broker.publish(command, message_id=str(command.paper_id))

    try:
        async with ingest_service(settings, request_graph=request_graph) as service:
            connection = await aio_pika.connect_robust(settings.rabbitmq_url)
            try:
                channel = await connection.channel()
                # Per consumer: up to 4 papers and 4 graphs at a time.
                await channel.set_qos(prefetch_count=PREFETCH)
                topology = await declare_topology(channel)
                papers = topology.queues[INGEST_PAPER.name]
                graphs = topology.queues[GRAPH_PAPER.name]

                async def on_paper(message: AbstractIncomingMessage) -> None:
                    await handle(service, message)

                async def on_graph(message: AbstractIncomingMessage) -> None:
                    await handle_graph(service, message)

                tags = [(papers, await papers.consume(on_paper))]
                tags.append((graphs, await graphs.consume(on_graph)))
                logger.info("consuming %s and %s", INGEST_PAPER.name, GRAPH_PAPER.name)
                await stop.wait()
                for queue, tag in tags:
                    await queue.cancel(tag)
                logger.info("stopped")
            finally:
                await connection.close()
    finally:
        await broker.close()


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
