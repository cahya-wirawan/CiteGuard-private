"""The latex-mcp server is built from the template: the done-when condition of
W1-11 (unauthenticated calls rejected, authenticated tools/list succeeds)."""

import shutil
from pathlib import Path

import pytest
from citeguard_contracts import PROJECT_HEADER
from fastmcp.exceptions import ToolError
from fastmcp.utilities.tests import asgi_server
from latex_mcp import __version__
from latex_mcp.server import NAME, build_server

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
        assert names == {
            "parse_latex_section",
            "resolve_bibtex_key",
            "read_latex_lines",
            "generate_latex_diff",
        }
        assert client.server_info is not None
        assert (client.server_info.name, client.server_info.version) == (NAME, __version__)


async def test_project_header_binds_the_connection_to_one_project(tmp_path: Path) -> None:
    project = tmp_path / "projects" / "0190a5f1-0000-7000-8000-000000000001"
    shutil.copytree(Path(__file__).parent / "fixtures" / "sample", project)
    server = build_server(TOKEN, projects_root=tmp_path / "projects")
    args = {"file_path": "chapters/related-work.tex"}
    async with (
        asgi_server(server) as served,
        served.client(auth=TOKEN, headers={PROJECT_HEADER: project.name}) as client,
    ):
        result = await client.call_tool("parse_latex_section", {"project_id": project.name, **args})
        assert result.structured_content is not None
        with pytest.raises(ToolError, match="not the project of this audit run"):
            await client.call_tool("parse_latex_section", {"project_id": "other", **args})
        with pytest.raises(ToolError, match="not the project of this audit run"):
            await client.call_tool(
                "resolve_bibtex_key",
                {"project_id": "other", "bib_path": "references.bib", "cite_key": "marsh2022"},
            )
