"""The corpus-rag-mcp server is built from the template: the done-when condition of
W1-11 (unauthenticated calls rejected, authenticated tools/list succeeds). Building
it needs neither the database nor LiteLLM: both are reached on the first call."""

import pytest
from citeguard_mcp import refuse_development_credentials
from corpus_rag_mcp import __version__
from corpus_rag_mcp.server import NAME, build_server, connection_secrets
from fastmcp.utilities.tests import asgi_server

TOKEN = "test-service-token"
SECRETS = ("DATABASE_URL", "POSTGRES_PASSWORD", "NEO4J_PASSWORD")


@pytest.mark.parametrize("unset", SECRETS)
def test_production_refuses_the_development_connections(
    monkeypatch: pytest.MonkeyPatch, unset: str
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://citeguard:pg-secret@postgres:5432/citeguard")
    monkeypatch.setenv("POSTGRES_PASSWORD", "lightrag-secret")
    monkeypatch.setenv("NEO4J_PASSWORD", "neo4j-secret")
    refuse_development_credentials(connection_secrets())
    # An unset variable falls back to the development default, which is refused.
    monkeypatch.delenv(unset)
    with pytest.raises(SystemExit, match=f"{unset} set explicitly"):
        refuse_development_credentials(connection_secrets())


async def test_unauthenticated_call_is_rejected() -> None:
    async with asgi_server(build_server(TOKEN)) as served, served.http_client() as http:
        response = await http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
    assert response.status_code == 401


async def test_authenticated_tools_list_succeeds() -> None:
    async with asgi_server(build_server(TOKEN)) as served, served.client(auth=TOKEN) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert set(tools) == {
            "search_paper_chunks",
            "query_lightrag_graph",
            "get_page_window",
            "get_paper_index_status",
        }
        assert all(tool.annotations and tool.annotations.read_only_hint for tool in tools.values())
        assert client.server_info is not None
        assert (client.server_info.name, client.server_info.version) == (NAME, __version__)
