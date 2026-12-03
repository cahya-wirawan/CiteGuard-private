"""`evidence_retriever` (TDD §3.2, §5.3): the evidence for one claim.

An `LlmAgent` on the fast tier. It receives the `ClaimTask` that `cache_router`
hands on, searches the cited paper with corpus-rag-mcp and may consult the
knowledge graph. Its tools are fixed here, not passed in, so no caller can
widen them:

* corpus-rag-mcp: `search_paper_chunks`, `query_lightrag_graph`,
  `get_page_window`, `get_paper_index_status`;
* academic-search-mcp: `lookup_paper_by_identifier` only
  (`search_candidate_citations` belongs to `revision_patcher`).

**The evidence is what the tools returned, not what the model wrote.** An
`after_tool_callback` copies each `search_paper_chunks` result into
`temp:retrieved_chunks` and each `query_lightrag_graph` context into
`temp:graph_context`; the model's own reply is ignored. Only chunks of the
audited cite key are kept: a passage of another paper cannot support a claim
attributed to this one, and accepting it would hide a citation-key swap.
`get_page_window` and `lookup_paper_by_identifier` help the model aim its
searches, but their text is not evidence (a page has no chunk to cite, and an
abstract comes from an external API).

The agent is built for one ablation profile. `dense-only` leaves
`query_lightrag_graph` out of the tool list (corpus-rag-mcp also refuses it
under that profile's header), and a session whose profile differs from the one
the agent was built for fails instead of measuring the wrong configuration.
"""

from importlib.resources import files
from typing import Any, Final

from citeguard_contracts import AblationProfile, ChunkHit, GraphContext, switches
from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.base_llm import BaseLlm
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from pydantic import ValidationError

from app.agents.mcp import McpEndpoint, endpoint_toolset, tool_result
from app.agents.profile import check_profile
from app.pipeline.nodes import read_task
from app.pipeline.state import GRAPH_CONTEXT, RETRIEVED_CHUNKS, RETRIEVER_TOOL_CALLS

NAME: Final = "evidence_retriever"
SEARCH_TOOL: Final = "search_paper_chunks"
GRAPH_TOOL: Final = "query_lightrag_graph"
PAGE_TOOL: Final = "get_page_window"
STATUS_TOOL: Final = "get_paper_index_status"
LOOKUP_TOOL: Final = "lookup_paper_by_identifier"
CORPUS_TOOLS: Final = (SEARCH_TOOL, GRAPH_TOOL, PAGE_TOOL, STATUS_TOOL)
ACADEMIC_TOOLS: Final = (LOOKUP_TOOL,)
# Bounds per claim, so a confused model cannot loop or flood the judge.
MAX_TOOL_CALLS: Final = 8
MAX_CHUNKS: Final = 12
MAX_GRAPH_CONTEXTS: Final = 2
PROMPT: Final = files("app.agents").joinpath("prompts/evidence_retriever.md").read_text("utf-8")


def corpus_tools(profile: AblationProfile) -> tuple[str, ...]:
    """The corpus-rag-mcp tool filter under `profile`."""
    if switches(profile).graph_retrieval:
        return CORPUS_TOOLS
    return tuple(name for name in CORPUS_TOOLS if name != GRAPH_TOOL)


def retriever_toolsets(
    corpus: McpEndpoint, academic: McpEndpoint, profile: AblationProfile
) -> list[McpToolset]:
    """The retriever's two toolsets. The `unsanitized` judge gets the same."""
    return [
        endpoint_toolset(corpus, corpus_tools(profile)),
        endpoint_toolset(academic, ACADEMIC_TOOLS),
    ]


def _instruction(_: ReadonlyContext) -> str:
    return PROMPT


def _before_agent(profile: AblationProfile) -> Any:
    def start(callback_context: CallbackContext) -> types.Content | None:
        check_profile(callback_context.state, profile, NAME)
        callback_context.state[RETRIEVED_CHUNKS] = []
        callback_context.state[GRAPH_CONTEXT] = []
        callback_context.state[RETRIEVER_TOOL_CALLS] = 0
        return None

    return start


def _limit_tool_calls(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext
) -> dict[str, Any] | None:
    calls = int(tool_context.state.get(RETRIEVER_TOOL_CALLS) or 0)
    if calls >= MAX_TOOL_CALLS:
        return {"error": f"the budget of {MAX_TOOL_CALLS} tool calls is spent; reply now"}
    tool_context.state[RETRIEVER_TOOL_CALLS] = calls + 1
    return None


def _capture_evidence(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: Any
) -> dict[str, Any] | None:
    """Keeps what the corpus tools returned (module docstring). The response
    itself is passed on to the model unchanged."""
    if tool.name == SEARCH_TOOL:
        _keep_chunks(tool_context, tool_result(_as_mapping(tool_response)))
    elif tool.name == GRAPH_TOOL:
        _keep_graph(tool_context, tool_result(_as_mapping(tool_response)))
    return None


def _as_mapping(response: Any) -> dict[str, Any] | None:
    return response if isinstance(response, dict) else None


def _keep_chunks(tool_context: ToolContext, items: Any) -> None:
    if not isinstance(items, list):
        return
    wanted = read_task(tool_context.state).cite_key.strip().casefold()
    kept = [ChunkHit.model_validate(c) for c in tool_context.state.get(RETRIEVED_CHUNKS) or []]
    seen = {hit.chunk_id for hit in kept}
    for item in items:
        try:
            hit = ChunkHit.model_validate(item)
        except ValidationError:
            continue
        if hit.cite_key.strip().casefold() != wanted or hit.chunk_id in seen:
            continue
        if len(kept) >= MAX_CHUNKS:
            break
        kept.append(hit)
        seen.add(hit.chunk_id)
    tool_context.state[RETRIEVED_CHUNKS] = [hit.model_dump(mode="json") for hit in kept]


def _keep_graph(tool_context: ToolContext, value: Any) -> None:
    try:
        graph = GraphContext.model_validate(value)
    except ValidationError:
        return
    contexts = [str(text) for text in tool_context.state.get(GRAPH_CONTEXT) or []]
    if graph.context.strip() and graph.context not in contexts:
        contexts = (contexts + [graph.context])[:MAX_GRAPH_CONTEXTS]
    tool_context.state[GRAPH_CONTEXT] = contexts


def build_evidence_retriever(
    model: BaseLlm,
    corpus: McpEndpoint,
    academic: McpEndpoint,
    profile: AblationProfile = AblationProfile.FULL,
) -> LlmAgent:
    """The agent. `model` is `litellm_model(settings.model_fast, …)` in the worker."""
    return LlmAgent(
        name=NAME,
        description="Retrieves the passages of the cited paper that bear on one claim.",
        model=model,
        instruction=_instruction,
        tools=list(retriever_toolsets(corpus, academic, profile)),
        before_agent_callback=_before_agent(profile),
        before_tool_callback=_limit_tool_calls,
        after_tool_callback=_capture_evidence,
        include_contents="none",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )
