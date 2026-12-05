"""Application factory. `app.main` builds the application from the environment;
tests call `create_app` with their own settings."""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from neo4j import AsyncGraphDatabase
from pydantic import ValidationError

import app as app_package
from app.api import (
    audits,
    discovery,
    files,
    graph,
    health,
    memories,
    papers,
    patches,
    projects,
    workers,
)
from app.api.errors import install_error_handlers
from app.api.limits import install_body_size_limit
from app.auth import routes as auth_routes
from app.auth.strategies import build_strategy
from app.auth.tokens import TokenService
from app.db.session import create_engine, create_session_factory
from app.graph.views import GraphViews
from app.messaging.broker import Broker
from app.settings import Settings
from app.tracing import Tracing

API_PREFIX = "/api/v1"


def create_app(settings: Settings, tracing: Tracing | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(api: FastAPI) -> AsyncIterator[None]:
        # The engine connects lazily, so the API starts even while the
        # database is still coming up; /health/ready reports it.
        # So does the RabbitMQ connection, on the first publish.
        engine = create_engine(settings.database_url)
        api.state.engine = engine
        api.state.sessions = create_session_factory(engine)
        broker = Broker(settings.rabbitmq_url)
        api.state.broker = broker
        # The knowledge graph, read-only (W3-08). The driver connects on first
        # use, and gives up quickly so that the graph views answer 503 rather
        # than hang while Neo4j is down; nothing else in the API needs it.
        driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_username, settings.neo4j_password.get_secret_value()),
            connection_timeout=5.0,
            connection_acquisition_timeout=10.0,
            max_transaction_retry_time=2.0,
        )
        api.state.graph = GraphViews(driver)
        try:
            yield
        finally:
            await driver.close()
            await broker.close()
            await engine.dispose()

    # The interactive documentation is for development only.
    docs = settings.environment == "development"
    api = FastAPI(
        title="CiteGuard API",
        version=app_package.__version__,
        lifespan=lifespan,
        docs_url=f"{API_PREFIX}/docs" if docs else None,
        redoc_url=None,
        openapi_url=f"{API_PREFIX}/openapi.json" if docs else None,
    )
    api.state.settings = settings
    # The LangFuse client, for the trace links in reports; None without tracing.
    api.state.tracing = tracing
    # Without JWT_SECRET_KEY (allowed in dev mode only), sessions are signed
    # with a per-process key and end when the API restarts.
    secret = settings.jwt_secret_value or secrets.token_urlsafe(32)
    api.state.tokens = TokenService(secret)
    strategy = build_strategy(settings, secret)
    install_error_handlers(api)
    strategy.install(api)
    # The largest body any route takes is a paper upload.
    install_body_size_limit(api, settings.paper_max_bytes + papers.FORM_OVERHEAD_BYTES)
    api.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        # Authentication uses HTTP-only cookies (TDD §8).
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type"],
    )

    v1 = APIRouter(prefix=API_PREFIX)
    v1.include_router(health.router)
    v1.include_router(projects.router)
    v1.include_router(papers.router)
    v1.include_router(discovery.router)
    v1.include_router(audits.router)
    v1.include_router(files.router)
    v1.include_router(patches.router)
    v1.include_router(memories.router)
    v1.include_router(graph.router)
    v1.include_router(workers.router)
    v1.include_router(
        auth_routes.build_router(strategy, secure=settings.environment == "production")
    )
    api.include_router(v1)
    return api


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        reasons = "\n".join(f"- {e['msg'].removeprefix('Value error, ')}" for e in error.errors())
        raise SystemExit(f"CiteGuard API refuses to start:\n{reasons}") from None
