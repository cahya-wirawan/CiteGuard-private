"""claim_extractor (W2-07) against latex-mcp served in-process on the sample chapter.

The model is a scripted `BaseLlm`: it calls `parse_latex_section`, reads the
tool's answer from its next request, and answers like a model would, so the
agent's tools, output schema, MCP headers and the grounding all run for real.
The live test at the end runs the configured fast model instead and scores it
against the hand-labelled list in `fixtures/related-work.claims.json`.
"""

import json
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from app.agents.claim_extractor import (
    NAME,
    OUTPUT_KEY,
    PARSE_TOOL,
    TOOLS,
    ExtractionError,
    ExtractionRequest,
    GroundedClaims,
    build_claim_extractor,
    extract_claims,
    ground_claims,
    segments_from_response,
)
from app.agents.mcp import MissingScopeError, scope_headers
from app.agents.models import litellm_model
from app.pipeline.state import ClaimTask, initial_state
from citeguard_contracts import (
    PROJECT_HEADER,
    AblationProfile,
    ExtractedClaim,
    ExtractedClaimBatch,
    RawSegment,
)
from citeguard_contracts.ablation import PROFILE_HEADER
from fastmcp.utilities.tests import ASGIServer, asgi_server
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models._capabilities import LlmCapabilities
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.genai import types
from latex_mcp.server import build_server

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "mcp-servers" / "latex-mcp" / "tests" / "fixtures" / "sample"
GOLDEN = ROOT / "mcp-servers" / "latex-mcp" / "tests" / "golden" / "related-work.segments.json"
LABELS = Path(__file__).parent / "fixtures" / "related-work.claims.json"
CHAPTER = "chapters/related-work.tex"
TOKEN = "test-latex-token"
PROJECT = uuid.UUID("0190a5f1-0000-7000-8000-0000000000e7")

Step = Callable[[LlmRequest], LlmResponse]

# The model the worker builds, resolved by ADK without a network call.
PRODUCTION_MODEL = litellm_model("openai/gpt-6-luna", "http://litellm.invalid", "unused")


class ScriptedLlm(BaseLlm):
    """Answers each model turn with the next step of its script and keeps every
    request. It reports the capabilities that ADK resolves for LiteLLM's proxy
    models (tools and an output schema in the same request), so the agent sends
    the same request shape as in production."""

    model: str = "scripted"
    steps: list[Any] = []
    requests: list[LlmRequest] = []

    @property
    def capabilities(self) -> LlmCapabilities:
        return PRODUCTION_MODEL.capabilities

    async def generate_content_async(  # type: ignore[override]
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncIterator[LlmResponse]:
        self.requests.append(llm_request)
        if not self.steps:
            raise AssertionError("the agent asked the model more often than scripted")
        yield self.steps.pop(0)(llm_request)


def call(name: str, **args: Any) -> Step:
    def step(_: LlmRequest) -> LlmResponse:
        part = types.Part(function_call=types.FunctionCall(id=f"call-{name}", name=name, args=args))
        return LlmResponse(content=types.Content(role="model", parts=[part]))

    return step


def text(payload: str) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=payload)]))


def tool_segments(request: LlmRequest) -> list[RawSegment]:
    """What parse_latex_section answered, as the model sees it in its request."""
    found: list[RawSegment] = []
    for content in request.contents:
        for part in content.parts or []:
            response = part.function_response
            if response is not None and response.name == PARSE_TOOL:
                found.extend(segments_from_response(response.response))
    return found


def labels() -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], json.loads(LABELS.read_text("utf-8"))["labels"])


def golden() -> list[RawSegment]:
    return [RawSegment.model_validate(s) for s in json.loads(GOLDEN.read_text("utf-8"))]


@pytest.fixture
async def latex(tmp_path: Path) -> AsyncIterator[ASGIServer]:
    shutil.copytree(SAMPLE, tmp_path / str(PROJECT))
    async with asgi_server(build_server(TOKEN, projects_root=tmp_path)) as served:
        yield served


@dataclass
class Extractor:
    runner: InMemoryRunner
    tools: McpToolset


Make = Callable[[BaseLlm], Extractor]


@pytest.fixture
async def make_extractor(latex: ASGIServer) -> AsyncIterator[Make]:
    """Builds extractors on the in-process latex-mcp and closes their MCP
    sessions before the server stops."""
    toolsets: list[McpToolset] = []

    def make(model: BaseLlm) -> Extractor:
        agent = build_claim_extractor(
            model,
            latex.url,
            TOKEN,
            httpx_client_factory=latex.http_client,  # type: ignore[arg-type]
        )
        toolset = agent.tools[0]
        assert isinstance(toolset, McpToolset)
        toolsets.append(toolset)
        return Extractor(InMemoryRunner(agent=agent, app_name="citeguard_test"), toolset)

    yield make
    for toolset in toolsets:
        await toolset.close()


REQUEST = ExtractionRequest(project_id=PROJECT, file_path=CHAPTER, bib_path="references.bib")


def model_answer(
    request: LlmRequest, extra: list[dict[str, Any]] | None = None, wording: str = "paraphrase of"
) -> LlmResponse:
    """The labelled claims, with paraphrased text and a model's sloppy line
    numbers inside each sentence, as the final structured answer."""
    by_line = {s.line_start: s for s in tool_segments(request)}
    claims = [
        {
            "claim_text": f"{wording} line {item['line_start']}",
            "cite_key": item["cite_key"].upper() if item["line_start"] == 19 else item["cite_key"],
            "line_start": by_line[item["line_start"]].line_end,
            "line_end": by_line[item["line_start"]].line_end,
            "section": None,
        }
        for item in labels()
        if item["label"] == "claim"
    ]
    batch = {"file_path": "elsewhere.tex", "claims": claims + (extra or [])}
    return text(json.dumps(batch))


async def test_toolset_exposes_exactly_the_tool_filter(make_extractor: Make) -> None:
    extractor = make_extractor(ScriptedLlm())
    assert extractor.tools.tool_filter == list(TOOLS)
    context = SimpleNamespace(state={"project_id": str(PROJECT)})
    tools = await extractor.tools.get_tools(cast(ReadonlyContext, context))
    assert sorted(t.name for t in tools) == sorted(TOOLS), "generate_latex_diff is filtered out"


async def test_extraction_is_grounded_in_the_parsed_sentences(make_extractor: Make) -> None:
    hallucinated = {"claim_text": "Not in the chapter.", "cite_key": "okafor2019",
                    "line_start": 99, "line_end": 99}  # fmt: skip
    wrong_key = {"claim_text": "x", "cite_key": "marsh2022", "line_start": 6, "line_end": 6}
    model = ScriptedLlm(
        steps=[
            call(PARSE_TOOL, project_id=str(PROJECT), file_path=CHAPTER),
            lambda request: model_answer(request, [hallucinated, wrong_key]),
        ]
    )
    extractor = make_extractor(model)
    result = await extract_claims(extractor.runner, REQUEST)

    first, second = model.requests
    declared = {
        d.name
        for t in first.config.tools or []
        if isinstance(t, types.Tool)
        for d in t.function_declarations or []
    }
    assert declared == set(TOOLS), "the model is offered exactly the filtered tools"
    assert first.config.response_schema is ExtractedClaimBatch, "constrained output"
    assert tool_segments(second) == golden(), "the model saw latex-mcp's sentences"

    sentences = {(s.line_start, s.line_end): s for s in golden()}
    expected = [
        ExtractedClaim(
            claim_text=sentences[(s.line_start, s.line_end)].text,
            cite_key=item["cite_key"],
            line_start=s.line_start,
            line_end=s.line_end,
            section=s.section,
        )
        for item in labels()
        if item["label"] == "claim"
        for s in golden()
        if s.line_start == item["line_start"] and item["cite_key"] in s.cite_keys
    ]
    assert result.batch == ExtractedClaimBatch(file_path=CHAPTER, claims=expected)
    assert [c.line_start for c in result.dropped] == [99, 6]


async def test_rerun_yields_identical_claims(make_extractor: Make) -> None:
    """Whatever text the model writes, the same chapter gives the same claims,
    so the claim fingerprints and the cache entries stay the same."""
    results: list[GroundedClaims] = []
    for wording in ("first wording", "a different wording"):
        model = ScriptedLlm(
            steps=[
                call(PARSE_TOOL, project_id=str(PROJECT), file_path=CHAPTER),
                lambda request, w=wording: model_answer(request, wording=w),
            ]
        )
        extractor = make_extractor(model)
        results.append(await extract_claims(extractor.runner, REQUEST))
    assert results[0].batch == results[1].batch
    assert len(results[0].batch.claims) == 8


async def test_another_project_is_refused_through_the_header(make_extractor: Make) -> None:
    """The model writes project_id; the header from the session state wins."""
    other = str(uuid.UUID(int=PROJECT.int + 1))
    model = ScriptedLlm(
        steps=[
            call(PARSE_TOOL, project_id=other, file_path=CHAPTER),
            lambda request: text(json.dumps({"file_path": CHAPTER, "claims": []})),
        ]
    )
    extractor = make_extractor(model)
    with pytest.raises(ExtractionError, match="did not read"):
        await extract_claims(extractor.runner, REQUEST)
    error = tool_responses(model.requests[1])[0]
    assert error.get("isError") is True
    assert "not the project of this audit run" in json.dumps(error)


def tool_responses(request: LlmRequest) -> list[dict[str, Any]]:
    return [
        part.function_response.response or {}
        for content in request.contents
        for part in content.parts or []
        if part.function_response is not None
    ]


async def test_a_run_without_output_or_without_reading_fails(make_extractor: Make) -> None:
    no_read = ScriptedLlm(steps=[lambda _: text(json.dumps({"file_path": CHAPTER, "claims": []}))])
    extractor = make_extractor(no_read)
    with pytest.raises(ExtractionError, match="did not read"):
        await extract_claims(extractor.runner, REQUEST)


def segment(line: int, end: int, keys: list[str], body: str = "s") -> RawSegment:
    return RawSegment(text=f"{body} {line}", line_start=line, line_end=end, cite_keys=keys)


def claim(line: int, key: str, words: str = "anything") -> ExtractedClaim:
    return ExtractedClaim(claim_text=words, cite_key=key, line_start=line, line_end=line)


def test_ground_claims_picks_the_sentence_by_line_and_key() -> None:
    segments = [
        segment(22, 23, ["novak2020"], "numeric claims are hard"),
        segment(23, 24, ["okafor2019"], "see also"),
        segment(44, 44, [], "does any system"),
        segment(44, 44, ["dubois2023"], "none that we know of"),
        segment(8, 8, ["lindqvist2021", "okafor2019"]),
    ]
    batch = ExtractedClaimBatch(
        file_path="model.tex",
        claims=[
            claim(44, "dubois2023"),
            claim(23, "okafor2019"),
            claim(23, "novak2020"),
            claim(8, "OKAFOR2019"),
            claim(8, "lindqvist2021"),
            claim(8, "lindqvist2021", "duplicate"),
            claim(7, "okafor2019"),
        ],
    )
    result = ground_claims(batch, segments + segments, "chapter.tex")
    got = [(c.line_start, c.line_end, c.cite_key, c.claim_text) for c in result.batch.claims]
    assert got == [
        (8, 8, "lindqvist2021", "s 8"),
        (8, 8, "okafor2019", "s 8"),
        (22, 23, "novak2020", "numeric claims are hard 22"),
        (23, 24, "okafor2019", "see also 23"),
        (44, 44, "dubois2023", "none that we know of 44"),
    ]
    assert result.batch.file_path == "chapter.tex"
    assert [(c.line_start, c.cite_key) for c in result.dropped] == [(7, "okafor2019")]


def test_ground_claims_prefers_the_closest_text_among_sentences_on_one_line() -> None:
    segments = [
        segment(5, 5, ["a2020"], "dense retrieval is strong"),
        segment(5, 5, ["a2020"], "lexical retrieval is weak"),
    ]
    batch = ExtractedClaimBatch(file_path="f", claims=[claim(5, "a2020", "Lexical retrieval")])
    assert ground_claims(batch, segments, "f").batch.claims[0].claim_text == (
        "lexical retrieval is weak 5"
    )


def test_labels_name_sentences_of_the_sample_chapter() -> None:
    cited = {(s.line_start, key) for s in golden() for key in s.cite_keys}
    labelled = [(item["line_start"], item["cite_key"]) for item in labels()]
    assert set(labelled) == cited, "every cited sentence and key is labelled exactly once"
    assert len(labelled) == len(set(labelled))
    assert {item["label"] for item in labels()} == {"claim", "borderline", "not_claim"}


def test_scope_headers_come_from_the_session_state() -> None:
    task = ClaimTask(
        claim_id=uuid.uuid4(),
        project_id=PROJECT,
        claim=claim(6, "okafor2019"),
        doc_sha256=None,
        ablation_profile=AblationProfile.DENSE_ONLY,
    )
    for state in (initial_state(task), ExtractionRequest(**REQUEST_DENSE).state()):
        headers = scope_headers(cast(ReadonlyContext, SimpleNamespace(state=state)))
        assert headers == {PROJECT_HEADER: str(PROJECT), PROFILE_HEADER: "dense-only"}
    with pytest.raises(MissingScopeError):
        scope_headers(cast(ReadonlyContext, SimpleNamespace(state={})))


REQUEST_DENSE: dict[str, Any] = {
    "project_id": PROJECT,
    "file_path": CHAPTER,
    "ablation_profile": AblationProfile.DENSE_ONLY,
}


def test_the_agent_and_its_request() -> None:
    agent = build_claim_extractor(ScriptedLlm(), "http://latex-mcp:8001/mcp", TOKEN)
    assert (agent.name, agent.output_schema, agent.output_key) == (
        NAME,
        ExtractedClaimBatch,
        OUTPUT_KEY,
    )
    message = ExtractionRequest(**REQUEST_DENSE).message().parts[0].text  # type: ignore[index]
    assert message is not None and str(PROJECT) in message
    assert "dense-only" not in message, "the profile reaches the servers as a header only"


def test_the_production_model_takes_tools_and_a_schema_together() -> None:
    """ScriptedLlm copies these capabilities. Were they to change, ADK would add
    a `set_model_response` tool and the fake would no longer match production."""
    assert PRODUCTION_MODEL.capabilities.output_schema_and_tools


# --- the live check of W2-07's "done when" ------------------------------------

# Proposed tolerance (TDD §3.2): every run finds at least 7 of the 8 labelled
# claims and reports at most 1 sentence labelled not_claim; borderline sentences
# count either way, and a claim outside the labelled sentences is impossible
# after grounding.
MIN_FOUND = 7
MAX_WRONG = 1


def score(result: GroundedClaims) -> tuple[int, int, list[tuple[int, str]]]:
    found = {(c.line_start, c.cite_key) for c in result.batch.claims}
    wanted = {(i["line_start"], i["cite_key"]) for i in labels() if i["label"] == "claim"}
    wrong = {(i["line_start"], i["cite_key"]) for i in labels() if i["label"] == "not_claim"}
    return len(found & wanted), len(found & wrong), sorted(wanted - found)


@pytest.mark.live
async def test_live_extraction_matches_the_hand_labels(make_extractor: Make) -> None:
    base_url, api_key = os.environ.get("LITELLM_BASE_URL"), os.environ.get("LITELLM_API_KEY")
    if not base_url or not api_key:
        pytest.skip("needs LITELLM_BASE_URL and LITELLM_API_KEY")
    model = litellm_model(os.environ.get("MODEL_FAST", "openai/gpt-6-luna"), base_url, api_key)
    extractor = make_extractor(model)
    result = await extract_claims(extractor.runner, REQUEST)
    found, wrong, missed = score(result)
    print(f"found {found}/8 labelled claims, {wrong} not_claim, missed {missed}, "
          f"{len(result.dropped)} dropped by grounding")  # fmt: skip
    assert found >= MIN_FOUND and wrong <= MAX_WRONG
