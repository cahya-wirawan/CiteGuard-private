"""`mono_auditor`: the single agent of the `mono` profile (EVALUATION.md, Q2; W3-09).

The orchestration ablation's control. One `LlmAgent` on the strong tier holds
every MCP tool of the per-claim workflow's agents and does their work in one
turn: it searches the cited paper, decides, quotes and, for a claim it does not
find supported, reads the claim's lines and asks for a diff. What `mono` takes
away is the orchestration: there is no `quote_verifier` (so no retries and no
check that the quote is in the evidence), no separate patcher with its own
decision, and no zero-tool judge.

Everything else stays as in `full`, so the ablation changes one factor:

* **Constrained output.** `output_schema=ClaimVerificationVerdict`; an answer
  ADK's schema check would reject is kept under `MONO_OUTPUT` for
  `mono_finisher` (app.pipeline.mono) to count as a schema failure.
* **Sanitized tool results.** The corpus and academic tools' results reach the
  model through `sanitize_text`, as evidence reaches the judge in `full`; the
  `unsanitized` ablation is a different profile.
* **The patcher's limits.** latex-mcp calls are pinned to the claim's project,
  file and lines, and the diff and candidate papers are copied from the tool
  results (`keep_diff`, `keep_candidates`), never written by the model.
* **Tool budget.** At most `MAX_TOOL_CALLS`, the retriever's and the patcher's
  budgets together.

Without a decision step, the patch recommends the first `MAX_RECOMMENDED`
candidates that `search_candidate_citations` returned.
"""

from importlib.resources import files
from typing import Any, Final

from citeguard_contracts import AblationProfile, ClaimVerificationVerdict, switches
from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.adk.tools.tool_context import ToolContext

# The validation ADK applies to a final answer under `output_schema`.
from google.adk.utils._schema_utils import validate_schema
from google.genai import types
from pydantic import ValidationError

from app.agents import evidence_retriever as retriever
from app.agents import revision_patcher as patcher
from app.agents.mcp import McpEndpoint, endpoint_toolset, tool_result
from app.agents.profile import check_profile
from app.pipeline.nodes import read_task
from app.pipeline.sanitizer import sanitize_text
from app.pipeline.state import (
    MONO_OUTPUT,
    MONO_TOOL_CALLS,
    PATCH_CANDIDATES,
    PATCH_DIFF,
    ClaimTask,
)

NAME: Final = "mono_auditor"
ACADEMIC_TOOLS: Final = (retriever.LOOKUP_TOOL, patcher.CANDIDATES_TOOL)
MAX_TOOL_CALLS: Final = retriever.MAX_TOOL_CALLS + patcher.MAX_TOOL_CALLS
PROMPT: Final = files("app.agents").joinpath("prompts/mono_auditor.md").read_text("utf-8")


def mono_tools(profile: AblationProfile) -> dict[str, tuple[str, ...]]:
    """The tool filter per server: the union of the per-claim agents' tools."""
    return {
        "corpus": retriever.corpus_tools(profile),
        "academic": ACADEMIC_TOOLS,
        "latex": patcher.LATEX_TOOLS,
    }


def _instruction(_: ReadonlyContext) -> str:
    return PROMPT


def render_request(task: ClaimTask) -> str:
    claim = task.claim
    paper = (
        f"in the corpus (doc_sha256 {task.doc_sha256})"
        if task.doc_sha256
        else "not in the corpus as indexed"
    )
    return "\n".join(
        [
            f"Claim ID: {task.claim_id}",
            f"Project ID: {task.project_id}",
            f"File: {task.file_path or '(unknown: no diff can be proposed)'}",
            f"Lines: {claim.line_start} to {claim.line_end}",
            f"Audited cite key: {task.cite_key}",
            f"Cited paper: {paper}",
            f"Claim (from the thesis): {claim.claim_text}",
        ]
    )


def _render_request(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    """The claim as plain text in place of the `ClaimTask` JSON `mono_start` hands on."""
    task = read_task(callback_context.state)
    for content in llm_request.contents:
        if content.role != "user":
            continue
        for part in content.parts or []:
            if not part.text:
                continue
            try:
                ClaimTask.model_validate_json(part.text)
            except ValidationError:
                continue
            part.text = render_request(task)


def _guard(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext
) -> dict[str, Any] | None:
    calls = int(tool_context.state.get(MONO_TOOL_CALLS) or 0)
    if calls >= MAX_TOOL_CALLS:
        return {"error": f"the budget of {MAX_TOOL_CALLS} tool calls is spent; answer now"}
    tool_context.state[MONO_TOOL_CALLS] = calls + 1
    if tool.name in patcher.LATEX_TOOLS:
        problem = patcher.span_problem(read_task(tool_context.state), args)
        if problem is not None:
            return {"error": problem}
    return None


def sanitize_value(value: Any) -> Any:
    """Every string in a tool result through `sanitize_text`, the structure kept."""
    if isinstance(value, str):
        return sanitize_text(value)[0]
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, dict):
        return {key: sanitize_value(item) for key, item in value.items()}
    return value


def _capture(profile: AblationProfile) -> Any:
    sanitize = switches(profile).sanitize_evidence
    untrusted = set(retriever.CORPUS_TOOLS) | set(ACADEMIC_TOOLS)

    def capture(
        tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: Any
    ) -> dict[str, Any] | None:
        value = tool_result(tool_response if isinstance(tool_response, dict) else None)
        if value is None:
            return None
        if tool.name == patcher.DIFF_TOOL:
            return patcher.keep_diff(tool_context, value)
        if tool.name == patcher.CANDIDATES_TOOL:
            patcher.keep_candidates(tool_context, value)
        if sanitize and tool.name in untrusted:
            cleaned = sanitize_value(value)
            if cleaned != value:
                return {"result": cleaned}
        return None

    return capture


def _final_text(response: LlmResponse) -> str | None:
    content = response.content
    if response.partial or content is None or not content.parts:
        return None
    if any(part.function_call for part in content.parts):
        return None
    return "".join(part.text for part in content.parts if part.text and not part.thought)


def _screen_answer(
    callback_context: CallbackContext, llm_response: LlmResponse
) -> LlmResponse | None:
    """Takes an answer that ADK's schema check would reject out of the output and
    keeps it for `mono_finisher`, which counts it as a schema failure."""
    text = _final_text(llm_response)
    if not text or not text.strip():
        return None
    try:
        validate_schema(ClaimVerificationVerdict, text)
    except (ValidationError, ValueError):
        callback_context.state[MONO_OUTPUT] = text
        empty = types.Content(role="model", parts=[types.Part(text="")])
        return llm_response.model_copy(update={"content": empty})
    return None


def _before_agent(profile: AblationProfile) -> Any:
    def start(callback_context: CallbackContext) -> types.Content | None:
        check_profile(callback_context.state, profile, NAME)
        callback_context.state.update(
            {MONO_OUTPUT: None, MONO_TOOL_CALLS: 0, PATCH_DIFF: None, PATCH_CANDIDATES: []}
        )
        return None

    return start


def mono_toolsets(
    latex: McpEndpoint, corpus: McpEndpoint, academic: McpEndpoint, profile: AblationProfile
) -> list[McpToolset]:
    tools = mono_tools(profile)
    return [
        endpoint_toolset(corpus, tools["corpus"]),
        endpoint_toolset(academic, tools["academic"]),
        endpoint_toolset(latex, tools["latex"]),
    ]


def build_mono_auditor(
    model: BaseLlm,
    latex: McpEndpoint,
    corpus: McpEndpoint,
    academic: McpEndpoint,
    profile: AblationProfile = AblationProfile.MONO,
) -> LlmAgent:
    """The agent. `model` is `litellm_model(settings.model_strong, …)` in the worker."""
    flags = switches(profile)
    if flags.multi_agent:
        raise ValueError(f"the {profile.value!r} profile runs separate agents, not mono_auditor")
    return LlmAgent(
        name=NAME,
        description="Audits one claim alone: evidence, verdict, quote and correction.",
        model=model,
        instruction=_instruction,
        tools=list(mono_toolsets(latex, corpus, academic, profile)),
        output_schema=ClaimVerificationVerdict if flags.constrained_output else None,
        before_agent_callback=_before_agent(profile),
        before_model_callback=_render_request,
        after_model_callback=_screen_answer if flags.constrained_output else None,
        before_tool_callback=_guard,
        after_tool_callback=_capture(profile),
        include_contents="none",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )
