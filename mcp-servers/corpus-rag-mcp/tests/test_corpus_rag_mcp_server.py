"""The corpus-rag-mcp server is built from the template: the done-when condition of
W1-11 (unauthenticated calls rejected, authenticated tools/list succeeds). Building
it needs neither the database nor LiteLLM: both are reached on the first call."""

from corpus_rag_mcp import __version__
from corpus_rag_mcp.server import NAME, build_server
from fastmcp.utilities.tests import asgi_server

TOKEN = "test-service-token"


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
