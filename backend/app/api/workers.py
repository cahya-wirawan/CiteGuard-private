"""Whether the workers are running: `GET /api/v1/workers`.

An upload or an audit is queued in RabbitMQ and waits there until a worker
takes it. Without a worker (the Compose stack started without `--profile
workers`) the corpus view would show a paper as being processed for ever, so the
frontend asks here and says that the job is waiting for a worker instead.

A worker is running when its command queue has a consumer. The answer says only
that, not how many workers there are or how many jobs are queued, which would
tell one user about the others' activity.
"""

import asyncio
import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.errors import ApiError
from app.auth.deps import CurrentUser
from app.messaging.broker import Broker, BrokerUnavailable
from app.messaging.topology import AUDIT_CHAPTER, INGEST_PAPER

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workers", tags=["workers"])

TIMEOUT_SECONDS = 3.0


class WorkerState(BaseModel):
    running: bool = Field(description="At least one worker consumes this queue")


class Workers(BaseModel):
    ingest: WorkerState = Field(description="The ingest worker, which indexes uploaded papers")
    audit: WorkerState = Field(description="The audit worker, which runs audits")


@router.get("", responses={503: {"description": "RabbitMQ did not answer"}})
async def workers(request: Request, user: CurrentUser) -> Workers:
    broker: Broker = request.app.state.broker
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            ingest = await broker.consumers(INGEST_PAPER.name)
            audit = await broker.consumers(AUDIT_CHAPTER.name)
    except (BrokerUnavailable, TimeoutError):
        raise ApiError(
            503, "broker_unavailable", "The worker status is not available; try again later."
        ) from None
    return Workers(ingest=WorkerState(running=ingest > 0), audit=WorkerState(running=audit > 0))
