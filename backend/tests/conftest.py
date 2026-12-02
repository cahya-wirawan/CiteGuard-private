"""Fixtures for tests that need a real PostgreSQL 18 with pgvector.

Each test gets an empty, throwaway database on the server that DATABASE_URL
points to (default: the development database of docker-compose.yml, started
with `docker compose up -d --wait postgres`). Without a reachable server the
tests are skipped locally and fail in CI.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from app.db.session import create_engine, create_session_factory, database_url
from app.settings import Settings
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


# Variables the API settings read. DATABASE_URL is not cleared: the database
# fixtures above use it to find the server.
API_ENVIRONMENT = [name.upper() for name in Settings.model_fields if name != "database_url"]


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """No API setting comes from the developer's shell or the CI runner."""
    for name in API_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch
