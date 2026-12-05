"""The MCP server template over its real HTTP stack, in process (no port)."""

import json

import citeguard_mcp
import pytest
from citeguard_mcp import (
    ServiceTokenVerifier,
    create_server,
    load_token,
    refuse_development_credentials,
)
from fastmcp import FastMCP
from fastmcp.utilities.tests import asgi_server

TOKEN = "test-service-token"

# A raw MCP request, as a client sends it before it has a session.
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def build() -> FastMCP:
    server = create_server("test-mcp", "1.2.3", TOKEN)

    @server.tool
    def echo(text: str) -> str:
        """Return the text."""
        return text

    return server


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer wrong-token", f"Bearer {TOKEN}x", f"Basic {TOKEN}", TOKEN],
)
async def test_mcp_requests_without_the_token_are_rejected(authorization: str | None) -> None:
    headers = dict(MCP_HEADERS)
    if authorization is not None:
        headers["Authorization"] = authorization
    async with asgi_server(build()) as served, served.http_client() as http:
        response = await http.post("/mcp", json=INITIALIZE, headers=headers)
    assert response.status_code == 401
    assert "echo" not in response.text


async def test_authenticated_client_lists_and_calls_tools() -> None:
    async with asgi_server(build()) as served, served.client(auth=TOKEN) as client:
        tools = await client.list_tools()
        assert [tool.name for tool in tools] == ["echo"]
        result = await client.call_tool("echo", {"text": "hello"})
        assert result.data == "hello"


async def test_legacy_initialize_handshake_works() -> None:
    """ADK's McpToolset uses the MCP SDK client, which may open the session with
    the older `initialize` handshake instead of the newer discovery."""
    async with asgi_server(build()) as served, served.client(auth=TOKEN, mode="legacy") as client:
        assert client.initialize_result is not None
        assert client.initialize_result.server_info.name == "test-mcp"
        assert [tool.name for tool in await client.list_tools()] == ["echo"]


async def test_health_needs_no_token() -> None:
    async with asgi_server(build()) as served, served.http_client() as http:
        response = await http.get("/health")
    assert response.status_code == 200
    assert json.loads(response.text) == {"status": "ok", "service": "test-mcp", "version": "1.2.3"}


async def test_verifier_accepts_only_the_exact_token() -> None:
    verifier = ServiceTokenVerifier(TOKEN)
    assert await verifier.verify_token(TOKEN) is not None
    for wrong in ("", TOKEN[:-1], TOKEN + " ", TOKEN.upper()):
        assert await verifier.verify_token(wrong) is None
    with pytest.raises(ValueError):
        ServiceTokenVerifier("")


def test_server_refuses_to_start_without_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in (None, "", "   "):
        if value is None:
            monkeypatch.delenv("MCP_SERVICE_TOKEN", raising=False)
        else:
            monkeypatch.setenv("MCP_SERVICE_TOKEN", value)
        with pytest.raises(SystemExit, match="MCP_SERVICE_TOKEN"):
            load_token()
    monkeypatch.setenv("MCP_SERVICE_TOKEN", f"  {TOKEN}\n")
    assert load_token() == TOKEN


@pytest.mark.parametrize("token", ["dev_latex_token", "dev_corpus_token", "dev_academic_token"])
def test_production_refuses_a_development_token(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    # The compose file's fallbacks (`${LATEX_MCP_TOKEN:-dev_latex_token}`).
    monkeypatch.setenv("MCP_SERVICE_TOKEN", token)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert load_token() == token  # development: accepted
    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(SystemExit, match="MCP_SERVICE_TOKEN set explicitly"):
        load_token()
    monkeypatch.setenv("MCP_SERVICE_TOKEN", TOKEN)
    assert load_token() == TOKEN


def test_production_refuses_other_development_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secrets = {"DATABASE_URL": "postgresql://citeguard:citeguard_dev@postgres:5432/citeguard"}
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    refuse_development_credentials(secrets)
    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(SystemExit, match="DATABASE_URL"):
        refuse_development_credentials(secrets)
    refuse_development_credentials({"DATABASE_URL": "postgresql://citeguard:x9@postgres/citeguard"})


def test_package_has_a_version() -> None:
    assert citeguard_mcp.__version__
