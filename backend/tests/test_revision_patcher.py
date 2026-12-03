"""revision_patcher (W2-09) in the per-claim workflow.

The patcher runs inside the real `Workflow` with the real deterministic nodes;
the retriever and the judge are stand-in nodes that hand on a chunk and a
verdict. Its model is a scripted `BaseLlm` that reports the production model's
capabilities, and its latex-mcp is the real server, served in-process on a copy
of the fictional sample project into which a numeric error has been seeded.
academic-search-mcp is a small server from the project's template that answers
with fixed candidates (no external API is called).

"Done when" of W2-09: the patch for each seeded numeric error applies cleanly
with `git apply` and changes only the cited lines. The live test at the end
runs the configured strong model as the patcher on the same seeded errors.
"""

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from app.agents.mcp import McpEndpoint, tool_result
from app.agents.models import litellm_model
from app.agents.profile import ProfileMismatchError
from app.agents.revision_patcher import (
    ACADEMIC_TOOLS,
    CANDIDATES_TOOL,
    DIFF_TOOL,
    LATEX_TOOLS,
    MAX_TOOL_CALLS,
    READ_TOOL,
    build_revision_patcher,
    diff_problem,
    recommended,
    render_request,
)
from app.pipeline.cache import MemoryClaimCache
from app.pipeline.nodes import build_deterministic_nodes
from app.pipeline.state import (
    NEEDS_PATCH,
    PATCH_DECISION,
    RETRIEVED_CHUNKS,
    ClaimResult,
    ClaimTask,
    initial_state,
)
from app.pipeline.workflow import build_claim_workflow
from citeguard_contracts import (
    AblationProfile,
    CandidateCitation,
    ChunkHit,
    ClaimVerificationVerdict,
    ExtractedClaim,
    PatchDecision,
    RevisionPatch,
    switches,
)
from citeguard_mcp.server import create_server
from fastmcp import FastMCP
from fastmcp.utilities.tests import asgi_server
from google.adk.agents import LlmAgent
from google.adk.agents.context import Context
from google.adk.models._capabilities import LlmCapabilities
from google.adk.models.base_llm import BaseLlm
from google.adk.models.lite_llm import _to_litellm_response_format
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.adk.workflow import FunctionNode
from google.genai import types
from latex_mcp.diff import replace_lines
from latex_mcp.server import build_server

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "mcp-servers" / "latex-mcp" / "tests" / "fixtures" / "sample"
CHAPTER = "chapters/related-work.tex"
LATEX_TOKEN = "test-latex-token"
ACADEMIC_TOKEN = "test-academic-token"
PROJECT = uuid.UUID("0190a5f1-0000-7000-8000-0000000000e9")
DOC = "ef" * 32
CHUNK = uuid.UUID("0190a5f1-0000-7000-8000-00000000c0d4")

# The production model, resolved by ADK without a network call.
STRONG = litellm_model("openai/gpt-6.1-terra", "http://litellm.invalid", "unused")
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@dataclass(frozen=True)
class Seed:
    """A numeric error seeded into the sample chapter (fictional figures), with
    the passage of the cited paper that gives the right value."""

    cite_key: str
    line_start: int
    line_end: int
    right: str
    wrong: str
    quote: str
    mismatch: str


SEEDS = [
    Seed("lindqvist2021", 14, 16, "71.3\\%", "77.3\\%",
         "On the Scholarly Claims benchmark, dense retrieval reaches 71.3% recall@10.",
         "thesis=77.3% vs paper=71.3%"),
    Seed("marsh2022", 14, 16, "\\SI{64.8}", "\\SI{68.4}",
         "BM25 reaches 64.8% recall@10 on the same split.", "thesis=68.4% vs paper=64.8%"),
    Seed("novak2020", 22, 23, "reports 91.8", "reports 98.1",
         "The table in question reports 91.8 for the baseline.", "thesis=98.1 vs paper=91.8"),
]  # fmt: skip

CANDIDATES = [
    CandidateCitation(source="openalex", title="Auditing Citations at Scale", year=2022,
                      doi="10.5555/fictional.2022.17", relevance=0.82),
    CandidateCitation(source="arxiv", title="Grounded Claim Checking", year=2023,
                      arxiv_id="2301.00001", relevance=0.61),
]  # fmt: skip

Step = Callable[[LlmRequest], LlmResponse]


class ScriptedLlm(BaseLlm):
    """Answers each model turn with the next step of its script and keeps every
    request; reports the capabilities ADK resolves for LiteLLM's proxy models."""

    model: str = "scripted"
    steps: list[Any] = []
    requests: list[LlmRequest] = []

    @property
    def capabilities(self) -> LlmCapabilities:
        return STRONG.capabilities

    async def generate_content_async(  # type: ignore[override]
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncIterator[LlmResponse]:
        self.requests.append(llm_request)
        if not self.steps:
            raise AssertionError("the agent asked the model more often than scripted")
        yield self.steps.pop(0)(llm_request)


_calls = iter(range(1_000_000))


def function_call(name: str, **args: Any) -> LlmResponse:
    call = types.FunctionCall(id=f"call-{next(_calls)}", name=name, args=args)
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=call)]))


def call(name: str, **args: Any) -> Step:
    return lambda _: function_call(name, **args)


def say(payload: Any) -> Step:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return lambda _: LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]))


def responses(request: LlmRequest, name: str) -> list[Any]:
    """What the tool `name` answered so far, as the model sees it."""
    found = []
    for content in request.contents:
        for part in content.parts or []:
            response = part.function_response
            if response is not None and response.name == name:
                found.append(response.response)
    return found


def span(seed: Seed, project: uuid.UUID = PROJECT, **overrides: Any) -> dict[str, Any]:
    args = {"project_id": str(project), "file_path": CHAPTER, "line_start": seed.line_start,
            "line_end": seed.line_end}  # fmt: skip
    return args | overrides


def fix_from_read(seed: Seed) -> Step:
    """Rewrites the lines read_latex_lines returned, as a model would."""

    def step(request: LlmRequest) -> LlmResponse:
        (read,) = [tool_result(r) for r in responses(request, READ_TOOL) if tool_result(r)]
        replacement = read["text"].replace(seed.wrong, seed.right)
        return function_call(DIFF_TOOL, **span(seed), replacement=replacement)

    return step


def decision(rationale: str = "Restored the value the paper reports.", *names: str) -> Step:
    return say({"rationale": rationale, "recommended_citations": list(names)})


def patch_script(seed: Seed) -> list[Step]:
    return [call(READ_TOOL, **span(seed)), fix_from_read(seed), decision()]


# --- servers and the run -------------------------------------------------------


@dataclass
class Servers:
    projects_root: Path
    latex: McpEndpoint
    academic: McpEndpoint
    searches: list[dict[str, Any]] = field(default_factory=list)

    @property
    def chapter(self) -> Path:
        return self.projects_root / str(PROJECT) / CHAPTER

    def seed(self, seed: Seed) -> str:
        """Seeds the error into the served copy and returns the clean text."""
        clean = self.chapter.read_text()
        assert clean.count(seed.right) == 1
        self.chapter.write_text(clean.replace(seed.right, seed.wrong))
        return clean


def academic_server(servers: Servers) -> FastMCP:
    server = create_server("academic-search-mcp", "test", ACADEMIC_TOKEN)

    @server.tool
    async def search_candidate_citations(
        claim_text: str, year_min: int | None = None, limit: int = 5
    ) -> list[CandidateCitation]:
        servers.searches.append({"claim_text": claim_text, "year_min": year_min})
        return CANDIDATES[:limit]

    @server.tool
    async def lookup_paper_by_identifier(identifier: str) -> str:
        raise AssertionError("the patcher must not see this tool")

    return server


@pytest.fixture
async def servers(tmp_path: Path) -> AsyncIterator[Servers]:
    root = tmp_path / "projects"
    shutil.copytree(SAMPLE, root / str(PROJECT))
    holder = Servers(root, McpEndpoint("", ""), McpEndpoint("", ""))
    async with (
        asgi_server(build_server(LATEX_TOKEN, projects_root=root)) as latex,
        asgi_server(academic_server(holder)) as academic,
    ):
        holder.latex = McpEndpoint(latex.url, LATEX_TOKEN, cast(Any, latex.http_client))
        holder.academic = McpEndpoint(academic.url, ACADEMIC_TOKEN, cast(Any, academic.http_client))
        yield holder


@pytest.fixture
async def closing() -> AsyncIterator[list[LlmAgent]]:
    """Agents whose MCP sessions are closed before the servers stop."""
    agents: list[LlmAgent] = []
    yield agents
    for agent in agents:
        for tool in agent.tools:
            if isinstance(tool, McpToolset):
                await tool.close()


def make_task(
    seed: Seed, profile: AblationProfile = AblationProfile.FULL, file_path: str | None = CHAPTER
) -> ClaimTask:
    claim = ExtractedClaim(claim_text=f"A sentence that cites \\cite{{{seed.cite_key}}}.",
                           cite_key=seed.cite_key, line_start=seed.line_start,
                           line_end=seed.line_end)  # fmt: skip
    return ClaimTask(claim_id=uuid.uuid4(), project_id=PROJECT, claim=claim, doc_sha256=DOC,
                     ablation_profile=profile, file_path=file_path)  # fmt: skip


def judged(seed: Seed, status: str = "CONTRADICTED") -> dict[str, Any]:
    grounded = status != "NOT_FOUND"
    return {
        "claim_id": "copied by the judge",
        "cite_key": seed.cite_key,
        "status": status,
        "exact_source_quote": seed.quote if grounded else None,
        "evidence_ref": {"doc_sha256": DOC, "cite_key": seed.cite_key, "page_number": 4,
                         "chunk_id": str(CHUNK)} if grounded else None,
        "numeric_mismatch": seed.mismatch if grounded else None,
        "graph_conflict_detected": False,
        "reasoning": "The paper reports a different value than the thesis.",
        "confidence": 0.9,
    }  # fmt: skip


@dataclass
class Run:
    result: ClaimResult
    state: dict[str, Any]
    cache: MemoryClaimCache

    @property
    def patch(self) -> RevisionPatch | None:
        return (
            None if self.result.patch is None else RevisionPatch.model_validate(self.result.patch)
        )


async def run_claim(task: ClaimTask, patcher: LlmAgent, verdict: dict[str, Any]) -> Run:
    """One claim through the workflow: a stand-in retriever hands on one chunk
    holding the quote, a stand-in judge answers `verdict`, and the real
    quote_verifier routes NEEDS_PATCH to the real patcher."""
    results: list[ClaimResult] = []
    cache = MemoryClaimCache()

    async def collect(result: ClaimResult) -> None:
        results.append(result)

    async def retriever(ctx: Context, node_input: Any) -> Any:
        text = f"Results. {verdict['exact_source_quote'] or 'Nothing relevant.'} More results."
        hit = ChunkHit(chunk_id=CHUNK, cite_key=task.cite_key, doc_sha256=DOC, page_number=4,
                       text=text, score=0.03)  # fmt: skip
        ctx.state[RETRIEVED_CHUNKS] = [hit.model_dump(mode="json")]
        return node_input

    async def judge(ctx: Context, node_input: Any) -> Any:
        return verdict

    workflow = build_claim_workflow(
        build_deterministic_nodes(cache, on_result=collect),
        evidence_retriever=FunctionNode(func=retriever, name="evidence_retriever"),
        faithfulness_judge=FunctionNode(func=judge, name="faithfulness_judge"),
        revision_patcher=patcher,
    )
    runner = InMemoryRunner(node=workflow, app_name="citeguard_test")
    session = await runner.session_service.create_session(
        app_name="citeguard_test", user_id="worker", state=initial_state(task)
    )
    routes = []
    message = types.Content(role="user", parts=[types.Part(text="audit")])
    async for event in runner.run_async(
        user_id="worker", session_id=session.id, new_message=message
    ):
        if event.actions.route is not None:
            routes.append(event.actions.route)
    final = await runner.session_service.get_session(
        app_name="citeguard_test", user_id="worker", session_id=session.id
    )
    assert final is not None and len(results) == 1
    assert NEEDS_PATCH in routes
    return Run(results[0], dict(final.state), cache)


@dataclass
class Patcher:
    servers: Servers
    closing: list[LlmAgent]
    model: ScriptedLlm = field(default_factory=ScriptedLlm)
    profile: AblationProfile = AblationProfile.FULL

    def build(self, model: BaseLlm | None = None) -> LlmAgent:
        agent = build_revision_patcher(
            model or self.model, self.servers.latex, self.servers.academic, self.profile
        )
        self.closing.append(agent)
        return agent

    async def run(
        self, seed: Seed, status: str = "CONTRADICTED", task: ClaimTask | None = None
    ) -> Run:
        return await run_claim(
            task or make_task(seed, self.profile), self.build(), judged(seed, status)
        )


def apply(project: Path, diff: str) -> None:
    patch = project.parent / "revision.patch"
    patch.write_text(diff, newline="")
    subprocess.run(["git", "apply", "--check", str(patch)], cwd=project, check=True)
    subprocess.run(["git", "apply", str(patch)], cwd=project, check=True)


def changed_lines(before: str, after: str) -> list[int]:
    old, new = before.splitlines(), after.splitlines()
    assert len(old) == len(new), "a numeric fix keeps the number of lines"
    return [number for number, (a, b) in enumerate(zip(old, new, strict=True), 1) if a != b]


# --- the agent -------------------------------------------------------------------


def test_the_agent_holds_exactly_its_tool_filter_and_schema() -> None:
    endpoint = McpEndpoint("http://latex.invalid/mcp", "token")
    agent = build_revision_patcher(STRONG, endpoint, endpoint)
    filters = [tool.tool_filter for tool in agent.tools if isinstance(tool, McpToolset)]
    assert filters == [list(LATEX_TOOLS), list(ACADEMIC_TOOLS)]
    assert len(agent.tools) == 2
    assert agent.output_schema is PatchDecision and agent.output_key == PATCH_DECISION
    assert agent.include_contents == "none"
    response_format = _to_litellm_response_format(PatchDecision, STRONG.model)
    assert response_format is not None and response_format["json_schema"]["strict"] is True


@pytest.mark.parametrize("profile", list(AblationProfile))
def test_there_is_no_separate_patcher_under_mono(profile: AblationProfile) -> None:
    endpoint = McpEndpoint("http://latex.invalid/mcp", "token")
    if switches(profile).multi_agent:
        assert (
            build_revision_patcher(STRONG, endpoint, endpoint, profile).name == "revision_patcher"
        )
    else:
        with pytest.raises(ValueError, match="no separate revision_patcher"):
            build_revision_patcher(STRONG, endpoint, endpoint, profile)


async def test_a_session_of_another_profile_is_refused(
    servers: Servers, closing: list[LlmAgent]
) -> None:
    patcher = Patcher(servers, closing)
    with pytest.raises(ProfileMismatchError, match="'full' profile"):
        await run_claim(
            make_task(SEEDS[0], AblationProfile.NO_CACHE), patcher.build(), judged(SEEDS[0])
        )


# --- the "done when": seeded numeric errors ----------------------------------------


@needs_git
@pytest.mark.parametrize("seed", SEEDS, ids=[seed.cite_key for seed in SEEDS])
async def test_patches_for_seeded_numeric_errors_apply_and_change_only_the_cited_lines(
    servers: Servers, closing: list[LlmAgent], tmp_path: Path, seed: Seed
) -> None:
    clean = servers.seed(seed)
    corrupted = servers.chapter.read_text()
    patcher = Patcher(servers, closing)
    patcher.model.steps = patch_script(seed)
    task = make_task(seed)
    run = await patcher.run(seed, task=task)

    patch = run.patch
    assert patch is not None and patch.unified_diff is not None
    assert (patch.file_path, patch.line_start, patch.line_end) == (
        CHAPTER, seed.line_start, seed.line_end,
    )  # fmt: skip
    assert patch.rationale == "Restored the value the paper reports."
    assert servers.chapter.read_text() == corrupted, "latex-mcp never writes the thesis"

    project = tmp_path / "apply" / str(PROJECT)
    shutil.copytree(servers.projects_root / str(PROJECT), project)
    apply(project, patch.unified_diff)
    patched = (project / CHAPTER).read_text()
    assert patched == clean
    changed = changed_lines(corrupted, patched)
    assert changed and all(seed.line_start <= n <= seed.line_end for n in changed)

    # The model saw the verdict as text, with the claim's location.
    first = "\n".join(
        p.text or "" for c in patcher.model.requests[0].contents for p in c.parts or []
    )
    assert f"Lines: {seed.line_start} to {seed.line_end}" in first
    assert f"Numeric mismatch: {seed.mismatch}" in first
    # The patch is cached with the verdict, so a warm hit needs no agent.
    fingerprint = task.fingerprint()
    assert fingerprint is not None
    cached = await run.cache.lookup(PROJECT, fingerprint)
    assert cached is not None and cached.patch == run.result.patch


async def test_calls_for_other_lines_files_or_projects_are_refused(
    servers: Servers, closing: list[LlmAgent]
) -> None:
    seed = SEEDS[0]
    servers.seed(seed)
    patcher = Patcher(servers, closing)
    other = uuid.UUID("0190a5f1-0000-7000-8000-0000000000ff")
    patcher.model.steps = [
        call(READ_TOOL, **span(seed, line_start=1, line_end=40)),
        call(DIFF_TOOL, **span(seed, line_end=seed.line_end + 1), replacement="x"),
        call(DIFF_TOOL, **span(seed, file_path="references.bib"), replacement="x"),
        call(DIFF_TOOL, **span(seed, project=other), replacement="x"),
        call(READ_TOOL, **span(seed)),
        fix_from_read(seed),
        decision(),
    ]
    run = await patcher.run(seed)

    last = patcher.model.requests[-1]
    refused = [tool_result(r) or r for r in responses(last, READ_TOOL) + responses(last, DIFF_TOOL)]
    errors = [r.get("error", "") for r in refused if isinstance(r, dict) and "error" in r]
    assert len(errors) == 4 and all("only project_id=" in error for error in errors)
    patch = run.patch
    assert patch is not None and patch.unified_diff is not None
    assert diff_problem(patch.unified_diff, CHAPTER, seed.line_start, seed.line_end) is None


async def test_a_claim_without_a_source_file_gets_no_diff(
    servers: Servers, closing: list[LlmAgent]
) -> None:
    seed = SEEDS[0]
    patcher = Patcher(servers, closing)
    patcher.model.steps = [call(READ_TOOL, **span(seed)), decision("No file to change.")]
    run = await patcher.run(seed, task=make_task(seed, file_path=None))
    (response,) = responses(patcher.model.requests[-1], READ_TOOL)
    assert "no source file" in response["error"]
    assert run.patch is None and run.state["patch"] is None


async def test_the_tool_call_budget_is_bounded(servers: Servers, closing: list[LlmAgent]) -> None:
    seed = SEEDS[0]
    patcher = Patcher(servers, closing)
    search = call(CANDIDATES_TOOL, claim_text="dense retrieval recall")
    patcher.model.steps = [search] * (MAX_TOOL_CALLS + 1) + [decision()]
    await patcher.run(seed, status="NOT_FOUND")
    assert len(servers.searches) == MAX_TOOL_CALLS
    (*_, last) = responses(patcher.model.requests[-1], CANDIDATES_TOOL)
    assert "budget" in last["error"]


# --- candidate citations and the model's answer -------------------------------------


async def test_only_searched_candidates_can_be_recommended(
    servers: Servers, closing: list[LlmAgent]
) -> None:
    seed = SEEDS[0]
    patcher = Patcher(servers, closing)
    patcher.model.steps = [
        call(CANDIDATES_TOOL, claim_text="dense retrieval recall on scholarly claims"),
        decision("The cited paper does not report this; a better source exists.",
                 "A Paper The Model Made Up", "https://doi.org/10.5555/FICTIONAL.2022.17"),
    ]  # fmt: skip
    run = await patcher.run(seed, status="NOT_FOUND")

    assert servers.searches == [
        {"claim_text": "dense retrieval recall on scholarly claims", "year_min": None}
    ]
    patch = run.patch
    assert patch is not None and patch.unified_diff is None
    assert patch.candidate_citations == [CANDIDATES[0]]
    assert patch.file_path == CHAPTER


async def test_proposing_nothing_leaves_no_patch(servers: Servers, closing: list[LlmAgent]) -> None:
    seed = SEEDS[0]
    patcher = Patcher(servers, closing)
    patcher.model.steps = [decision("The evidence does not say what the right value is.")]
    run = await patcher.run(seed, status="PARTIALLY_SUPPORTED")
    assert run.patch is None and run.result.patch is None


@needs_git
async def test_an_invalid_answer_keeps_the_diff(servers: Servers, closing: list[LlmAgent]) -> None:
    seed = SEEDS[2]
    servers.seed(seed)
    patcher = Patcher(servers, closing)
    patcher.model.steps = [*patch_script(seed)[:2], decision("x" * 701)]
    run = await patcher.run(seed)
    patch = run.patch
    assert patch is not None and patch.unified_diff is not None and patch.rationale == ""


def test_diffs_that_touch_other_lines_are_rejected() -> None:
    original = (SAMPLE / CHAPTER).read_text()
    good = replace_lines(original, CHAPTER, 14, 16, "One line instead of three.")
    assert diff_problem(good, CHAPTER, 14, 16) is None
    deletion = replace_lines(original, CHAPTER, 14, 16, "")
    assert diff_problem(deletion, CHAPTER, 14, 16) is None
    wider = replace_lines(original, CHAPTER, 13, 16, "Changed.")
    assert "exactly lines 14 to 16" in (diff_problem(wider, CHAPTER, 14, 16) or "")
    assert "not a diff of" in (diff_problem(good, "chapters/other.tex", 14, 16) or "")
    second_hunk = good + "@@ -30,1 +30,1 @@\n-a\n+b\n"
    assert "one hunk" in (diff_problem(second_hunk, CHAPTER, 14, 16) or "")
    lines = good.splitlines(keepends=True)
    added_after = "".join([*lines, "+an extra line at the end of the context\n"])
    assert "adds lines outside" in (diff_problem(added_after, CHAPTER, 14, 16) or "")
    assert "malformed" in (diff_problem(good + "garbage\n", CHAPTER, 14, 16) or "")


def test_recommendations_match_by_doi_arxiv_id_or_title() -> None:
    names = ["arXiv:2301.00001", "auditing  citations at SCALE", "2301.00001", "Unknown"]
    assert recommended(CANDIDATES, names) == [CANDIDATES[1], CANDIDATES[0]]


def test_render_request_without_a_quote_or_file() -> None:
    seed = SEEDS[0]
    verdict = ClaimVerificationVerdict.model_validate(judged(seed, "NOT_FOUND"))
    text = render_request(make_task(seed, file_path=None), verdict)
    assert "Verdict: NOT_FOUND" in text and "no diff can be proposed" in text
    assert "Quote" not in text and "Numeric mismatch" not in text


# --- the live check of W2-09's "done when" -----------------------------------------


@needs_git
@pytest.mark.live
@pytest.mark.parametrize("seed", SEEDS, ids=[seed.cite_key for seed in SEEDS])
async def test_live_patches_for_seeded_numeric_errors(
    servers: Servers, closing: list[LlmAgent], tmp_path: Path, seed: Seed
) -> None:
    base_url, api_key = os.environ.get("LITELLM_BASE_URL"), os.environ.get("LITELLM_API_KEY")
    if not base_url or not api_key:
        pytest.skip("needs LITELLM_BASE_URL and LITELLM_API_KEY")
    model = litellm_model(os.environ.get("MODEL_STRONG", "openai/gpt-6.1-terra"), base_url, api_key)
    servers.seed(seed)
    corrupted = servers.chapter.read_text()
    patcher = Patcher(servers, closing)
    task = make_task(seed)
    run = await run_claim(task, patcher.build(model), judged(seed))

    patch = run.patch
    assert patch is not None and patch.unified_diff is not None, "no diff was proposed"
    print(f"\n{seed.cite_key}: {patch.rationale}\n{patch.unified_diff}")
    project = tmp_path / "apply" / str(PROJECT)
    shutil.copytree(servers.projects_root / str(PROJECT), project)
    apply(project, patch.unified_diff)
    patched = (project / CHAPTER).read_text()
    old, new = corrupted.splitlines(), patched.splitlines()
    head, tail = seed.line_start - 1, len(old) - seed.line_end
    assert new[:head] == old[:head] and new[len(new) - tail :] == old[len(old) - tail :]
    cited = "\n".join(new[head : len(new) - tail])
    assert seed.right in cited and seed.wrong not in cited
