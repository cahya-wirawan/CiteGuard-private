"""Who is calling: `CurrentUser` for routes that need a logged-in user, and
`OwnedProject` for routes under /projects/{project_id}."""

import re
import uuid
from typing import Annotated

from fastapi import Depends, Request
from pydantic import AfterValidator

from app.api.deps import SessionDep
from app.api.errors import ApiError
from app.auth.sessions import ACCESS_COOKIE
from app.auth.tokens import TokenExpired, TokenInvalid, TokenService
from app.db.models import Project, User
from app.db.repositories import ProjectRepository, UserRepository


def get_tokens(request: Request) -> TokenService:
    tokens: TokenService = request.app.state.tokens
    return tokens


TokensDep = Annotated[TokenService, Depends(get_tokens)]


async def get_current_user(request: Request, db: SessionDep, tokens: TokensDep) -> User:
    """401 `access_token_expired` tells the frontend to call POST /auth/refresh;
    401 `not_authenticated` tells it to show the login page."""
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        raise ApiError(401, "not_authenticated", "Log in to continue.")
    try:
        user_id = tokens.read_access_token(token)
    except TokenExpired:
        raise ApiError(401, "access_token_expired", "The session expired; refresh it.") from None
    except TokenInvalid:
        raise ApiError(401, "not_authenticated", "Log in to continue.") from None
    user = await UserRepository(db).get(user_id)
    if user is None:
        raise ApiError(401, "not_authenticated", "Log in to continue.")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def normalize_email(value: str) -> str:
    """Trimmed and lower-cased, with one @ and no spaces. No deliverability check:
    the demo account is researcher@citeguard.local, a special-use domain."""
    email = value.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", email) or len(email) > 254:
        raise ValueError("not an email address")
    return email


Email = Annotated[str, AfterValidator(normalize_email)]


async def require_project_owner(
    project_id: uuid.UUID, user: CurrentUser, db: SessionDep
) -> Project:
    """The project in the path, if the caller owns it (TDD §8). Every project-scoped
    route depends on this.

    A project that exists but belongs to someone else answers the same 404 as one
    that does not exist, so project IDs cannot be probed."""
    project = await ProjectRepository(db).get_for_owner(project_id, user.id)
    if project is None:
        raise ApiError(404, "project_not_found", "No such project.")
    return project


OwnedProject = Annotated[Project, Depends(require_project_owner)]
