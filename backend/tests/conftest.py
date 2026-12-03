"""Fixtures for tests that need a real PostgreSQL 18 with pgvector, or RabbitMQ.

Each test gets an empty, throwaway database on the server that DATABASE_URL
points to (default: the development database of docker-compose.yml, started
with `docker compose up -d --wait postgres`), and an empty, throwaway RabbitMQ
virtual host on the broker that RABBITMQ_URL points to (default: the
development broker, whose management API is on RABBITMQ_MGMT_HOST_PORT, 15672).
Without a reachable server the tests are skipped locally and fail in CI.
"""

import asyncio
import contextlib
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import asyncpg
import httpx
import pytest
from alembic import command
from alembic.config import Config
from app.db.session import create_engine, create_session_factory, database_url
from app.settings import DEFAULT_RABBITMQ_URL, Settings
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

BACKEND = Path(__file__).resolve().parents[1]


def _execute(url: URL, sql: str) -> None:
    async def run() -> None:
        connection = await asyncpg.connect(
            host=url.host,
            port=url.port,
            user=url.username,
            password=url.password,
            database=url.database,
            timeout=5,
        )
        try:
            await connection.execute(sql)
        finally:
            await connection.close()

    asyncio.run(run())


@pytest.fixture
def database() -> Iterator[URL]:
    """An empty database, dropped after the test."""
    server = make_url(database_url())
    try:
        _execute(server, "SELECT 1")
    except (OSError, asyncpg.PostgresError, TimeoutError) as error:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"PostgreSQL is not reachable at {server.host}:{server.port} ({error})")
    name = f"citeguard_test_{uuid.uuid4().hex[:12]}"
    _execute(server, f'CREATE DATABASE "{name}"')
    try:
        yield server.set(database=name)
    finally:
        _execute(server, f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def alembic_config(database: URL) -> Config:
    """Alembic pointed at the throwaway database."""
    config = Config(BACKEND / "alembic.ini")
    # "%" is the interpolation character of the ini format.
    config.set_main_option(
        "sqlalchemy.url", database.render_as_string(hide_password=False).replace("%", "%%")
    )
    config.attributes["configure_logger"] = False
    return config


@pytest.fixture
def migrated_database(database: URL, alembic_config: Config) -> URL:
    """The throwaway database at the latest migration."""
    command.upgrade(alembic_config, "head")
    return database


@pytest.fixture
async def sessions(migrated_database: URL) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A session factory for the migrated database, configured as in production."""
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
def rabbitmq() -> Iterator[str]:
    """The AMQP URL of an empty virtual host, deleted after the test."""
    server = urlsplit(os.environ.get("RABBITMQ_URL") or DEFAULT_RABBITMQ_URL)
    user, password = unquote(server.username or ""), unquote(server.password or "")
    port = os.environ.get("RABBITMQ_MGMT_HOST_PORT") or "15672"
    vhost = f"citeguard_test_{uuid.uuid4().hex[:12]}"
    http = httpx.Client(
        base_url=f"http://{server.hostname}:{port}/api", auth=(user, password), timeout=5
    )
    with http:
        try:
            http.put(f"/vhosts/{vhost}").raise_for_status()
            http.put(
                f"/permissions/{vhost}/{quote(user, safe='')}",
                json={"configure": ".*", "write": ".*", "read": ".*"},
            ).raise_for_status()
        except httpx.HTTPError as error:
            with contextlib.suppress(httpx.HTTPError):
                http.delete(f"/vhosts/{vhost}")
            if os.environ.get("CI"):
                raise
            pytest.skip(f"RabbitMQ management is not usable at {server.hostname}:{port} ({error})")
        try:
            yield urlunsplit(server._replace(path=f"/{vhost}"))
        finally:
            http.delete(f"/vhosts/{vhost}")


# Variables the API settings read. DATABASE_URL and RABBITMQ_URL are not
# cleared: the fixtures above use them to find the servers.
API_ENVIRONMENT = [
    name.upper() for name in Settings.model_fields if name not in ("database_url", "rabbitmq_url")
]


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """No API setting comes from the developer's shell or the CI runner."""
    for name in API_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch
