"""Fixtures for tests that need a real PostgreSQL 18 with pgvector, RabbitMQ or Neo4j.

Each test gets an empty, throwaway database on the server that DATABASE_URL
points to (default: the development database of docker-compose.yml, started
with `docker compose up -d --wait postgres`), and an empty, throwaway RabbitMQ
virtual host on the broker that RABBITMQ_URL points to (default: the
development broker, whose management API is on RABBITMQ_MGMT_HOST_PORT, 15672).
Neo4j Community has a single database, so a test that writes to it gets the
`neo4j` fixture and registers each workspace it uses; the fixture deletes those
workspaces' nodes and LightRAG's indexes afterwards (server: NEO4J_URI, default
the development Neo4j on bolt://127.0.0.1:7687).
Without a reachable server the tests are skipped locally and fail in CI.
"""

import asyncio
import contextlib
import importlib.util
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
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

# The knowledge-graph tests need the backend's `graph` extra (`uv sync
# --all-packages --extra graph`, as CI installs). Without it they are left out
# locally; in CI a missing extra fails the run instead.
collect_ignore = (
    [] if importlib.util.find_spec("lightrag") or os.environ.get("CI") else ["test_graph.py"]
)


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


DEV_NEO4J_URI = "bolt://127.0.0.1:7687"
DEV_NEO4J_PASSWORD = "citeguard_neo4j_dev"


@dataclass
class Neo4jServer:
    uri: str
    username: str
    password: str
    driver: Any
    workspaces: list[str] = field(default_factory=list)

    def workspace(self) -> str:
        """A fresh workspace name in the projects' format, removed after the test."""
        name = f"p{uuid.uuid4().hex}"
        self.workspaces.append(name)
        return name


@pytest.fixture
async def neo4j() -> AsyncIterator[Neo4jServer]:
    """The Neo4j server; the registered workspaces are deleted after the test."""
    from neo4j import AsyncGraphDatabase
    from neo4j.exceptions import Neo4jError, ServiceUnavailable

    uri = os.environ.get("NEO4J_URI") or DEV_NEO4J_URI
    username = os.environ.get("NEO4J_USERNAME") or "neo4j"
    password = os.environ.get("NEO4J_PASSWORD") or DEV_NEO4J_PASSWORD
    driver = AsyncGraphDatabase.driver(uri, auth=(username, password))
    try:
        await asyncio.wait_for(driver.verify_connectivity(), timeout=10)
    except (OSError, ServiceUnavailable, Neo4jError, TimeoutError) as error:
        await driver.close()
        if os.environ.get("CI"):
            raise
        pytest.skip(f"Neo4j is not reachable at {uri} ({error})")
    server = Neo4jServer(uri, username, password, driver)
    try:
        yield server
    finally:
        if server.workspaces:
            await driver.execute_query(
                "MATCH (n) WHERE n.workspace IN $names DETACH DELETE n", names=server.workspaces
            )
            for name in server.workspaces:
                # LightRAG labels its entities with the workspace name.
                await driver.execute_query(f"MATCH (n:`{name}`) DETACH DELETE n")
            records, _, _ = await driver.execute_query(
                "SHOW INDEXES YIELD name, labelsOrTypes "
                "WHERE any(label IN coalesce(labelsOrTypes, []) WHERE label IN $names) "
                "RETURN name",
                names=server.workspaces,
            )
            for record in records:
                await driver.execute_query(f"DROP INDEX `{record['name']}` IF EXISTS")
        await driver.close()


# Variables the API settings read. DATABASE_URL, RABBITMQ_URL and the NEO4J_*
# connection are not cleared: the fixtures above use them to find the servers.
SERVERS = ("database_url", "rabbitmq_url", "neo4j_uri", "neo4j_username", "neo4j_password")
API_ENVIRONMENT = [name.upper() for name in Settings.model_fields if name not in SERVERS]


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """No API setting comes from the developer's shell or the CI runner."""
    for name in API_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch
