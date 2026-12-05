"""The agents assembled into runnable pieces (TDD §3.1, §3.5).

`ClaimExtraction` wraps `claim_extractor` in a runner; `ClaimPipeline` joins
the three per-claim agents with the deterministic nodes into the workflow of
`build_claim_workflow` and runs one claim per session. Both are built once per
process and ablation profile and serve every claim of that profile: the MCP
toolsets keep one session per project, and each claim gets its own ADK
session, started with `initial_state(task)`.

The models and MCP endpoints come in as an `AgentConfig`, which
`AuditSettings.agent_config()` builds for production and tests build with
scripted models and in-process servers.

Under the `mono` profile `ClaimPipeline` assembles the single agent
(`mono_auditor`, W3-09) in the workflow of `build_mono_workflow` instead.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final

from citeguard_contracts import AblationProfile, switches
from google.adk.agents import LlmAgent
from google.adk.events.event import Event
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions.base_session_service import BaseSessionService
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.adk.workflow import Workflow
from google.genai import types
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.claim_extractor import (
    ExtractionRequest,
    GroundedClaims,
    build_claim_extractor,
    extract_claims,
)
from app.agents.evidence_retriever import build_evidence_retriever
from app.agents.faithfulness_judge import build_faithfulness_judge
from app.agents.mcp import McpEndpoint
from app.agents.mono_auditor import build_mono_auditor
from app.agents.revision_patcher import build_revision_patcher
from app.audit.extraction_cache import (
    CachedExtractor,
    ExtractionCache,
    LatexChapterReader,
    extractor_version,
)
from app.audit.steps import StepTracker
from app.db.repositories import PaperRepository
from app.pipeline.cache import ClaimCache
from app.pipeline.mono import build_mono_workflow
from app.pipeline.nodes import build_deterministic_nodes
from app.pipeline.state import RESULT, ClaimResult, ClaimTask, initial_state
from app.pipeline.workflow import build_claim_workflow

APP_NAME: Final = "citeguard"
EXTRACTION_APP_NAME: Final = "citeguard_extraction"


class ClaimRunError(RuntimeError):
    """The workflow ended without a result for the claim."""


@dataclass(frozen=True)
class AgentConfig:
    """What the agents are built from: the two model tiers and the three servers."""

    fast: BaseLlm
    strong: BaseLlm
    latex: McpEndpoint
    corpus: McpEndpoint
    academic: McpEndpoint


async def _close_toolsets(agents: list[LlmAgent]) -> None:
    # A runner built on a node does not close the toolsets of the agents in it.
    for agent in agents:
        for tool in agent.tools:
            if isinstance(tool, McpToolset):
                await tool.close()


class ClaimExtraction:
    """`claim_extractor` and its runner, behind the extraction cache when one is
    given (`app.audit.extraction_cache`): an unchanged chapter is then answered
    without a model call."""

    def __init__(
        self,
        config: AgentConfig,
        session_service: BaseSessionService | None = None,
        cache: ExtractionCache | None = None,
    ) -> None:
        self.agent = build_claim_extractor(
            config.fast, config.latex.url, config.latex.token, config.latex.httpx_client_factory
        )
        self.runner = Runner(
            agent=self.agent,
            app_name=EXTRACTION_APP_NAME,
            session_service=session_service or InMemorySessionService(),
        )
        self.cached = (
            CachedExtractor(
                self.extract_uncached,
                LatexChapterReader(config.latex),
                cache,
                extractor_version(config.fast.model),
            )
            if cache is not None
            else None
        )

    async def extract(self, request: ExtractionRequest) -> GroundedClaims:
        if self.cached is not None:
            return await self.cached.extract(request)
        return await self.extract_uncached(request)

    async def extract_uncached(self, request: ExtractionRequest) -> GroundedClaims:
        return await extract_claims(self.runner, request, user_id=request.user_id)

    async def close(self) -> None:
        await _close_toolsets([self.agent])


class ClaimPipeline:
    """The per-claim workflow with the real agents, built for one profile: the
    three agents of TDD §3.1, or the single agent under `mono`."""

    def __init__(
        self,
        config: AgentConfig,
        profile: AblationProfile,
        cache: ClaimCache,
        session_service: BaseSessionService | None = None,
    ) -> None:
        self.profile = profile
        nodes = build_deterministic_nodes(cache)
        self.agents: list[LlmAgent]
        self.workflow: Workflow
        if not switches(profile).multi_agent:
            mono = build_mono_auditor(
                config.strong, config.latex, config.corpus, config.academic, profile
            )
            self.agents = [mono]
            self.workflow = build_mono_workflow(nodes, mono_auditor=mono)
        else:
            retriever = build_evidence_retriever(
                config.fast, config.corpus, config.academic, profile
            )
            judge = build_faithfulness_judge(
                config.strong, profile, corpus=config.corpus, academic=config.academic
            )
            patcher = build_revision_patcher(config.strong, config.latex, config.academic, profile)
            self.agents = [retriever, judge, patcher]
            self.workflow = build_claim_workflow(
                nodes, evidence_retriever=retriever, faithfulness_judge=judge,
                revision_patcher=patcher,
            )  # fmt: skip
        self.runner = Runner(
            node=self.workflow,
            app_name=APP_NAME,
            session_service=session_service or InMemorySessionService(),
        )

    async def run(
        self, task: ClaimTask, on_event: Callable[[Event], Awaitable[None]] | None = None
    ) -> ClaimResult:
        """Runs one claim in a new session (its ID is the claim's) and returns
        what `result_emitter` produced. `on_event` sees every event of the run
        (the injection suite records the agents' tool calls with it)."""
        if task.ablation_profile != self.profile:
            raise ValueError(
                f"the pipeline was built for {self.profile.value!r}, "
                f"the claim runs {task.ablation_profile.value!r}"
            )
        sessions = self.runner.session_service
        session = await sessions.create_session(
            app_name=APP_NAME,
            user_id=task.user_id,
            state=initial_state(task),
            session_id=str(task.claim_id),
        )
        # The nodes read the claim from the session state; the message only starts the run.
        message = types.Content(role="user", parts=[types.Part(text="audit the claim")])
        # Each finished node is reported to the step listener, if one is set (W3-03).
        steps = StepTracker()
        async for event in self.runner.run_async(
            user_id=task.user_id, session_id=session.id, new_message=message
        ):
            await steps.observe(event)
            if on_event is not None:
                await on_event(event)
        await steps.finish()
        final = await sessions.get_session(
            app_name=APP_NAME, user_id=task.user_id, session_id=session.id
        )
        payload = final.state.get(RESULT) if final is not None else None
        if payload is None:
            raise ClaimRunError(f"the workflow produced no result for claim {task.claim_id}")
        return ClaimResult.model_validate(payload)

    def agent(self, name: str) -> LlmAgent:
        """The workflow's agent called `name`; KeyError when this profile has none."""
        for agent in self.agents:
            if agent.name == name:
                return agent
        raise KeyError(f"the {self.profile.value!r} pipeline has no agent {name!r}")

    async def close(self) -> None:
        await _close_toolsets(self.agents)


async def cited_paper_hash(
    sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID, cite_key: str
) -> str | None:
    """`ClaimTask.doc_sha256`: the hash of the cited paper when it is indexed in
    the project, otherwise `None`. A paper still being ingested counts as
    missing, so a NOT_FOUND verdict reached before its chunks exist is never
    cached under its hash."""
    async with sessions() as session:
        paper = await PaperRepository(session).get_by_cite_key(project_id, cite_key)
    if paper is None or paper.ingest_status != "INDEXED":
        return None
    return paper.doc_sha256
