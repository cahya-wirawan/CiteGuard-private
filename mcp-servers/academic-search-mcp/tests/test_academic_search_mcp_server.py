"""The academic-search-mcp server is built from the template: the done-when condition of
W1-11 (unauthenticated calls rejected, authenticated tools/list succeeds)."""

from academic_search_mcp import __version__
from academic_search_mcp.server import NAME, build_server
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
        names = {tool.name for tool in await client.list_tools()}
        assert names == {"lookup_paper_by_identifier", "search_candidate_citations"}
        assert client.server_info is not None
        assert (client.server_info.name, client.server_info.version) == (NAME, __version__)
