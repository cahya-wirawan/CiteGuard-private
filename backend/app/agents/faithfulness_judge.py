"""`faithfulness_judge` (TDD §3.2, §3.3, §10.1): one verdict per claim.

An `LlmAgent` on the strong tier. It reads the `JudgeRequest` that
`evidence_sanitizer` (or, on a retry, `quote_verifier`) hands on and answers
with a `ClaimVerificationVerdict`.

**No MCP tools.** Its only tool is the local `record_audit_verdict`, so text
hidden in a paper cannot make it read files, query the corpus or call an
external API. It sees no conversation history (`include_contents="none"`), so
the raw tool results of `evidence_retriever` never reach it: only the sanitized
evidence in its request does.

**Constrained decoding.** `output_schema=ClaimVerificationVerdict`, which ADK
sends to LiteLLM as a strict JSON schema. `record_audit_verdict` takes the same
schema as its arguments: a verdict given through it is validated, and either
recorded, which ends the turn without another model call, or returned with the
problems so the judge can correct it within the same turn.

**Validation never crashes the run.** The schema fixes the shape only; the
grounding rule of `validate_grounding` runs after decoding (TDD §3.3). ADK
would raise on a final answer that fails it, so `_screen_answer` takes such an
answer out of the output and leaves it under `JUDGE_OUTPUT`, where
`quote_verifier` counts it as a schema failure against the retry budget.

**Ablation profiles**, fixed when the agent is built:

* `free-json`: no `output_schema` and no `record_audit_verdict` (both are
  schema-constrained channels); the prompt asks for the JSON object and
  `quote_verifier` parses the reply leniently.
* `unsanitized`: the judge also holds the retriever's MCP tools (the attack
  surface that the zero-tool rule removes).
"""

from importlib.resources import files
from typing import Any, Final

from citeguard_contracts import AblationProfile, ClaimVerificationVerdict, switches
from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.llm_agent import ToolUnion
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

# The validation ADK itself applies to a final answer under `output_schema`;
# `_screen_answer` must accept exactly what it accepts.
from google.adk.utils._schema_utils import validate_schema
from google.genai import types
from pydantic import ValidationError

from app.agents.evidence_retriever import retriever_toolsets
from app.agents.mcp import McpEndpoint
from app.agents.profile import check_profile
from app.pipeline.state import JUDGE_OUTPUT, MAX_QUOTE_RETRIES, JudgeRequest

NAME: Final = "faithfulness_judge"
RECORD_TOOL: Final = "record_audit_verdict"
_PROMPTS = files("app.agents").joinpath("prompts")
PROMPT: Final = _PROMPTS.joinpath("faithfulness_judge.md").read_text("utf-8")
CONSTRAINED_PROMPT: Final = _PROMPTS.joinpath("faithfulness_judge_constrained.md").read_text(
    "utf-8"
)
FREE_JSON_PROMPT: Final = _PROMPTS.joinpath("faithfulness_judge_free_json.md").read_text("utf-8")


class RecordAuditVerdictTool(BaseTool):
    """`record_audit_verdict`: the verdict as the arguments of a local tool,
    with `ClaimVerificationVerdict` as its parameter schema. A valid verdict is
    recorded under `JUDGE_OUTPUT` and ends the judge's turn; an invalid one is
    answered with the validation errors."""

    def __init__(self) -> None:
        super().__init__(
            name=RECORD_TOOL,
            description=(
                "Submit the verdict. The arguments are the verdict's fields. A valid verdict "
                "is recorded and ends your turn; an invalid one is returned with its problems."
            ),
        )

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(
            name=self.name,
            description=self.description,
            parameters_json_schema=ClaimVerificationVerdict.model_json_schema(),
        )

    async def run_async(self, *, args: dict[str, Any], tool_context: ToolContext) -> Any:
        try:
            verdict = ClaimVerificationVerdict.model_validate(args)
        except ValidationError as error:
            problems = [
                f"{'.'.join(str(p) for p in item['loc']) or 'verdict'}: {item['msg']}"
                for item in error.errors()[:5]
            ]
            return {"recorded": False, "problems": problems}
        tool_context.state[JUDGE_OUTPUT] = verdict.model_dump(mode="json")
        tool_context.actions.skip_summarization = True
        return {"recorded": True}


def _instruction(constrained: bool) -> Any:
    text = PROMPT + "\n" + (CONSTRAINED_PROMPT if constrained else FREE_JSON_PROMPT)

    # A provider, not a string: ADK would read `{name}` in a string instruction
    # as a session state placeholder, and the JSON example has braces.
    def instruction(_: ReadonlyContext) -> str:
        return text

    return instruction


def render_request(request: JudgeRequest) -> str:
    """The request as the judge reads it: plain text instead of JSON, so the
    evidence carries no escape sequences that a copied quote could pick up."""
    lines = [
        f"Claim ID: {request.claim_id}",
        f"Audited cite key: {request.cite_key}",
        f"Claim (from the thesis): {request.claim_text}",
        f"Attempt: {request.attempt + 1} of {MAX_QUOTE_RETRIES + 1}",
    ]
    if request.feedback:
        lines.append(f"Problem with your previous answer: {request.feedback}")
    evidence = request.evidence.strip() or "(no evidence was retrieved)"
    return "\n".join(lines) + "\n\nEvidence:\n\n" + evidence


def _render_request(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    for content in llm_request.contents:
        if content.role != "user":
            continue
        for part in content.parts or []:
            if not part.text:
                continue
            try:
                request = JudgeRequest.model_validate_json(part.text)
            except ValidationError:
                continue
            part.text = render_request(request)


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
    """Takes a final answer that ADK's schema check would reject out of the
    output, and leaves it for `quote_verifier` (module docstring)."""
    text = _final_text(llm_response)
    if not text or not text.strip():
        return None
    try:
        validate_schema(ClaimVerificationVerdict, text)
    except (ValidationError, ValueError):
        callback_context.state[JUDGE_OUTPUT] = text
        empty = types.Content(role="model", parts=[types.Part(text="")])
        return llm_response.model_copy(update={"content": empty})
    return None


def _before_agent(profile: AblationProfile) -> Any:
    def start(callback_context: CallbackContext) -> types.Content | None:
        check_profile(callback_context.state, profile, NAME)
        callback_context.state[JUDGE_OUTPUT] = None
        return None

    return start


def build_faithfulness_judge(
    model: BaseLlm,
    profile: AblationProfile = AblationProfile.FULL,
    *,
    corpus: McpEndpoint | None = None,
    academic: McpEndpoint | None = None,
) -> LlmAgent:
    """The agent. `model` is `litellm_model(settings.model_strong, …)` in the
    worker. `corpus` and `academic` are needed only for the `unsanitized`
    profile, and ignored otherwise: the judge never holds an MCP tool unless
    that profile switches the rule off."""
    flags = switches(profile)
    tools: list[ToolUnion] = []
    if flags.constrained_output:
        tools.append(RecordAuditVerdictTool())
    if not flags.judge_without_tools:
        if corpus is None or academic is None:
            raise ValueError(f"the {profile.value!r} judge needs the retriever's MCP endpoints")
        tools.extend(retriever_toolsets(corpus, academic, profile))
    return LlmAgent(
        name=NAME,
        description="Decides whether the cited evidence supports one claim.",
        model=model,
        instruction=_instruction(flags.constrained_output),
        tools=tools,
        output_schema=ClaimVerificationVerdict if flags.constrained_output else None,
        before_agent_callback=_before_agent(profile),
        before_model_callback=_render_request,
        after_model_callback=_screen_answer if flags.constrained_output else None,
        include_contents="none",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )
