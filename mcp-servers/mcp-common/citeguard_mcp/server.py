"""Server construction, service-token auth and the HTTP entry point."""

import hmac
import os
from collections.abc import Mapping

from citeguard_contracts.deployment import production_problems
from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, TokenVerifier
from starlette.requests import Request
from starlette.responses import JSONResponse

from citeguard_mcp.tracing import start_tracing

MCP_PATH = "/mcp"
TOKEN_VARIABLE = "MCP_SERVICE_TOKEN"


class ServiceTokenVerifier(TokenVerifier):
    """Accepts exactly one shared service token. The comparison takes the same time
    however much of a wrong token matches."""

    def __init__(self, token: str) -> None:
        if not token:
            raise ValueError("the service token must not be empty")
        super().__init__()
        self._token = token.encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        if not hmac.compare_digest(token.encode(), self._token):
            return None
        return AccessToken(token=token, client_id="citeguard-service", scopes=[])


def refuse_development_credentials(values: Mapping[str, str | None]) -> None:
    """SystemExit when ENVIRONMENT=production and one of `values` (name → value)
    is still a development credential of docker-compose.yml (TDD §10.1)."""
    problems = production_problems(os.environ.get("ENVIRONMENT"), values)
    if problems:
        raise SystemExit("; ".join(problems))


def load_token() -> str:
    """MCP_SERVICE_TOKEN, or SystemExit: a server never starts without auth, nor
    with a development token in production."""
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not token:
        raise SystemExit(
            f"{TOKEN_VARIABLE} is not set; the MCP server refuses to start without it."
        )
    refuse_development_credentials({TOKEN_VARIABLE: token})
    return token


def create_server(name: str, version: str, token: str, instructions: str | None = None) -> FastMCP:
    """A FastMCP server with service-token auth and an unauthenticated /health."""
    server = FastMCP(
        name=name, version=version, instructions=instructions, auth=ServiceTokenVerifier(token)
    )

    # FastMCP never puts custom routes behind the auth provider.
    @server.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": name, "version": version})

    return server


def serve(server: FastMCP, port: int) -> None:
    """Run the server over Streamable HTTP on all interfaces: in Compose it is
    reachable only on the internal network (TDD §11.3). With LangFuse keys set,
    its tool calls join the caller's trace (`citeguard_mcp.tracing`)."""
    start_tracing(release=server.version or "unknown")
    server.run(
        transport="http",
        host="0.0.0.0",  # noqa: S104 - inside the container, behind the internal network
        port=port,
        path=MCP_PATH,
        show_banner=False,
    )
