"""Connections from the agents to the MCP servers (TDD §4).

Each agent gets its own `McpToolset` with an explicit `tool_filter` (TDD §3.2).
The service token is sent on every request. The run's project and ablation
profile are sent as headers taken from the session state (`PROJECT_ID`,
`ABLATION_PROFILE`), never as tool arguments the model could change: a server
refuses a call for another project, and the profile switches retrieval
features off for the ablations. ADK opens one MCP session per distinct set of
headers, so one toolset serves every run of the worker.
"""

from collections.abc import Sequence

from citeguard_contracts import PROJECT_HEADER, AblationProfile
from citeguard_contracts.ablation import PROFILE_HEADER
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.tools.mcp_tool.mcp_session_manager import (
    CheckableMcpHttpClientFactory,
    StreamableHTTPConnectionParams,
)
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset

from app.pipeline.state import ABLATION_PROFILE, PROJECT_ID


class MissingScopeError(ValueError):
    """The session state does not say which project the run belongs to."""


def scope_headers(context: ReadonlyContext) -> dict[str, str]:
    """The project and profile headers for the session behind `context`. Without
    a project the call fails: an unscoped connection could read any project."""
    project = str(context.state.get(PROJECT_ID) or "").strip()
    if not project:
        raise MissingScopeError(f"the session state has no {PROJECT_ID!r}")
    profile = AblationProfile(context.state.get(ABLATION_PROFILE) or AblationProfile.FULL)
    return {PROJECT_HEADER: project, PROFILE_HEADER: profile.value}


def mcp_toolset(
    url: str,
    token: str,
    tool_filter: Sequence[str],
    httpx_client_factory: CheckableMcpHttpClientFactory | None = None,
) -> McpToolset:
    """A toolset on the server at `url` that exposes only `tool_filter`.
    `httpx_client_factory` is for tests that serve the MCP app in-process."""
    if not token:
        raise ValueError("the MCP service token must not be empty")
    if not tool_filter:
        raise ValueError("an agent's tool_filter must name its tools explicitly")
    params = StreamableHTTPConnectionParams(url=url, headers={"Authorization": f"Bearer {token}"})
    if httpx_client_factory is not None:
        params.httpx_client_factory = httpx_client_factory
    return McpToolset(
        connection_params=params, tool_filter=list(tool_filter), header_provider=scope_headers
    )
