"""Health endpoints, public and without authentication.

- `GET /api/v1/health`: the process is up. Touches nothing else, so it suits a
  container health check.
- `GET /api/v1/health/ready`: the API can serve requests, i.e. the database
  and RabbitMQ answer. 503 otherwise.
"""

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

import app

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/health", tags=["health"])

READY_TIMEOUT_SECONDS = 3.0


class Health(BaseModel):
    status: Literal["ok"] = "ok"
    version: str


class Readiness(BaseModel):
    status: Literal["ok", "unavailable"]
    checks: dict[str, Literal["ok", "unavailable"]]


@router.get("")
async def health() -> Health:
    return Health(version=app.__version__)


@router.get("/ready", responses={503: {"model": Readiness}})
async def ready(request: Request) -> JSONResponse:
    database: Literal["ok", "unavailable"] = "ok"
    try:
        async with asyncio.timeout(READY_TIMEOUT_SECONDS):
            async with request.app.state.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
    except Exception:
        # Logged, not returned: the error text could reveal hosts or credentials.
        logger.warning("readiness: database unavailable", exc_info=True)
        database = "unavailable"
    rabbitmq: Literal["ok", "unavailable"] = "unavailable"
    try:
        async with asyncio.timeout(READY_TIMEOUT_SECONDS):
            if await request.app.state.broker.ping():
                rabbitmq = "ok"
    except TimeoutError:
        logger.warning("readiness: RabbitMQ did not answer in time")
    checks: dict[str, Literal["ok", "unavailable"]] = {"database": database, "rabbitmq": rabbitmq}
    status: Literal["ok", "unavailable"] = (
        "ok" if all(v == "ok" for v in checks.values()) else "unavailable"
    )
    body = Readiness(status=status, checks=checks)
    return JSONResponse(body.model_dump(), status_code=200 if status == "ok" else 503)
