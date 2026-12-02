"""Engine and session factory.

Repositories take an `AsyncSession` and never commit: the caller owns the
transaction, so several repository calls can form one unit of work.

    engine = create_engine()
    sessions = create_session_factory(engine)
    async with sessions() as session, session.begin():
        project = await ProjectRepository(session).add(Project(...))
"""

import os

from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# The development database of docker-compose.yml, as seen from the host.
DEFAULT_DATABASE_URL = "postgresql+asyncpg://citeguard:citeguard_dev@127.0.0.1:15432/citeguard"


def database_url() -> str:
    return os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL


def create_engine(url: str | URL | None = None) -> AsyncEngine:
    return create_async_engine(url or database_url(), pool_pre_ping=True)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay readable after commit. Under asyncio
    # an expired attribute would need an implicit query, which is not allowed.
    return async_sessionmaker(engine, expire_on_commit=False)
