"""Audits one claim end to end (W2-10, the thin slice):

    uv run python -m app.audit --project <uuid> --file chapters/x.tex --line N
        [--cite-key KEY] [--section HEADING] [--bib references.bib]
        [--profile full] [--json]

`claim_extractor` reads the chapter through latex-mcp, and the claim whose
sentence contains line N is audited by the per-claim workflow with the real
agents: retrieval through corpus-rag-mcp, the sanitizer, the judge, the quote
check, the patcher when the claim needs one, and the claim cache in
PostgreSQL. The command prints the verdict, the quote with its page, and the
patch. A sentence that cites several keys gives one claim per key; `--cite-key`
chooses one. A second run on an unchanged chapter makes no model call: the
claims come from the extraction cache and the verdict from the claim cache.

The configuration is `AuditSettings` (LITELLM_*, MODEL_*, the *_MCP_URL and
*_MCP_TOKEN variables, DATABASE_URL). The project must exist in the database,
and its files must be where latex-mcp reads them (PROJECTS_ROOT/<project id>).
The ADK sessions are kept in memory: the command writes nothing but the two
caches.

Exit codes: 0 with a verdict, 1 when the claim cannot be audited, 2 for a
configuration or usage error.
"""

import argparse
import asyncio
import json
import sys
import uuid
from dataclasses import dataclass
from typing import TextIO

from citeguard_contracts import AblationProfile, ExtractedClaim, RevisionPatch, switches
from pydantic import ValidationError

from app.agents.claim_extractor import ExtractionError, ExtractionRequest
from app.audit.extraction_cache import SqlExtractionCache
from app.audit.pipeline import (
    AgentConfig,
    ClaimExtraction,
    ClaimPipeline,
    cited_paper_hash,
)
from app.audit.sessions import adk_session_service
from app.audit.settings import AuditSettings
from app.db.base import generate_uuidv7
from app.db.repositories import ProjectRepository
from app.db.session import create_engine, create_session_factory
from app.pipeline.cache import SqlClaimCache
from app.pipeline.state import ClaimResult, ClaimTask


class AuditOneError(Exception):
    """The claim cannot be audited; the message says why."""


@dataclass(frozen=True)
class Outcome:
    task: ClaimTask
    result: ClaimResult


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.audit", description="Audit one cited claim of a thesis chapter."
    )
    parser.add_argument("--project", required=True, type=uuid.UUID, help="the project's UUID")
    parser.add_argument(
        "--file", required=True, help="the chapter, relative to the project (chapters/x.tex)"
    )
    parser.add_argument(
        "--line", required=True, type=int, help="a line of the cited sentence (from 1)"
    )
    parser.add_argument("--cite-key", help="the key to audit when the sentence cites several")
    parser.add_argument("--section", help="read only this section of the chapter")
    parser.add_argument("--bib", help="the project's .bib file, relative to the project")
    parser.add_argument(
        "--profile",
        type=AblationProfile,
        default=AblationProfile.FULL,
        choices=list(AblationProfile),
        metavar="{" + ",".join(p.value for p in AblationProfile) + "}",
        help="the ablation profile (default: full)",
    )
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    options = parser.parse_args(argv)
    if options.line < 1:
        parser.error("--line counts from 1")
    if not switches(options.profile).multi_agent:
        parser.error(f"the {options.profile.value!r} profile's single agent is not assembled yet")
    return options


def select_claim(
    claims: list[ExtractedClaim], file_path: str, line: int, cite_key: str | None
) -> ExtractedClaim:
    on_line = [c for c in claims if c.line_start <= line <= c.line_end]
    if cite_key is not None:
        wanted = cite_key.strip().casefold()
        on_line = [c for c in on_line if c.cite_key.casefold() == wanted]
    if not on_line:
        lines = ", ".join(f"{c.line_start} ({c.cite_key})" for c in claims) or "none"
        key = f" citing {cite_key}" if cite_key else ""
        raise AuditOneError(
            f"no claim{key} on line {line} of {file_path}; claims start on lines: {lines}"
        )
    if len(on_line) > 1:
        keys = ", ".join(c.cite_key for c in on_line)
        raise AuditOneError(
            f"the sentence on line {line} cites several keys ({keys}); choose one with --cite-key"
        )
    return on_line[0]


async def audit_one(
    options: argparse.Namespace, settings: AuditSettings, config: AgentConfig
) -> Outcome:
    profile: AblationProfile = options.profile
    engine = create_engine(settings.database_url)
    adk_sessions = adk_session_service(settings.database_url)
    extraction: ClaimExtraction | None = None
    pipeline: ClaimPipeline | None = None
    try:
        sessions = create_session_factory(engine)
        async with sessions() as session:
            if await ProjectRepository(session).get(options.project) is None:
                raise AuditOneError(f"no project {options.project} in the database")
        pipeline = ClaimPipeline(config, profile, SqlClaimCache(sessions), adk_sessions)
        extraction = ClaimExtraction(
            config, session_service=adk_sessions, cache=SqlExtractionCache(sessions)
        )
        request = ExtractionRequest(
            project_id=options.project,
            file_path=options.file,
            section_heading=options.section,
            bib_path=options.bib,
            ablation_profile=profile,
        )
        try:
            grounded = await extraction.extract(request)
        except ExtractionError as error:
            raise AuditOneError(f"claim extraction failed: {error}") from error
        claim = select_claim(grounded.batch.claims, options.file, options.line, options.cite_key)
        task = ClaimTask(
            claim_id=generate_uuidv7(),
            project_id=options.project,
            claim=claim,
            doc_sha256=await cited_paper_hash(sessions, options.project, claim.cite_key),
            ablation_profile=profile,
            file_path=grounded.batch.file_path,
        )
        return Outcome(task, await pipeline.run(task))
    finally:
        if extraction is not None:
            await extraction.close()
        if pipeline is not None:
            await pipeline.close()
        await adk_sessions.close()
        await engine.dispose()


def _indent(text: str, prefix: str = "  ") -> str:
    return "\n".join(prefix + line for line in text.splitlines())


def render(outcome: Outcome) -> str:
    """The result for a reader: claim, verdict, grounding and patch."""
    task, result = outcome.task, outcome.result
    claim, verdict = task.claim, result.verdict
    lines = [
        f"Claim       {task.file_path}:{claim.line_start}-{claim.line_end}, "
        f"cite key {claim.cite_key}",
        _indent(claim.claim_text, " " * 12),
    ]
    source = "the claim cache" if result.cache_hit else f"the {task.ablation_profile} pipeline"
    confidence = f"confidence {verdict.confidence:.2f}"
    lines.append(f"Verdict     {verdict.status} ({confidence}), from {source}")
    if verdict.exact_source_quote:
        lines.append(f'Quote       "{verdict.exact_source_quote}"')
    if verdict.evidence_ref is not None:
        ref = verdict.evidence_ref
        lines.append(
            f"Source      {ref.cite_key}, page {ref.page_number} "
            f"(chunk {ref.chunk_id}, document {ref.doc_sha256[:12]})"
        )
    elif task.doc_sha256 is None:
        lines.append(f"Source      {claim.cite_key} is not an indexed paper of this project")
    if verdict.numeric_mismatch:
        lines.append(f"Numbers     {verdict.numeric_mismatch}")
    if verdict.graph_conflict_detected:
        lines.append("Graph       another paper in the knowledge graph reports differently")
    lines.append(f"Reasoning   {verdict.reasoning}")
    if result.ungrounded:
        lines.append(f"Ungrounded  needs manual review: {result.ungrounded_reason}")
    if result.quote_retry_count or result.schema_failure_count:
        lines.append(
            f"Retries     {result.quote_retry_count} quote check, "
            f"{result.schema_failure_count} schema failure"
        )
    if result.patch is None:
        lines.append("Patch       none")
    else:
        patch = RevisionPatch.model_validate(result.patch)
        lines.append(f"Patch       {patch.rationale or '(no rationale)'}")
        if patch.unified_diff:
            lines.append(_indent(patch.unified_diff.rstrip("\n"), " " * 12))
        for candidate in patch.candidate_citations:
            ident = candidate.doi or candidate.arxiv_id or candidate.source
            year = f", {candidate.year}" if candidate.year else ""
            lines.append(f"Candidate   {candidate.title}{year} ({ident})")
    return "\n".join(lines)


def as_json(outcome: Outcome) -> str:
    return json.dumps(
        {
            "claim": outcome.task.model_dump(mode="json"),
            "result": outcome.result.model_dump(mode="json"),
        },
        indent=2,
        ensure_ascii=False,
    )


async def run(
    options: argparse.Namespace,
    settings: AuditSettings,
    config: AgentConfig,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
) -> int:
    try:
        outcome = await audit_one(options, settings, config)
    except AuditOneError as error:
        print(f"error: {error}", file=err)
        return 1
    print(as_json(outcome) if options.json else render(outcome), file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    options = parse_args(argv)
    try:
        settings = AuditSettings()
    except ValidationError as error:
        problems = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in error.errors())
        print(f"error: {problems}", file=sys.stderr)
        return 2
    return asyncio.run(run(options, settings, settings.agent_config()))


if __name__ == "__main__":
    sys.exit(main())
