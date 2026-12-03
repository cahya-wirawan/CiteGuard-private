"""The request body size limit, enforced while the body is received.

FastAPI reads a multipart body, spooling files to disk, before the route runs,
so a size check in the route alone comes too late to stop a huge upload. This
middleware stops reading as soon as the body is known to be too large: at once
if Content-Length says so, otherwise when the received bytes pass the limit.

(FastAPI's own `max_body_size` answers with a plain-text 413 that bypasses the
error handlers; this one raises an error that ends as a problem document.)
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import problem_response


class BodyTooLarge(HTTPException):
    """An `HTTPException`, so FastAPI re-raises it from body parsing instead of
    turning it into a 400; its own handler renders the problem document."""

    def __init__(self, limit_mb: int) -> None:
        super().__init__(status_code=413, detail=f"The request body exceeds {limit_mb} MB.")


async def _body_too_large(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, BodyTooLarge)
    return problem_response(413, "body_too_large", exc.detail)


def install_body_size_limit(api: FastAPI, max_bytes: int) -> None:
    api.add_exception_handler(BodyTooLarge, _body_too_large)
    api.add_middleware(BodySizeLimit, max_bytes=max_bytes)


class BodySizeLimit:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = dict(scope["headers"]).get(b"content-length", b"")
        declared_too_large = length.isdigit() and int(length) > self.max_bytes
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            if declared_too_large:
                raise BodyTooLarge(self._limit_mb)
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise BodyTooLarge(self._limit_mb)
            return message

        await self.app(scope, limited_receive, send)

    @property
    def _limit_mb(self) -> int:
        return -(-self.max_bytes // (1024 * 1024))
