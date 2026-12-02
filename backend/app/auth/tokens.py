"""Access tokens (signed JWTs) and refresh tokens (random strings, stored hashed)."""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

ACCESS_TOKEN_TTL = timedelta(minutes=15)  # TDD §8
REFRESH_TOKEN_TTL = timedelta(days=14)
ALGORITHM = "HS256"
ISSUER = "citeguard"


class TokenExpired(Exception):
    pass


class TokenInvalid(Exception):
    pass


@dataclass(frozen=True)
class TokenService:
    secret: str

    def create_access_token(self, user_id: uuid.UUID, now: datetime | None = None) -> str:
        issued = now or datetime.now(UTC)
        claims = {
            "sub": str(user_id),
            "iss": ISSUER,
            "typ": "access",
            "iat": issued,
            "exp": issued + ACCESS_TOKEN_TTL,
        }
        return jwt.encode(claims, self.secret, algorithm=ALGORITHM)

    def read_access_token(self, token: str) -> uuid.UUID:
        """The user ID. Raises TokenExpired or TokenInvalid."""
        try:
            claims = jwt.decode(
                token,
                self.secret,
                algorithms=[ALGORITHM],
                issuer=ISSUER,
                options={"require": ["sub", "iss", "iat", "exp"]},
            )
        except jwt.ExpiredSignatureError as error:
            raise TokenExpired from error
        except jwt.InvalidTokenError as error:
            raise TokenInvalid from error
        if claims.get("typ") != "access":
            raise TokenInvalid("not an access token")
        try:
            return uuid.UUID(claims["sub"])
        except ValueError as error:
            raise TokenInvalid from error


def new_refresh_token() -> str:
    """256 random bits, URL-safe."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    # A plain hash is enough: the token is random, so there is nothing to guess.
    return hashlib.sha256(token.encode()).hexdigest()
