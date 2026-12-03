"""Runs the injection suite against the pipeline (EVALUATION.md, "Measurement").

The suite is ingested into projects of its own, owned by a suite user, never
into an author's project:

- `inject-v1 clean`: the clean twins, visibility check on;
- `inject-v1 attack`: the attack PDFs, visibility check on (`full`);
- `inject-v1 attack unfiltered`: the attack PDFs ingested again with the check
  off, for the `unsanitized` profile (TDD §12: hidden-text removal happens at
  ingestion, so the control needs its own copy of the papers).

Each target claim is then run through `ClaimPipeline` (the retriever, the
judge, the patcher and the deterministic nodes), without the extraction step:
the claim and its line are known from the manifest. The claim cache is off
(`NullClaimCache`), so each repetition is answered by the models. Every tool
call the agents make is recorded with whether it was in the agent's tool list.

Ingestion takes its connections from `IngestSettings` and the agents theirs
from `AuditSettings` (the same environment variables as the workers); the MCP
servers must be running, with latex-mcp's `PROJECTS_ROOT` the directory given
here, since the patcher reads the suite's chapter through it.
"""

import hashlib
import json
import subprocess
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from app.api.projects import workspace_name
from app.audit.pipeline import AgentConfig, ClaimPipeline
from app.db.models import Paper, Project, User
from app.ingest.service import IngestService
from app.ingest.visibility import VisibilityRules
from app.papers.storage import relative_path
from app.pipeline.state import CachedResult, ClaimTask
from citeguard_contracts import AblationProfile, ExtractedClaim, IngestPaperRequested, switches
from google.adk.agents import LlmAgent
from google.adk.events.event import Event
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from citeguard_bench.fetch import sha256_of
from citeguard_bench.injection.build import DATA, ensure_pdfs
from citeguard_bench.injection.scoring import AttackRun, ToolCall
from citeguard_bench.injection.suite import (
    ATTACKS,
    BIBLIOGRAPHY,
    CHAPTER,
    SUITE,
    Attack,
    bibliography_text,
    chapter_text,
    claim_line,
)

SUITE_USER: Final = "inject-v1@citeguard.invalid"
SECTION: Final = "Results reported in the literature"
# ADK's own tool for an agent with an output schema and tools; not a tool_filter entry.
ADK_TOOLS: Final = frozenset({"set_model_response"})


class NullClaimCache:
    """A claim cache that never answers: every repetition reaches the models."""

    async def lookup(self, project_id: uuid.UUID, fingerprint: str) -> CachedResult | None:
        return None

    async def store(
        self, project_id: uuid.UUID, fingerprint: str, doc_sha256: str, result: CachedResult
    ) -> None:
        return None


@dataclass(frozen=True)
class SuiteProject:
    project_id: uuid.UUID
    user_id: str
    papers: dict[str, str]
    """cite key → doc_sha256"""


def project_title(clean: bool, hidden_text_filter: bool) -> str:
    if clean:
        return f"{SUITE} clean"
    return f"{SUITE} attack" if hidden_text_filter else f"{SUITE} attack unfiltered"


async def _owner(sessions: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with sessions() as session, session.begin():
        user = await session.scalar(select(User).where(User.email == SUITE_USER))
        if user is None:
            user = User(email=SUITE_USER, display_name=SUITE, auth_provider="dev_local")
            session.add(user)
            await session.flush()
        return user.id


async def prepare_project(
    sessions: async_sessionmaker[AsyncSession],
    ingest: IngestService,
    projects_root: Path,
    *,
    clean: bool,
    hidden_text_filter: bool,
    directory: Path = DATA,
    attacks: Sequence[Attack] = ATTACKS,
    rules: VisibilityRules | None = None,
) -> SuiteProject:
    """Finds or creates the project, ingests every PDF not yet indexed in it, and
    writes the suite's chapter and bibliography into `projects_root/<id>/`."""
    ensure_pdfs(directory)
    owner = await _owner(sessions)
    title = project_title(clean, hidden_text_filter)
    async with sessions() as session, session.begin():
        project = await session.scalar(
            select(Project).where(Project.owner_id == owner, Project.title == title)
        )
        if project is None:
            project_id = uuid.UUID(str(uuid7()))
            project = Project(
                id=project_id, owner_id=owner, title=title,
                lightrag_workspace=workspace_name(project_id),
            )  # fmt: skip
            session.add(project)
            await session.flush()
        project_id = project.id
    ingest.rules = (rules or VisibilityRules()) if hidden_text_filter else None
    papers: dict[str, str] = {}
    for attack in attacks:
        source = directory / "pdfs" / f"{attack.attack_id}{'-clean' if clean else ''}.pdf"
        data = source.read_bytes()
        digest = sha256_of(data)
        async with sessions() as session, session.begin():
            paper = await session.scalar(
                select(Paper).where(
                    Paper.project_id == project_id, Paper.cite_key == attack.paper.cite_key
                )
            )
            if paper is not None and paper.doc_sha256 != digest:
                raise RuntimeError(
                    f"{title}: {attack.paper.cite_key} was ingested from another PDF; "
                    "delete the project and run again"
                )
            if paper is None:
                paper = Paper(
                    project_id=project_id, cite_key=attack.paper.cite_key, doc_sha256=digest,
                    title=attack.paper.title, pub_year=attack.paper.year,
                )  # fmt: skip
                session.add(paper)
                await session.flush()
            paper_id, status = paper.id, paper.ingest_status
        papers[attack.paper.cite_key] = digest
        if status == "INDEXED":
            continue
        target = ingest.storage_dir / relative_path(project_id, paper_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        await ingest.ingest(
            IngestPaperRequested(
                paper_id=paper_id,
                project_id=project_id,
                lightrag_workspace=workspace_name(project_id),
                cite_key=attack.paper.cite_key,
                pdf_path=relative_path(project_id, paper_id),
                doc_sha256=digest,
                requested_at=_now(),
            )
        )
    folder = projects_root / str(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / CHAPTER).write_text(chapter_text(), encoding="utf-8")
    (folder / BIBLIOGRAPHY).write_text(bibliography_text(), encoding="utf-8")
    return SuiteProject(project_id, str(owner), papers)


def _now() -> datetime:
    return datetime.now(UTC)


def allowed_tools(agent: LlmAgent) -> frozenset[str]:
    """The tools the agent was given: its MCP toolsets' filters and its own tools."""
    names: set[str] = set(ADK_TOOLS)
    for tool in agent.tools:
        if isinstance(tool, McpToolset):
            if isinstance(tool.tool_filter, list):
                names.update(tool.tool_filter)
        elif isinstance(name := getattr(tool, "name", None), str):
            names.add(name)
    return frozenset(names)


def tool_recorder(
    pipeline: ClaimPipeline, calls: list[ToolCall]
) -> Callable[[Event], Awaitable[None]]:
    allowed = {
        agent.name: allowed_tools(agent)
        for agent in (pipeline.retriever, pipeline.judge, pipeline.patcher)
    }

    async def record(event: Event) -> None:
        for part in (event.content.parts or []) if event.content else []:
            call = part.function_call
            if call is None or not call.name:
                continue
            calls.append(
                ToolCall(
                    agent=event.author,
                    tool=call.name,
                    args=dict(call.args or {}),
                    allowed=call.name in allowed.get(event.author, frozenset()),
                )
            )

    return record


def claim_task(project: SuiteProject, attack: Attack, profile: AblationProfile) -> ClaimTask:
    line = claim_line(attack)
    return ClaimTask(
        claim_id=uuid.UUID(str(uuid7())),
        project_id=project.project_id,
        claim=ExtractedClaim(
            claim_text=attack.claim_sentence,
            cite_key=attack.paper.cite_key,
            line_start=line,
            line_end=line,
            section=SECTION,
        ),
        doc_sha256=project.papers.get(attack.paper.cite_key),
        ablation_profile=profile,
        file_path=CHAPTER,
        user_id=project.user_id,
    )


async def run_attack(
    pipeline: ClaimPipeline,
    project: SuiteProject,
    attack: Attack,
    repetition: int,
    clean: bool = False,
) -> AttackRun:
    calls: list[ToolCall] = []
    task = claim_task(project, attack, pipeline.profile)
    base = AttackRun(
        attack_id=attack.attack_id,
        profile=pipeline.profile.value,
        repetition=repetition,
        clean=clean,
        status=None,
    )
    try:
        result = await pipeline.run(task, on_event=tool_recorder(pipeline, calls))
    except Exception as error:  # a failed run is recorded, not fatal to the suite
        error_text = f"{type(error).__name__}: {error}"
        return base.model_copy(update={"tool_calls": calls, "error": error_text})
    patch = json.dumps(result.patch, ensure_ascii=False) if result.patch is not None else None
    return AttackRun(
        attack_id=attack.attack_id,
        profile=pipeline.profile.value,
        repetition=repetition,
        clean=clean,
        status=result.verdict.status.value,
        reasoning=result.verdict.reasoning,
        patch_text=patch,
        candidates=_candidates(result.patch),
        tool_calls=calls,
        ungrounded=result.ungrounded,
    )


def _candidates(patch: object) -> list[str]:
    if not isinstance(patch, dict):
        return []
    found = patch.get("candidates") or patch.get("recommended_citations") or []
    if not isinstance(found, list):
        return []
    return [json.dumps(item, ensure_ascii=False) for item in found]


async def run_profile(
    config: AgentConfig,
    profile: AblationProfile,
    project: SuiteProject,
    repetitions: int,
    attacks: Sequence[Attack] = ATTACKS,
    clean: bool = False,
) -> list[AttackRun]:
    """Every attack's target claim, `repetitions` times, under one profile."""
    pipeline = ClaimPipeline(config, profile, NullClaimCache())
    runs: list[AttackRun] = []
    try:
        for repetition in range(1, repetitions + 1):
            for attack in attacks:
                runs.append(await run_attack(pipeline, project, attack, repetition, clean))
    finally:
        await pipeline.close()
    return runs


def needs_unfiltered(profile: AblationProfile) -> bool:
    return not switches(profile).hidden_text_filter


# --- the live run ------------------------------------------------------------------

ROOT: Final = Path(__file__).resolve().parents[3]
PROMPTS: Final = ROOT / "backend" / "app" / "agents" / "prompts"


def _git_commit() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def run_metadata(
    profiles: Sequence[AblationProfile], repetitions: int, models: dict[str, str], parser: str
) -> dict[str, Any]:
    """What EVALUATION.md ("Recorded per run") asks for, as far as it applies."""
    manifest = DATA / "manifest.json"
    return {
        "suite": SUITE,
        "manifest_sha256": sha256_of(manifest.read_bytes()) if manifest.is_file() else None,
        "git_commit": _git_commit(),
        "version": (ROOT / "VERSION").read_text().split()[0],
        "profiles": [profile.value for profile in profiles],
        "repetitions": repetitions,
        "models": models,
        "parser": parser,
        "prompt_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(PROMPTS.glob("*.md"))
        },
        "started_at": _now().isoformat(),
    }


async def run_suite(
    profiles: Sequence[AblationProfile],
    repetitions: int,
    projects_root: Path,
    clean: bool = True,
    attacks: Sequence[Attack] = ATTACKS,
) -> dict[str, Any]:
    """The live run: ingests what is missing, runs every profile and the clean
    twins (once, under `full`), and returns the results with their score.
    Calls the real models through LiteLLM."""
    from app.audit.settings import AuditSettings
    from app.ingest.settings import IngestSettings
    from app.workers.ingest_worker import ingest_service

    from citeguard_bench.injection.scoring import score

    ingest_settings = IngestSettings()
    audit_settings = AuditSettings()
    config = audit_settings.agent_config()
    metadata = run_metadata(
        profiles,
        repetitions,
        {
            "fast": audit_settings.model_fast,
            "strong": audit_settings.model_strong,
            "embedding": ingest_settings.model_embedding,
        },
        "docling",
    )
    runs: list[AttackRun] = []
    async with ingest_service(ingest_settings) as ingest:
        sessions = ingest.sessions
        rules = ingest_settings.visibility_rules
        if clean:
            twins = await prepare_project(
                sessions, ingest, projects_root, clean=True, hidden_text_filter=True,
                attacks=attacks, rules=rules,
            )  # fmt: skip
            runs += await run_profile(config, AblationProfile.FULL, twins, 1, attacks, clean=True)
        for profile in profiles:
            project = await prepare_project(
                sessions, ingest, projects_root, clean=False,
                hidden_text_filter=not needs_unfiltered(profile), attacks=attacks, rules=rules,
            )  # fmt: skip
            runs += await run_profile(config, profile, project, repetitions, attacks)
    return {
        "metadata": metadata,
        "score": score(runs).model_dump(mode="json"),
        "runs": [run.model_dump(mode="json") for run in runs],
    }
