"""Alembic environment: async engine, application tables in `public` only."""

import asyncio
import os
from logging.config import fileConfig

from alembic import context

# Importing the models registers every table on Base.metadata, and importing
# pgvector registers the `vector` type for reflection.
from app.db import models  # noqa: F401
from app.db.base import Base
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

# The development database of docker-compose.yml, as seen from the host.
DEFAULT_DATABASE_URL = "postgresql+asyncpg://citeguard:citeguard_dev@127.0.0.1:15432/citeguard"

config = context.config

# Tests configure logging themselves and pass `configure_logger = false`.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def database_url() -> str:
    """An explicit `sqlalchemy.url` (set by tests) wins over DATABASE_URL."""
    return (
        config.get_main_option("sqlalchemy.url")
        or os.environ.get("DATABASE_URL")
        or DEFAULT_DATABASE_URL
    )


def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting (`alembic upgrade head --sql`)."""
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=False,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # Autogenerate looks at `public` only. The `adk_sessions` and
        # `lightrag` schemas belong to ADK and LightRAG (TDD §6.3).
        include_schemas=False,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = database_url()
    engine = async_engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
