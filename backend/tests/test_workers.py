"""Whether the workers are running (`GET /api/v1/workers`), against a real
RabbitMQ: a worker is running when its command queue has a consumer."""

import asyncio
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import aio_pika
import pytest
from app.factory import create_app
from app.messaging.topology import INGEST_PAPER, declare_topology
from app.settings import Settings
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.engine import URL

pytestmark = pytest.mark.usefixtures("clean_env")

UNREACHABLE_MQ = "amqp://citeguard:x@127.0.0.1:1/"


def build(database: URL, rabbitmq_url: str, storage: Path) -> TestClient:
    settings = Settings(
        database_url=database.render_as_string(hide_password=False),
        rabbitmq_url=rabbitmq_url,
        paper_storage_dir=storage,
        jwt_secret_key=SecretStr("s" * 40),
    )
    return TestClient(create_app(settings))


def login(api: TestClient) -> None:
    response = api.post(
        "/api/v1/auth/dev/register",
        json={"email": "alice@example.org", "password": "correct horse"},
    )
    assert response.status_code == 201, response.text


async def ignore(message: aio_pika.abc.AbstractIncomingMessage) -> None:
    await message.nack(requeue=True)


@contextmanager
def consuming(url: str, queue: str) -> Iterator[None]:
    """A consumer on `queue`, as a worker holds one, until the block ends."""
    started, stop = threading.Event(), threading.Event()
    failure: list[BaseException] = []

    async def run() -> None:
        connection = await aio_pika.connect_robust(url)
        async with connection:
            channel = await connection.channel()
            await declare_topology(channel)
            declared = await channel.get_queue(queue)
            await declared.consume(ignore)
            started.set()
            while not stop.is_set():
                await asyncio.sleep(0.05)

    def target() -> None:
        try:
            asyncio.run(run())
        except BaseException as error:
            failure.append(error)
            started.set()

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    assert started.wait(10) and not failure, failure
    try:
        yield
    finally:
        stop.set()
        thread.join(10)


def test_a_worker_is_running_while_its_queue_has_a_consumer(
    migrated_database: URL, rabbitmq: str, tmp_path: Path
) -> None:
    with build(migrated_database, rabbitmq, tmp_path) as api:
        assert api.get("/api/v1/workers").status_code == 401
        login(api)
        # Before anything was published: the topology is declared on the way.
        response = api.get("/api/v1/workers")
        assert response.status_code == 200, response.text
        assert response.json() == {"ingest": {"running": False}, "audit": {"running": False}}

        with consuming(rabbitmq, INGEST_PAPER.name):
            response = api.get("/api/v1/workers")
            assert response.json() == {"ingest": {"running": True}, "audit": {"running": False}}

        # A stopped worker is gone as soon as RabbitMQ has dropped its consumer
        # with the connection, which for a quorum queue takes a moment.
        for _ in range(50):
            if api.get("/api/v1/workers").json()["ingest"] == {"running": False}:
                break
            time.sleep(0.1)
        else:
            pytest.fail("the stopped worker is still reported as running")


def test_without_rabbitmq_the_status_is_unavailable(migrated_database: URL, tmp_path: Path) -> None:
    with build(migrated_database, UNREACHABLE_MQ, tmp_path) as api:
        login(api)
        response = api.get("/api/v1/workers")
    assert response.status_code == 503
    assert response.json()["code"] == "broker_unavailable"
    assert "127.0.0.1" not in response.text
