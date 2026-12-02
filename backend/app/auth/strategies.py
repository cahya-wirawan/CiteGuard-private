"""The strategy interface (TDD §8). AUTH_MODE selects exactly one strategy, and
only that strategy's routes are mounted: the other mode's routes do not exist,
so they answer 404."""

import uuid
from typing import Literal, Protocol

from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, Field

from app.db.models import User
from app.settings import Settings


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str | None
    auth_provider: Literal["dev_local", "google"]

    @classmethod
    def of(cls, user: User) -> "UserOut":
        return cls(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            auth_provider=user.auth_provider,  # type: ignore[arg-type]
        )


class AuthConfig(BaseModel):
    """What the frontend needs to render the login page."""

    auth_mode: Literal["dev", "prod"]
    login_url: str = Field(description="POST target in dev mode, browser redirect in prod mode")


class AuthStrategy(Protocol):
    def config(self) -> AuthConfig: ...

    def router(self) -> APIRouter:
        """Routes under /api/v1/auth for this mode only."""
        ...

    def install(self, app: FastAPI) -> None:
        """Middleware the strategy needs, if any."""
        ...


def build_strategy(settings: Settings, secret: str) -> AuthStrategy:
    # Imported here so that each mode loads only its own code.
    if settings.auth_mode == "dev":
        from app.auth.dev import DevPasswordStrategy

        return DevPasswordStrategy(settings)
    from app.auth.google import GoogleStrategy

    return GoogleStrategy(settings, secret)
