"""The cookie session that every strategy ends in (TDD §8).

Two HTTP-only cookies:

- `access_token`: a 15-minute JWT, sent to every API path.
- `refresh_token`: a random 14-day token, sent only to `/api/v1/auth`, where
  `POST /refresh` exchanges it for a new pair. The old one is revoked on use.

Presenting a refresh token that was already revoked means it was copied or
the client raced itself; every session of that user is then revoked.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tokens import (
    ACCESS_TOKEN_TTL,
    REFRESH_TOKEN_TTL,
    TokenService,
    hash_refresh_token,
    new_refresh_token,
)
from app.db.models import RefreshToken
from app.db.repositories import RefreshTokenRepository

ACCESS_COOKIE = "access_token"
REFRESH_COOKIE = "refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth"


@dataclass(frozen=True)
class IssuedSession:
    user_id: uuid.UUID
    access_token: str
    refresh_token: str


class RefreshRejected(Exception):
    """The refresh token is unknown, expired or revoked."""


async def issue(db: AsyncSession, tokens: TokenService, user_id: uuid.UUID) -> IssuedSession:
    refresh = new_refresh_token()
    await RefreshTokenRepository(db).add(
        RefreshToken(
            user_id=user_id,
            token_hash=hash_refresh_token(refresh),
            expires_at=datetime.now(UTC) + REFRESH_TOKEN_TTL,
        )
    )
    return IssuedSession(user_id, tokens.create_access_token(user_id), refresh)


async def rotate(db: AsyncSession, tokens: TokenService, refresh: str) -> IssuedSession:
    """Revoke the presented refresh token and issue a new pair. Raises RefreshRejected.

    The caller commits even when this raises: revoking a reused token's
    whole family must persist."""
    repository = RefreshTokenRepository(db)
    stored = await repository.get_by_hash(hash_refresh_token(refresh), for_update=True)
    if stored is None:
        raise RefreshRejected("unknown refresh token")
    if stored.revoked_at is not None:
        await repository.revoke_all_for_user(stored.user_id)
        raise RefreshRejected("refresh token reused")
    if stored.expires_at <= datetime.now(UTC):
        raise RefreshRejected("refresh token expired")
    await repository.revoke(stored.id)
    return await issue(db, tokens, stored.user_id)


async def revoke(db: AsyncSession, refresh: str) -> None:
    repository = RefreshTokenRepository(db)
    stored = await repository.get_by_hash(hash_refresh_token(refresh))
    if stored is not None:
        await repository.revoke(stored.id)


def set_cookies(response: Response, session: IssuedSession, secure: bool) -> None:
    response.set_cookie(
        ACCESS_COOKIE,
        session.access_token,
        max_age=int(ACCESS_TOKEN_TTL.total_seconds()),
        path="/",
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        session.refresh_token,
        max_age=int(REFRESH_TOKEN_TTL.total_seconds()),
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=secure,
        samesite="lax",
    )


def clear_cookies(response: Response, secure: bool) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/", httponly=True, secure=secure, samesite="lax")
    response.delete_cookie(
        REFRESH_COOKIE, path=REFRESH_COOKIE_PATH, httponly=True, secure=secure, samesite="lax"
    )
