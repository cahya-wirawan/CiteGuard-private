"""Routes under /api/v1/auth that exist in both modes."""

from fastapi import APIRouter, Request, Response

from app.api.deps import SessionDep
from app.api.errors import ApiError
from app.auth import sessions
from app.auth.deps import CurrentUser, TokensDep
from app.auth.strategies import AuthConfig, AuthStrategy, UserOut


def build_router(strategy: AuthStrategy, secure: bool) -> APIRouter:
    router = APIRouter(prefix="/auth", tags=["auth"])

    @router.get("/config")
    async def config() -> AuthConfig:
        return strategy.config()

    @router.get("/me")
    async def me(user: CurrentUser) -> UserOut:
        return UserOut.of(user)

    @router.post("/refresh", status_code=204)
    async def refresh(
        request: Request, response: Response, db: SessionDep, tokens: TokensDep
    ) -> None:
        presented = request.cookies.get(sessions.REFRESH_COOKIE)
        if not presented:
            raise ApiError(401, "not_authenticated", "Log in to continue.")
        try:
            session = await sessions.rotate(db, tokens, presented)
        except sessions.RefreshRejected:
            await db.commit()  # keeps a reuse-triggered revocation
            raise ApiError(401, "not_authenticated", "Log in to continue.") from None
        await db.commit()
        sessions.set_cookies(response, session, secure)

    # Needs only the refresh cookie, so that a user whose access token has
    # expired can still log out. Always succeeds and always clears the cookies.
    @router.post("/logout", status_code=204)
    async def logout(request: Request, response: Response, db: SessionDep) -> None:
        presented = request.cookies.get(sessions.REFRESH_COOKIE)
        if presented:
            await sessions.revoke(db, presented)
            await db.commit()
        sessions.clear_cookies(response, secure)

    router.include_router(strategy.router())
    return router
