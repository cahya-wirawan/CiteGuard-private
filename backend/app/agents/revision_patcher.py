"""`revision_patcher` (TDD §3.2, §3.5): a minimal fix for one flagged claim.

An `LlmAgent` on the strong tier, reached only on the `NEEDS_PATCH` route
(`CONTRADICTED`, `PARTIALLY_SUPPORTED` or a grounded `NOT_FOUND`). Its input is
the checked verdict that `quote_verifier` hands on; a `before_model_callback`
renders it as plain text together with the claim's file and lines from the
`ClaimTask`. Its tools are fixed here:

* latex-mcp: `read_latex_lines` (the claim's lines as written) and
  `generate_latex_diff` (the diff, never written to disk);
* academic-search-mcp: `search_candidate_citations`, which no other agent holds.

**The model writes replacement text, never the diff.** The diff is what
`generate_latex_diff` returned, copied by an `after_tool_callback`, and the
candidate papers are the ones `search_candidate_citations` returned. The
model's own answer (`PatchDecision`, under constrained decoding) only explains
the change and names which of those candidates it recommends; a recommendation
that matches no search result is dropped.

**Only the claim's lines change.** A `before_tool_callback` refuses a latex-mcp
call whose project, file or line range differs from the claim's, so a
sentence in the thesis cannot steer the patcher to other lines, files or
projects. The returned diff is checked again (`diff_problem`): one hunk for
the claim's file that removes exactly the claim's lines and adds lines only in
their place. A diff that fails is answered as an error and not kept.

An `after_agent_callback` assembles the `RevisionPatch` under `PATCH`, or
leaves `None` when there is neither a diff nor a recommended paper. There is no
patcher under `mono` (one agent does everything there), and the agent refuses
a session of another profile than the one it was built for.
"""

import re
from importlib.resources import files
from typing import Any, Final

from citeguard_contracts import (
    AblationProfile,
    CandidateCitation,
    ClaimVerificationVerdict,
    PatchDecision,
    RevisionPatch,
    UnifiedDiff,
    switches,
)
from citeguard_contracts.patches import MAX_RECOMMENDED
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

from app.agents.mcp import McpEndpoint, endpoint_toolset, tool_result
from app.agents.profile import check_profile
from app.pipeline.nodes import read_task
from app.pipeline.state import (
    PATCH,
    PATCH_CANDIDATES,
    PATCH_DECISION,
    PATCH_DIFF,
    PATCHER_TOOL_CALLS,
    ClaimTask,
)

NAME: Final = "revision_patcher"
READ_TOOL: Final = "read_latex_lines"
DIFF_TOOL: Final = "generate_latex_diff"
CANDIDATES_TOOL: Final = "search_candidate_citations"
LATEX_TOOLS: Final = (READ_TOOL, DIFF_TOOL)
ACADEMIC_TOOLS: Final = (CANDIDATES_TOOL,)
MAX_TOOL_CALLS: Final = 6
MAX_CANDIDATES: Final = 10
PROMPT: Final = files("app.agents").joinpath("prompts/revision_patcher.md").read_text("utf-8")

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def patcher_toolsets(latex: McpEndpoint, academic: McpEndpoint) -> list[McpToolset]:
    return [endpoint_toolset(latex, LATEX_TOOLS), endpoint_toolset(academic, ACADEMIC_TOOLS)]


def _instruction(_: ReadonlyContext) -> str:
    # A provider, not a string: ADK would read `{…}` in a string instruction as
    # a state placeholder.
    return PROMPT


def render_request(task: ClaimTask, verdict: ClaimVerificationVerdict) -> str:
    """The patcher's input as plain text: where the claim is, and why it was flagged."""
    claim = task.claim
    lines = [
        f"Project ID: {task.project_id}",
        f"File: {task.file_path or '(unknown: no diff can be proposed)'}",
        f"Lines: {claim.line_start} to {claim.line_end}",
        f"Audited cite key: {task.cite_key}",
        f"Claim (as parsed from the thesis): {claim.claim_text}",
        "",
        f"Verdict: {verdict.status.value}",
    ]
    if verdict.numeric_mismatch:
        lines.append(f"Numeric mismatch: {verdict.numeric_mismatch}")
    if verdict.exact_source_quote:
        page = f" (page {verdict.evidence_ref.page_number})" if verdict.evidence_ref else ""
        lines.append(f"Quote from the paper{page}: {verdict.exact_source_quote}")
    lines.append(f"Reasoning of the judge: {verdict.reasoning}")
    return "\n".join(lines)


def _render_request(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    task = read_task(callback_context.state)
    for content in llm_request.contents:
        if content.role != "user":
            continue
        for part in content.parts or []:
            if not part.text:
                continue
            try:
                verdict = ClaimVerificationVerdict.model_validate_json(part.text)
            except ValidationError:
                continue
            part.text = render_request(task, verdict)


def diff_problem(diff: str, file_path: str, line_start: int, line_end: int) -> str | None:
    """Why `diff` is not a change of exactly lines `line_start` to `line_end` of
    `file_path`, or None. It must be one hunk that removes those lines and adds
    lines only in their place."""
    lines = diff.splitlines()
    if len(lines) < 3 or lines[:2] != [f"--- a/{file_path}", f"+++ b/{file_path}"]:
        return f"the diff is not a diff of {file_path}"
    match = _HUNK.match(lines[2])
    if match is None or any(line.startswith("@@") for line in lines[3:]):
        return "the diff must consist of one hunk"
    old = int(match.group(1))
    removed: list[int] = []
    added_at: list[int] = []
    for line in lines[3:]:
        tag = line[:1]
        if tag == "\\":  # "\ No newline at end of file"
            continue
        if tag == " ":
            old += 1
        elif tag == "-":
            removed.append(old)
            old += 1
        elif tag == "+":
            added_at.append(old)
        else:
            return "the diff has a malformed line"
    if removed != list(range(line_start, line_end + 1)):
        return f"the diff must replace exactly lines {line_start} to {line_end}"
    if any(not line_start <= position <= line_end + 1 for position in added_at):
        return f"the diff adds lines outside lines {line_start} to {line_end}"
    return None


def _span_problem(task: ClaimTask, args: dict[str, Any]) -> str | None:
    claim = task.claim
    if task.file_path is None:
        return "this claim has no source file, so no diff can be proposed; reply now"
    expected = {
        "project_id": str(task.project_id),
        "file_path": task.file_path,
        "line_start": claim.line_start,
        "line_end": claim.line_end,
    }
    given = {
        "project_id": str(args.get("project_id", "")).strip(),
        "file_path": str(args.get("file_path", "")).strip(),
        "line_start": args.get("line_start"),
        "line_end": args.get("line_end"),
    }
    if given != expected:
        return (
            f"only project_id={expected['project_id']}, file_path={task.file_path}, "
            f"line_start={claim.line_start} and line_end={claim.line_end} are allowed"
        )
    return None


def _guard(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext
) -> dict[str, Any] | None:
    calls = int(tool_context.state.get(PATCHER_TOOL_CALLS) or 0)
    if calls >= MAX_TOOL_CALLS:
        return {"error": f"the budget of {MAX_TOOL_CALLS} tool calls is spent; reply now"}
    tool_context.state[PATCHER_TOOL_CALLS] = calls + 1
    if tool.name in LATEX_TOOLS:
        problem = _span_problem(read_task(tool_context.state), args)
        if problem is not None:
            return {"error": problem}
    return None


def _capture(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: Any
) -> dict[str, Any] | None:
    """Keeps the diff and the candidates the tools returned (module docstring).
    A diff that touches other lines is replaced by an error for the model."""
    value = tool_result(tool_response if isinstance(tool_response, dict) else None)
    if value is None:
        return None
    if tool.name == DIFF_TOOL:
        return _keep_diff(tool_context, value)
    if tool.name == CANDIDATES_TOOL:
        _keep_candidates(tool_context, value)
    return None


def _keep_diff(tool_context: ToolContext, value: Any) -> dict[str, Any] | None:
    task = read_task(tool_context.state)
    try:
        diff = UnifiedDiff.model_validate(value)
    except ValidationError:
        return {"error": "generate_latex_diff returned no diff"}
    claim = task.claim
    problem = None
    if (diff.file_path, diff.line_start, diff.line_end) != (
        task.file_path,
        claim.line_start,
        claim.line_end,
    ):
        problem = "the diff is not for the claim's lines"
    elif task.file_path is not None:
        problem = diff_problem(diff.diff, task.file_path, claim.line_start, claim.line_end)
    if problem is not None:
        tool_context.state[PATCH_DIFF] = None
        return {"error": f"{problem}; the diff was not kept"}
    tool_context.state[PATCH_DIFF] = diff.model_dump(mode="json")
    return None


def _keep_candidates(tool_context: ToolContext, value: Any) -> None:
    if not isinstance(value, list):
        return
    kept = [
        CandidateCitation.model_validate(c) for c in tool_context.state.get(PATCH_CANDIDATES) or []
    ]
    seen = {_identity(c) for c in kept}
    for item in value:
        try:
            candidate = CandidateCitation.model_validate(item)
        except ValidationError:
            continue
        if _identity(candidate) in seen or len(kept) >= MAX_CANDIDATES:
            continue
        kept.append(candidate)
        seen.add(_identity(candidate))
    tool_context.state[PATCH_CANDIDATES] = [c.model_dump(mode="json") for c in kept]


def _normalise(value: str) -> str:
    text = " ".join(value.split()).casefold()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:", "arxiv:"):
        text = text.removeprefix(prefix)
    return text


def _identity(candidate: CandidateCitation) -> str:
    return _normalise(candidate.doi or candidate.arxiv_id or candidate.title)


def _names(candidate: CandidateCitation) -> set[str]:
    values = (candidate.doi, candidate.arxiv_id, candidate.title)
    return {_normalise(value) for value in values if value}


def recommended(candidates: list[CandidateCitation], names: list[str]) -> list[CandidateCitation]:
    """The candidates the model named, in its order; names that match no search
    result are dropped, so a recommendation cannot be invented."""
    chosen: list[CandidateCitation] = []
    for name in names:
        wanted = _normalise(name)
        for candidate in candidates:
            if wanted in _names(candidate) and candidate not in chosen:
                chosen.append(candidate)
                break
        if len(chosen) >= MAX_RECOMMENDED:
            break
    return chosen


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
    """An answer ADK's schema check would reject is dropped instead of crashing
    the claim: the diff and candidates are kept, the rationale stays empty."""
    text = _final_text(llm_response)
    if not text or not text.strip():
        return None
    try:
        validate_schema(PatchDecision, text)
    except (ValidationError, ValueError):
        empty = types.Content(role="model", parts=[types.Part(text="")])
        return llm_response.model_copy(update={"content": empty})
    return None


def _before_agent(profile: AblationProfile) -> Any:
    def start(callback_context: CallbackContext) -> types.Content | None:
        check_profile(callback_context.state, profile, NAME)
        callback_context.state.update(
            {
                PATCH: None,
                PATCH_DECISION: None,
                PATCH_DIFF: None,
                PATCH_CANDIDATES: [],
                PATCHER_TOOL_CALLS: 0,
            }
        )
        return None

    return start


def assemble_patch(task: ClaimTask, state: Any) -> RevisionPatch | None:
    """The checked patch from the patcher's working keys, or None when it
    proposes neither a diff nor a recommended paper."""
    try:
        decision = PatchDecision.model_validate(state.get(PATCH_DECISION) or {})
    except ValidationError:
        decision = PatchDecision(rationale="")
    raw_diff = state.get(PATCH_DIFF)
    diff = UnifiedDiff.model_validate(raw_diff) if raw_diff else None
    candidates = [CandidateCitation.model_validate(c) for c in state.get(PATCH_CANDIDATES) or []]
    chosen = recommended(candidates, decision.recommended_citations)
    if diff is None and not chosen:
        return None
    return RevisionPatch(
        file_path=diff.file_path if diff else task.file_path,
        line_start=task.claim.line_start,
        line_end=task.claim.line_end,
        unified_diff=diff.diff if diff else None,
        candidate_citations=chosen,
        rationale=decision.rationale,
    )


def _after_agent(callback_context: CallbackContext) -> types.Content | None:
    task = read_task(callback_context.state)
    patch = assemble_patch(task, callback_context.state)
    callback_context.state[PATCH] = patch.model_dump(mode="json") if patch else None
    return None


def build_revision_patcher(
    model: BaseLlm,
    latex: McpEndpoint,
    academic: McpEndpoint,
    profile: AblationProfile = AblationProfile.FULL,
) -> LlmAgent:
    """The agent. `model` is `litellm_model(settings.model_strong, …)` in the worker."""
    if not switches(profile).multi_agent:
        raise ValueError(f"the {profile.value!r} profile has no separate revision_patcher")
    return LlmAgent(
        name=NAME,
        description="Proposes a minimal diff and better citations for one flagged claim.",
        model=model,
        instruction=_instruction,
        tools=list(patcher_toolsets(latex, academic)),
        output_schema=PatchDecision,
        output_key=PATCH_DECISION,
        before_agent_callback=_before_agent(profile),
        before_model_callback=_render_request,
        after_model_callback=_screen_answer,
        before_tool_callback=_guard,
        after_tool_callback=_capture,
        after_agent_callback=_after_agent,
        include_contents="none",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )
