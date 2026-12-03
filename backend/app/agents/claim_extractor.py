"""`claim_extractor` (TDD §3.1, §3.2): the cited claims of one chapter file.

The audit worker runs it once per chapter, before the per-claim workflow. It is
an `LlmAgent` on the fast tier whose only tools are latex-mcp's
`parse_latex_section` and `resolve_bibtex_key`, and whose output is constrained
to `ExtractedClaimBatch`.

**Deterministic claim text.** The model only chooses which cited sentences are
claims. `extract_claims` then grounds every claim in the sentences that
`parse_latex_section` returned during the same run (`ground_claims`): the claim
text, lines and section are replaced by that sentence's, verbatim, and a claim
whose line and key match no returned sentence is dropped. So an unchanged
sentence always yields the same `claim_text`, and with it the same claim
fingerprint, whatever the model wrote; the claim cache (W2-13) depends on it.
A claim is the whole sentence, as in the benchmark (docs/EVALUATION.md), even
when the sentence cites several keys for different parts.
"""

import difflib
import uuid
from collections.abc import Iterable, Mapping
from importlib.resources import files
from typing import Any, Final, NamedTuple

from citeguard_contracts import (
    AblationProfile,
    ExtractedClaim,
    ExtractedClaimBatch,
    RawSegment,
    normalize_quote,
)
from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import Runner
from google.adk.tools.mcp_tool.mcp_session_manager import CheckableMcpHttpClientFactory
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.mcp import mcp_toolset, tool_result
from app.pipeline.state import ABLATION_PROFILE, PROJECT_ID

NAME: Final = "claim_extractor"
PARSE_TOOL: Final = "parse_latex_section"
BIB_TOOL: Final = "resolve_bibtex_key"
# The tool_filter of TDD §3.2. It is fixed here, not passed in, so no caller can
# widen the agent's tools.
TOOLS: Final = (PARSE_TOOL, BIB_TOOL)
OUTPUT_KEY: Final = "claim_batch"
PROMPT: Final = files("app.agents").joinpath("prompts/claim_extractor.md").read_text("utf-8")


class ExtractionError(Exception):
    """The run produced no usable claim batch."""


class ExtractionRequest(BaseModel):
    """One chapter to extract claims from, as the audit worker asks for it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: uuid.UUID
    file_path: str = Field(..., min_length=1, description="Relative to the project directory")
    section_heading: str | None = None
    bib_path: str | None = Field(default=None, description="The project's .bib file, if any")
    ablation_profile: AblationProfile = AblationProfile.FULL
    user_id: str = Field(
        default="audit-worker", description="The ADK session's user: the run's author"
    )

    def message(self) -> types.Content:
        """The user message: the project, chapter, section and .bib file. The
        profile reaches the servers as a header instead, and the model has no use
        for it or for the user."""
        text = self.model_dump_json(exclude={"ablation_profile", "user_id"})
        return types.Content(role="user", parts=[types.Part(text=text)])

    def state(self) -> dict[str, Any]:
        return {PROJECT_ID: str(self.project_id), ABLATION_PROFILE: self.ablation_profile.value}


class GroundedClaims(NamedTuple):
    batch: ExtractedClaimBatch
    dropped: list[ExtractedClaim]
    """Claims of the model that match no sentence returned by latex-mcp."""
    segments: tuple[RawSegment, ...] = ()
    """The distinct sentences the claims were grounded in: everything the
    extractor read of the chapter, in the order latex-mcp returned them."""


def _instruction(_: ReadonlyContext) -> str:
    # A provider, not a string: ADK would read `{key}` in a string instruction as
    # a session state placeholder, and the prompt quotes `\cite{key}`.
    return PROMPT


def build_claim_extractor(
    model: BaseLlm,
    latex_mcp_url: str,
    latex_mcp_token: str,
    httpx_client_factory: CheckableMcpHttpClientFactory | None = None,
) -> LlmAgent:
    """The agent. `model` is `litellm_model(settings.model_fast, …)` in the worker."""
    tools = mcp_toolset(latex_mcp_url, latex_mcp_token, TOOLS, httpx_client_factory)
    return LlmAgent(
        name=NAME,
        description="Finds the cited claims of one thesis chapter.",
        model=model,
        instruction=_instruction,
        tools=[tools],
        output_schema=ExtractedClaimBatch,
        output_key=OUTPUT_KEY,
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )


def _pick(candidates: list[RawSegment], claim: ExtractedClaim) -> RawSegment:
    """The best of several sentences on the claim's first line: one starting on
    that line, then the one whose text is closest to the model's claim text."""
    on_line = [s for s in candidates if s.line_start == claim.line_start] or candidates
    if len(on_line) == 1:
        return on_line[0]
    wanted = normalize_quote(claim.claim_text)

    def closeness(segment: RawSegment) -> float:
        return difflib.SequenceMatcher(None, normalize_quote(segment.text), wanted).ratio()

    return max(on_line, key=closeness)


def ground_claims(
    batch: ExtractedClaimBatch, segments: Iterable[RawSegment], file_path: str
) -> GroundedClaims:
    """Replaces each claim by the sentence of `segments` it refers to (same key,
    and the claim's first line inside the sentence), in source order, one claim
    per sentence and key. `file_path` is the requested file, not the model's."""
    unique = {(s.line_start, s.line_end, s.text): s for s in segments}
    by_key: dict[str, list[RawSegment]] = {}
    for segment in unique.values():
        for key in segment.cite_keys:
            by_key.setdefault(key.casefold(), []).append(segment)

    kept: dict[tuple[int, int, str, str], tuple[tuple[int, int, int], ExtractedClaim]] = {}
    dropped: list[ExtractedClaim] = []
    for claim in batch.claims:
        candidates = [
            s
            for s in by_key.get(claim.cite_key.strip().casefold(), [])
            if s.line_start <= claim.line_start <= s.line_end
        ]
        if not candidates:
            dropped.append(claim)
            continue
        segment = _pick(candidates, claim)
        folded = [k.casefold() for k in segment.cite_keys]
        position = folded.index(claim.cite_key.strip().casefold())
        key = segment.cite_keys[position]
        identity = (segment.line_start, segment.line_end, segment.text, key)
        if identity in kept:
            continue
        grounded = ExtractedClaim(
            claim_text=segment.text,
            cite_key=key,
            line_start=segment.line_start,
            line_end=segment.line_end,
            section=segment.section,
        )
        kept[identity] = ((segment.line_start, segment.line_end, position), grounded)
    claims = [claim for _, claim in sorted(kept.values(), key=lambda item: item[0])]
    kept_batch = ExtractedClaimBatch(file_path=file_path, claims=claims)
    return GroundedClaims(kept_batch, dropped, tuple(unique.values()))


def segments_from_response(response: Mapping[str, Any] | None) -> list[RawSegment]:
    """The sentences in a `parse_latex_section` result as ADK's MCP tool passes
    it on: the MCP `CallToolResult`, whose structured content wraps the list."""
    items = tool_result(response)
    if not isinstance(items, list):
        return []
    try:
        return [RawSegment.model_validate(item) for item in items]
    except ValidationError:
        return []


async def extract_claims(
    runner: Runner, request: ExtractionRequest, user_id: str = "audit-worker"
) -> GroundedClaims:
    """Runs the extractor in a new session and grounds its output. Only the
    sentences of `parse_latex_section` calls on the requested project and file
    count; a run that never read the chapter raises `ExtractionError`."""
    session = await runner.session_service.create_session(
        app_name=runner.app_name, user_id=user_id, state=request.state()
    )
    calls: dict[str, types.FunctionCall] = {}
    segments: list[RawSegment] = []
    read_chapter = False
    async for event in runner.run_async(
        user_id=user_id, session_id=session.id, new_message=request.message()
    ):
        for call in event.get_function_calls():
            if call.id:
                calls[call.id] = call
        for response in event.get_function_responses():
            asked = calls.get(response.id or "")
            if response.name != PARSE_TOOL or asked is None or not _is_request(asked, request):
                continue
            found = segments_from_response(response.response)
            read_chapter = read_chapter or bool(found)
            segments.extend(found)
    final = await runner.session_service.get_session(
        app_name=runner.app_name, user_id=user_id, session_id=session.id
    )
    raw = final.state.get(OUTPUT_KEY) if final is not None else None
    if raw is None:
        raise ExtractionError("the extractor returned no claim batch")
    if not read_chapter:
        raise ExtractionError(f"the extractor did not read {request.file_path} with {PARSE_TOOL}")
    try:
        batch = ExtractedClaimBatch.model_validate(raw)
    except ValidationError as error:
        raise ExtractionError("the claim batch does not match ExtractedClaimBatch") from error
    return ground_claims(batch, segments, request.file_path)


def _is_request(call: types.FunctionCall, request: ExtractionRequest) -> bool:
    args = call.args or {}
    return (
        str(args.get("project_id", "")).strip() == str(request.project_id)
        and str(args.get("file_path", "")).strip() == request.file_path.strip()
    )
