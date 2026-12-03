"""The audit worker: `python -m app.workers.audit_worker` (TDD §3, §7.2, §11.3).

Consumes `q.audit.chapter` with prefetch 2 and manual acknowledgement, and runs
`ChapterAuditor.audit` per message (`app.audit.chapter`):

- run completed, already finished, or no `audit_runs` row after the wait: ack;
- the message is not a valid `AuditChapterRequested`: dead-letter it;
- the run failed, or was found `RUNNING` (left by a worker that stopped): the
  run is marked `FAILED` with `RUN_FAILED`, and the message is dead-lettered
  for inspection;
- an error before the run started (the database is unreachable, say): reject
  it for redelivery; on the last delivery (`x-delivery-count` 3) the worker
  marks the run `FAILED` and dead-letters the message itself.

A worker killed mid-run holds the message unacknowledged; RabbitMQ delivers it
again, and the next worker finds the run `RUNNING` and fails it. So a run is
never left `RUNNING`, short of the last delivery's worker dying as well.

Progress events go out on a second channel with publisher confirms, so a
publishing error cannot close the channel the message is acknowledged on.
The agents (`ClaimExtraction`, one `ClaimPipeline` per ablation profile, built
on first use) are shared by every run of the process. The extraction cache and
the claim cache (W2-13) are both in PostgreSQL, so a second audit of an
unchanged chapter makes no model call. Every claim's ADK session is stored in
the `adk_sessions` schema (`app.audit.sessions`, W3-06), without the
retrieved text. The configuration is
`AuditSettings`; without LITELLM_BASE_URL and LITELLM_API_KEY the worker exits
with status 2 before connecting to anything. With LANGFUSE_PUBLIC_KEY and
LANGFUSE_SECRET_KEY set, every run is traced (`app.tracing`, TDD §10.2).
"""

import asyncio
import contextlib
import logging
import signal
import sys
from typing import Final

import aio_pika
from aio_pika.abc import AbstractIncomingMessage
from citeguard_contracts import AblationProfile, AuditChapterRequested
from google.adk.sessions.base_session_service import BaseSessionService
from pydantic import ValidationError

from app.audit.chapter import ChapterAuditor, ClaimRunner, Outcome
from app.audit.events import AmqpEventPublisher
from app.audit.extraction_cache import SqlExtractionCache
from app.audit.pipeline import AgentConfig, ClaimExtraction, ClaimPipeline
from app.audit.sessions import adk_session_service
from app.audit.settings import AuditSettings
from app.db.session import create_engine, create_session_factory
from app.messaging.consumer import delivery_count
from app.messaging.topology import AUDIT_CHAPTER, DELIVERY_LIMIT, declare_topology
from app.pipeline.cache import ClaimCache, SqlClaimCache
from app.tracing import extract_context, instrument_agents, require_tracing

logger = logging.getLogger("app.workers.audit_worker")

PREFETCH: Final = 2


async def handle(auditor: ChapterAuditor, message: AbstractIncomingMessage) -> Outcome | None:
    """Settles one message; returns the outcome, or None when it was not run."""
    try:
        request = AuditChapterRequested.model_validate_json(message.body)
    except ValidationError:
        logger.error("dead-lettering an invalid audit message (id %s)", message.message_id)
        await message.reject(requeue=False)
        return None
    try:
        outcome = await auditor.audit(request, extract_context(message.headers))
    except Exception:
        attempt = delivery_count(message)
        if attempt < DELIVERY_LIMIT:
            logger.exception(
                "audit run %s failed (delivery %d), will be retried",
                request.audit_run_id,
                attempt + 1,
            )
            await message.reject(requeue=True)
            return None
        logger.exception("audit run %s failed on the last delivery", request.audit_run_id)
        try:
            await auditor.fail(request, "the audit could not be started; start a new audit")
        except Exception:
            logger.exception("could not mark audit run %s FAILED", request.audit_run_id)
        await message.reject(requeue=False)
        return None
    if outcome in (Outcome.FAILED, Outcome.INTERRUPTED):
        await message.reject(requeue=False)
    else:
        await message.ack()
    return outcome


class Pipelines:
    """One `ClaimPipeline` per ablation profile, built on first use."""

    def __init__(
        self,
        config: AgentConfig,
        cache: ClaimCache,
        session_service: BaseSessionService | None = None,
    ) -> None:
        self.config = config
        self.cache = cache
        self.session_service = session_service
        self._built: dict[AblationProfile, ClaimPipeline] = {}

    def __call__(self, profile: AblationProfile) -> ClaimRunner:
        if profile not in self._built:
            self._built[profile] = ClaimPipeline(
                self.config, profile, self.cache, self.session_service
            )
        return self._built[profile]

    async def close(self) -> None:
        for pipeline in self._built.values():
            await pipeline.close()
        self._built.clear()


async def run(settings: AuditSettings, config: AgentConfig, stop: asyncio.Event) -> None:
    engine = create_engine(settings.database_url)
    sessions = create_session_factory(engine)
    adk_sessions = adk_session_service(settings.database_url)
    # Creates ADK's tables before the first claim instead of during it.
    await adk_sessions.prepare_tables()
    extraction = ClaimExtraction(
        config, session_service=adk_sessions, cache=SqlExtractionCache(sessions)
    )
    pipelines = Pipelines(config, SqlClaimCache(sessions), adk_sessions)
    connection = await aio_pika.connect_robust(settings.rabbitmq_url)
    try:
        consuming = await connection.channel()
        await consuming.set_qos(prefetch_count=PREFETCH)
        topology = await declare_topology(consuming)
        publishing = await connection.channel(publisher_confirms=True)
        events = await publishing.get_exchange(topology.events.name)
        auditor = ChapterAuditor(
            sessions,
            extraction,
            pipelines,
            AmqpEventPublisher(events),
            concurrency=settings.audit_claim_concurrency,
        )
        queue = topology.queues[AUDIT_CHAPTER.name]

        async def on_message(message: AbstractIncomingMessage) -> None:
            await handle(auditor, message)

        tag = await queue.consume(on_message)
        logger.info(
            "consuming %s, %d claims at a time per run",
            AUDIT_CHAPTER.name,
            settings.audit_claim_concurrency,
        )
        await stop.wait()
        await queue.cancel(tag)
        logger.info("stopped")
    finally:
        await connection.close()
        await extraction.close()
        await pipelines.close()
        await adk_sessions.close()
        await engine.dispose()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = AuditSettings()
    except ValidationError as error:
        problems = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in error.errors())
        print(f"error: {problems}", file=sys.stderr)
        return 2
    # With LangFuse keys set, LangFuse must accept them (TDD §10.2); each run is
    # then one trace, joined to the API's span through the message's headers.
    if require_tracing() is not None:
        instrument_agents()
    stop = asyncio.Event()

    async def serve() -> None:
        loop = asyncio.get_running_loop()
        for name in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(name, stop.set)
        await run(settings, settings.agent_config(), stop)

    asyncio.run(serve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
