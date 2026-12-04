"""AUTH_MODE=prod: Google sign-in, OpenID Connect authorization code flow with PKCE.

GET /api/v1/auth/google/login redirects to Google. Authlib keeps the state,
nonce and PKCE verifier in a signed, 10-minute cookie scoped to the Google
routes, and on GET /callback checks the state, exchanges the code, and
verifies the ID token's signature and nonce. Users are created on first login,
keyed on the Google `sub`; Google must report the email as verified.

The browser is then sent to FRONTEND_URL with the session cookies set, or to
FRONTEND_URL/login?error=<code> if anything failed. W4-06 verifies it end to end:
`python -m app.auth.prod_check` checks a running API from outside, and a person
signs in with a real account (README, "Verifying production login").
"""

import logging
from typing import Any
from urllib.parse import urlencode

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import RedirectResponse
from starlette.middleware.sessions import SessionMiddleware

from app.api.deps import SessionDep
from app.auth import sessions
from app.auth.deps import TokensDep, normalize_email
from app.auth.strategies import AuthConfig
from app.db.models import User
from app.db.repositories import UserRepository
from app.settings import Settings

GOOGLE_DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"
OAUTH_COOKIE = "citeguard_oauth"
OAUTH_COOKIE_PATH = "/api/v1/auth/google"

logger = logging.getLogger(__name__)


class GoogleLoginFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class GoogleStrategy:
    def __init__(self, settings: Settings, secret: str) -> None:
        assert settings.google_client_id and settings.google_client_secret
        assert settings.google_redirect_uri
        self.settings = settings
        self.secret = secret
        self.secure = settings.environment == "production"
        self.oauth = OAuth()
        self.oauth.register(
            "google",
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret.get_secret_value(),
            server_metadata_url=GOOGLE_DISCOVERY_URL,
            client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
        )

    @property
    def client(self) -> Any:
        return self.oauth.create_client("google")

    def config(self) -> AuthConfig:
        return AuthConfig(auth_mode="prod", login_url="/api/v1/auth/google/login")

    def install(self, app: FastAPI) -> None:
        app.add_middleware(
            SessionMiddleware,
            secret_key=self.secret,
            session_cookie=OAUTH_COOKIE,
            max_age=600,
            path=OAUTH_COOKIE_PATH,
            same_site="lax",
            https_only=self.secure,
        )

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/google")

        @router.get("/login")
        async def login(request: Request) -> Any:
            return await self.client.authorize_redirect(request, self.settings.google_redirect_uri)

        @router.get("/callback")
        async def callback(request: Request, db: SessionDep, tokens: TokensDep) -> RedirectResponse:
            try:
                token = await self.client.authorize_access_token(request)
                user = await self.provision(db, token.get("userinfo") or {})
            except OAuthError as error:
                logger.warning("google login failed: %s", error.error)
                return self.fail("google_login_failed")
            except GoogleLoginFailed as error:
                return self.fail(error.code)
            session = await sessions.issue(db, tokens, user.id)
            await db.commit()
            response = RedirectResponse(self.settings.frontend_url, status_code=303)
            sessions.set_cookies(response, session, self.secure)
            return response

        return router

    async def provision(self, db: SessionDep, userinfo: dict[str, Any]) -> User:
        """The user for this Google account, created on first login."""
        subject = userinfo.get("sub")
        if not subject or userinfo.get("email_verified") is not True or not userinfo.get("email"):
            raise GoogleLoginFailed("email_not_verified")
        users = UserRepository(db)
        user = await users.get_by_external_sub(subject)
        if user is not None:
            return user
        email = normalize_email(userinfo["email"])
        if await users.get_by_email(email) is not None:
            # Never attach a Google identity to an existing account by email alone.
            raise GoogleLoginFailed("email_in_use")
        return await users.add(
            User(
                email=email,
                display_name=userinfo.get("name"),
                auth_provider="google",
                external_sub=subject,
            )
        )

    def fail(self, code: str) -> RedirectResponse:
        url = f"{self.settings.frontend_url.rstrip('/')}/login?{urlencode({'error': code})}"
        return RedirectResponse(url, status_code=303)
