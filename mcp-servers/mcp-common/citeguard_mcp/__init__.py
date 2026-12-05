"""The template every CiteGuard MCP server is built from (TDD §4).

- FastMCP over Streamable HTTP at `/mcp`.
- Every MCP request needs `Authorization: Bearer <MCP_SERVICE_TOKEN>`; one token
  per server, compared in constant time. Without a token the server refuses to start,
  and with `ENVIRONMENT=production` it also refuses the compose file's development
  token (`refuse_development_credentials`, for a server's other secrets too).
- `GET /health` answers without a token, for the container health check.

A server module builds its tools onto `create_server(...)` and runs `serve(...)`.
"""

from importlib.metadata import version

from citeguard_mcp.server import (
    MCP_PATH,
    ServiceTokenVerifier,
    create_server,
    load_token,
    refuse_development_credentials,
    serve,
)

__version__ = version("citeguard-mcp-common")

__all__ = [
    "MCP_PATH",
    "ServiceTokenVerifier",
    "__version__",
    "create_server",
    "load_token",
    "refuse_development_credentials",
    "serve",
]
