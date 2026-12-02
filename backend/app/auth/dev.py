"""AUTH_MODE=dev: local email and password accounts, hashed with Argon2id.

POST /api/v1/auth/dev/register and /login. Both start a cookie session.
The settings refuse this mode when ENVIRONMENT=production.
"""

from fastapi import APIRouter, FastAPI, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from app.api.deps import SessionDep
from app.api.errors import ApiError
from app.auth import sessions
from app.auth.deps import Email, TokensDep
from app.auth.passwords import hash_password, needs_rehash, verify_password
from app.auth.strategies import AuthConfig, UserOut
from app.db.models import User
from app.db.repositories import UserRepository
from app.settings import Settings

# The upper bound keeps a request from making Argon2 hash megabytes.
Password = Field(min_length=8, max_length=128)


class Registration(BaseModel):
    email: Email
    password: str = Password
    display_name: str | None = Field(default=None, max_length=100)


class Credentials(BaseModel):
    email: Email
    password: str = Field(max_length=128)


class DevPasswordStrategy:
    def __init__(self, settings: Settings) -> None:
        self.secure = settings.environment == "production"

    def config(self) -> AuthConfig:
        return AuthConfig(auth_mode="dev", login_url="/api/v1/auth/dev/login")

    def install(self, app: FastAPI) -> None:
        pass

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/dev")

        @router.post("/register", status_code=201)
        async def register(
            body: Registration, response: Response, db: SessionDep, tokens: TokensDep
        ) -> UserOut:
            users = UserRepository(db)
            if await users.get_by_email(body.email) is not None:
                raise ApiError(409, "duplicate_email", "This email is already registered.")
            try:
                user = await users.add(
                    User(
                        email=body.email,
                        display_name=body.display_name,
                        auth_provider="dev_local",
                        password_hash=hash_password(body.password),
                    )
                )
            except IntegrityError:  # registered concurrently
                raise ApiError(
                    409, "duplicate_email", "This email is already registered."
                ) from None
            session = await sessions.issue(db, tokens, user.id)
            await db.commit()
            sessions.set_cookies(response, session, self.secure)
            return UserOut.of(user)

        @router.post("/login")
        async def login(
            body: Credentials, response: Response, db: SessionDep, tokens: TokensDep
        ) -> UserOut:
            user = await UserRepository(db).get_by_email(body.email)
            # verify_password runs even for an unknown email, so timing reveals nothing.
            if not verify_password(user.password_hash if user else None, body.password):
                raise ApiError(401, "invalid_credentials", "Wrong email or password.")
            assert user is not None and user.password_hash is not None
            if needs_rehash(user.password_hash):
                user.password_hash = hash_password(body.password)
            session = await sessions.issue(db, tokens, user.id)
            await db.commit()
            sessions.set_cookies(response, session, self.secure)
            return UserOut.of(user)

        return router
