"""Application factory. `app.main` builds the application from the environment;
tests call `create_app` with their own settings."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import ValidationError

import app as app_package
from app.api import health
from app.api.errors import install_error_handlers
from app.db.session import create_engine, create_session_factory
from app.settings import Settings

API_PREFIX = "/api/v1"


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(api: FastAPI) -> AsyncIterator[None]:
        # The engine connects lazily, so the API starts even while the
        # database is still coming up; /health/ready reports it.
        engine = create_engine(settings.database_url)
        api.state.engine = engine
        api.state.sessions = create_session_factory(engine)
        try:
            yield
        finally:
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
    install_error_handlers(api)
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
    api.include_router(v1)
    return api


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        reasons = "\n".join(f"- {e['msg'].removeprefix('Value error, ')}" for e in error.errors())
        raise SystemExit(f"CiteGuard API refuses to start:\n{reasons}") from None
