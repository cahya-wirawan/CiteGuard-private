"""The error model: every error response is an RFC 9457 problem document.

    HTTP/1.1 404 Not Found
    Content-Type: application/problem+json

    {"type": "about:blank", "title": "Not Found", "status": 404,
     "detail": "Project not found", "code": "not_found"}

`code` is a stable, machine-readable name the frontend can switch on; `title`
and `detail` are for people. Validation errors add `errors`, one entry per
invalid field. Route code raises `ApiError`, or FastAPI's `HTTPException`.
"""

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

PROBLEM_MEDIA_TYPE = "application/problem+json"

logger = logging.getLogger(__name__)


class FieldError(BaseModel):
    loc: list[str | int]
    msg: str
    type: str


class Problem(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None
    code: str
    errors: list[FieldError] | None = None


class ApiError(Exception):
    """An expected error with a stable code, e.g. ApiError(409, "duplicate_email")."""

    def __init__(self, status: int, code: str, detail: str | None = None) -> None:
        super().__init__(detail or code)
        self.status = status
        self.code = code
        self.detail = detail


def _default_code(status: int) -> str:
    # 404 -> "not_found", 405 -> "method_not_allowed"
    return HTTPStatus(status).phrase.lower().replace(" ", "_").replace("-", "_")


def problem_response(
    status: int,
    code: str | None = None,
    detail: str | None = None,
    errors: list[FieldError] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    problem = Problem(
        title=HTTPStatus(status).phrase,
        status=status,
        detail=detail,
        code=code or _default_code(status),
        errors=errors,
    )
    return JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=status,
        headers=headers,
        media_type=PROBLEM_MEDIA_TYPE,
    )


async def _api_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return problem_response(exc.status, exc.code, exc.detail)


async def _http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 204 or exc.status_code == 304:
        # No body is allowed (e.g. 204 ends an audit's event stream for good).
        return Response(status_code=exc.status_code, headers=exc.headers)
    detail: str | None = exc.detail if isinstance(exc.detail, str) else None
    if detail == HTTPStatus(exc.status_code).phrase:
        detail = None  # Starlette's default detail only repeats the title.
    return problem_response(exc.status_code, detail=detail, headers=exc.headers)


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # The submitted values ("input") are left out on purpose: they may hold a password.
    errors = [
        FieldError(loc=list(error["loc"]), msg=error["msg"], type=error["type"])
        for error in exc.errors()
    ]
    return problem_response(422, "validation_failed", "The request is invalid.", errors)


async def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    # The client learns nothing about the failure; the log has the traceback.
    logger.exception("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return problem_response(500, "internal_error")


def install_error_handlers(app: FastAPI) -> None:
    handlers: dict[Any, Any] = {
        ApiError: _api_error,
        StarletteHTTPException: _http_error,
        RequestValidationError: _validation_error,
        Exception: _unhandled_error,
    }
    for exception, handler in handlers.items():
        app.add_exception_handler(exception, handler)
