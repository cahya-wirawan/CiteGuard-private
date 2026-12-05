"""What the per-claim workflow's nodes exchange (TDD §3.1).

One claim runs in one ADK session. The audit worker puts the `ClaimTask` into
the session state under `TASK` (`initial_state`), and every node reads it from
there. The other keys below are written by the nodes in graph order. Keys with
the `temp:` prefix live for one invocation only and are never persisted by the
session service (TDD §6.4), which keeps the evidence text out of
`adk_sessions`.

Contracts for the agents of W2-08 and W2-09:

* `evidence_retriever` writes the chunks it retrieved, as `ChunkHit` objects,
  under `RETRIEVED_CHUNKS`, and graph context text under `GRAPH_CONTEXT`.
* `faithfulness_judge` receives a `JudgeRequest` as its input and returns a
  `ClaimVerificationVerdict` (a model, a dict, JSON text or a `Content` with
  JSON text). When its answer cannot be the node's output (a verdict given
  through `record_audit_verdict`, or a structured answer that fails
  validation), it leaves the output empty and puts the answer under
  `JUDGE_OUTPUT` for `quote_verifier`.
* `revision_patcher` stores the checked `RevisionPatch` under `PATCH`, or
  `None` when it proposes nothing. Its model's own answer, a `PatchDecision`,
  is its `output_key` (`PATCH_DECISION`); the diff and the candidate papers
  are taken from the tool results (`PATCH_DIFF`, `PATCH_CANDIDATES`), never
  from the model's text.
"""

import uuid
from typing import Annotated, Any, Final, Literal

from citeguard_contracts import (
    AblationProfile,
    ClaimVerificationVerdict,
    ExtractedClaim,
)
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

from app.pipeline.fingerprint import claim_fingerprint

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

# The judge is asked again at most twice after its first answer (TDD §3.1).
MAX_QUOTE_RETRIES: Final = 2

# Routes emitted by the deterministic nodes, as in the edges of TDD §3.1.
CACHE_HIT: Final = "CACHE_HIT"
CACHE_MISS: Final = "CACHE_MISS"
RETRY_JUDGE: Final = "RETRY_JUDGE"
VERIFIED_OK: Final = "VERIFIED_OK"
NEEDS_PATCH: Final = "NEEDS_PATCH"
UNGROUNDED: Final = "UNGROUNDED"

# Session state keys.
TASK: Final = "claim_task"
# The run's scope, read by the MCP header provider (app.agents.mcp). The
# claim_extractor session holds these two keys as well.
PROJECT_ID: Final = "project_id"
ABLATION_PROFILE: Final = "ablation_profile"
FINGERPRINT: Final = "claim_fingerprint"
VERDICT: Final = "verdict"
PATCH: Final = "patch"
CACHE_HIT_FLAG: Final = "cache_hit"
UNGROUNDED_FLAG: Final = "ungrounded"
UNGROUNDED_REASON: Final = "ungrounded_reason"
QUOTE_RETRIES: Final = "quote_retry_count"
SCHEMA_FAILURES: Final = "schema_failure_count"
RESULT: Final = "claim_result"
RETRIEVED_CHUNKS: Final = "temp:retrieved_chunks"
GRAPH_CONTEXT: Final = "temp:graph_context"
SANITIZED_CHUNKS: Final = "temp:sanitized_chunks"
EVIDENCE: Final = "temp:evidence"
JUDGE_OUTPUT: Final = "temp:judge_output"
RETRIEVER_TOOL_CALLS: Final = "temp:retriever_tool_calls"
# revision_patcher's working keys. It runs after quote_verifier has cleared the
# judge loop's keys, so they are not in TEMP_KEYS; it resets them itself.
PATCH_DECISION: Final = "temp:patch_decision"
PATCH_DIFF: Final = "temp:patch_diff"
PATCH_CANDIDATES: Final = "temp:patch_candidates"
PATCHER_TOOL_CALLS: Final = "temp:patcher_tool_calls"
# The single agent of the `mono` profile (app.agents.mono_auditor): its answer
# and its tool calls. The diff and candidates it finds use PATCH_DIFF and
# PATCH_CANDIDATES, as the patcher's do.
MONO_OUTPUT: Final = "temp:mono_output"
MONO_TOOL_CALLS: Final = "temp:mono_tool_calls"
TEMP_KEYS: Final = (
    RETRIEVED_CHUNKS,
    GRAPH_CONTEXT,
    SANITIZED_CHUNKS,
    EVIDENCE,
    JUDGE_OUTPUT,
    RETRIEVER_TOOL_CALLS,
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ClaimTask(_Model):
    """One claim to audit, as the audit worker hands it to the workflow."""

    claim_id: uuid.UUID
    project_id: uuid.UUID
    audit_run_id: uuid.UUID | None = None
    claim: ExtractedClaim
    doc_sha256: Sha256 | None = Field(
        ...,
        description="Hash of the cited paper in this project; None while the paper "
        "is not indexed, in which case the claim is cached under an empty hash",
    )
    ablation_profile: AblationProfile = AblationProfile.FULL
    file_path: str | None = Field(
        default=None,
        description="The chapter file the claim is in, relative to the project "
        "(`ExtractedClaimBatch.file_path`); revision_patcher needs it for a diff",
    )
    user_id: str = Field(
        default="audit-worker",
        description="The ADK session's user: the author who started the run (the "
        "worker sets it), so that traces and sessions name them",
    )

    @property
    def cite_key(self) -> str:
        return self.claim.cite_key

    def fingerprint(self) -> str:
        """The claim cache key. A claim whose paper is not indexed is keyed with
        an empty document hash: its verdict (no evidence, so `NOT_FOUND`) is
        cached too, and the key changes once the paper is indexed."""
        return claim_fingerprint(self.claim.claim_text, self.cite_key, self.doc_sha256 or "")


def initial_state(task: ClaimTask) -> dict[str, Any]:
    """The session state to start a claim's workflow with."""
    return {
        TASK: task.model_dump(mode="json"),
        PROJECT_ID: str(task.project_id),
        ABLATION_PROFILE: task.ablation_profile.value,
    }


class SanitizedChunk(_Model):
    """A retrieved chunk after `evidence_sanitizer`: the text the judge saw, which
    is also the text `quote_verifier` checks quotes against."""

    chunk_id: uuid.UUID
    cite_key: str
    doc_sha256: Sha256
    page_number: int = Field(..., ge=1)
    text: str
    flags: list[str] = Field(default_factory=list)


class JudgeRequest(_Model):
    """The input of `faithfulness_judge`: the claim and the rendered evidence.
    On a retry `attempt` counts up and `feedback` says what was wrong."""

    claim_id: uuid.UUID
    cite_key: str
    claim_text: str
    evidence: str
    attempt: int = Field(default=0, ge=0, le=MAX_QUOTE_RETRIES)
    feedback: str | None = None


class CachedResult(_Model):
    """What `verified_claim_cache.cached_verdict` holds: the verdict and, for a
    claim that needed one, the patch, so a warm re-run needs no model call."""

    format: Literal[1] = 1
    verdict: ClaimVerificationVerdict
    patch: JsonValue = None


class ClaimResult(_Model):
    """The outcome of one claim, produced by `result_emitter`."""

    claim_id: uuid.UUID
    cite_key: str
    claim_fingerprint: str | None
    verdict: ClaimVerificationVerdict
    cache_hit: bool = False
    ungrounded: bool = False
    ungrounded_reason: str | None = None
    quote_retry_count: int = 0
    schema_failure_count: int = 0
    patch: JsonValue = None

    def verdict_payload(self) -> dict[str, Any]:
        """`claim_audits.verdict_payload`: the verdict plus the `ungrounded` flag
        the UI uses to mark a claim for manual review (TDD §3.1)."""
        payload = self.verdict.model_dump(mode="json")
        payload["ungrounded"] = self.ungrounded
        if self.ungrounded_reason is not None:
            payload["ungrounded_reason"] = self.ungrounded_reason
        return payload
