/* Audit progress events, `GET /api/v1/audits/{run_id}/stream` (TDD §7.1, §7.2).

   These types mirror `citeguard_contracts.events`; `contracts/tests/test_frontend_types.py`
   compares them with the Pydantic models, so change both together. Each event is
   one server-sent event: `event:` its type, `id:` its seq, `data:` this JSON. */

import type { EntailmentStatus } from "@/audit/report";

export type ProgressEventType =
  | "CLAIM_EXTRACTED"
  | "AGENT_STEP"
  | "CACHE_HIT"
  | "VERDICT_READY"
  | "PATCH_READY"
  | "RUN_COMPLETED"
  | "RUN_FAILED";

/** The per-claim workflow's nodes that report a finished step (TDD §3.1). */
export type PipelineStep =
  | "cache_router"
  | "evidence_retriever"
  | "evidence_sanitizer"
  | "faithfulness_judge"
  | "quote_verifier"
  | "revision_patcher"
  | "cache_writer";

export interface ClaimExtracted {
  type: "CLAIM_EXTRACTED";
  run_id: string;
  seq: number;
  emitted_at: string;
  claim_id: string;
  file_path: string;
  line_start: number;
  line_end: number;
  cite_key: string;
}

export interface AgentStep {
  type: "AGENT_STEP";
  run_id: string;
  seq: number;
  emitted_at: string;
  claim_id: string;
  agent: PipelineStep;
  tokens: number;
}

export interface CacheHit {
  type: "CACHE_HIT";
  run_id: string;
  seq: number;
  emitted_at: string;
  claim_id: string;
}

export interface VerdictReady {
  type: "VERDICT_READY";
  run_id: string;
  seq: number;
  emitted_at: string;
  claim_id: string;
  status: EntailmentStatus;
  confidence: number;
  cache_hit: boolean;
  ungrounded: boolean;
  suppressed: boolean;
}

export interface PatchReady {
  type: "PATCH_READY";
  run_id: string;
  seq: number;
  emitted_at: string;
  claim_id: string;
  patch_id: string;
}

export interface RunCompleted {
  type: "RUN_COMPLETED";
  run_id: string;
  seq: number;
  emitted_at: string;
  claims_total: number;
  cache_hits: number;
}

export interface RunFailed {
  type: "RUN_FAILED";
  run_id: string;
  seq: number;
  emitted_at: string;
  error: string;
}

export type ProgressEvent =
  | ClaimExtracted
  | AgentStep
  | CacheHit
  | VerdictReady
  | PatchReady
  | RunCompleted
  | RunFailed;

export const EVENT_TYPES: readonly ProgressEventType[] = [
  "CLAIM_EXTRACTED",
  "AGENT_STEP",
  "CACHE_HIT",
  "VERDICT_READY",
  "PATCH_READY",
  "RUN_COMPLETED",
  "RUN_FAILED",
];

export const isTerminal = (event: ProgressEvent) =>
  event.type === "RUN_COMPLETED" || event.type === "RUN_FAILED";
