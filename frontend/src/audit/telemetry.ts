/* What the live workbench derives from a run's progress events (W3-03): each
   claim's state and workflow steps, and the run's counts. Pure functions, so
   they are tested without a browser. */

import type {
  AgentStep,
  PipelineStep,
  ProgressEvent,
  RunCompleted,
  RunFailed,
  VerdictReady,
} from "@/audit/events";
import type { PendingClaim } from "@/audit/ThesisViewer";

export const STEP_LABEL: Record<PipelineStep, string> = {
  cache_router: "Cache router",
  evidence_retriever: "Retriever",
  evidence_sanitizer: "Sanitizer",
  faithfulness_judge: "Judge",
  quote_verifier: "Quote verifier",
  revision_patcher: "Patcher",
  cache_writer: "Cache writer",
};

export interface ClaimProgress {
  claimId: string;
  citeKey: string;
  lineStart: number;
  lineEnd: number;
  steps: Pick<AgentStep, "agent" | "tokens" | "seq">[];
  cacheHit: boolean;
  verdict: VerdictReady | null;
  patchReady: boolean;
}

export interface RunProgress {
  /** In document order, as extracted. */
  claims: ClaimProgress[];
  done: number;
  cacheHits: number;
  /** Tokens the claims' model calls reported (the extractor's are not reported). */
  tokens: number;
  patches: number;
  end: RunCompleted | RunFailed | null;
  lastSeq: number;
}

export function summarize(events: readonly ProgressEvent[]): RunProgress {
  const claims = new Map<string, ClaimProgress>();
  const progress: RunProgress = {
    claims: [],
    done: 0,
    cacheHits: 0,
    tokens: 0,
    patches: 0,
    end: null,
    lastSeq: -1,
  };
  for (const event of events) {
    progress.lastSeq = Math.max(progress.lastSeq, event.seq);
    switch (event.type) {
      case "CLAIM_EXTRACTED": {
        const claim: ClaimProgress = {
          claimId: event.claim_id,
          citeKey: event.cite_key,
          lineStart: event.line_start,
          lineEnd: event.line_end,
          steps: [],
          cacheHit: false,
          verdict: null,
          patchReady: false,
        };
        claims.set(event.claim_id, claim);
        progress.claims.push(claim);
        break;
      }
      case "AGENT_STEP":
        claims.get(event.claim_id)?.steps.push({
          agent: event.agent,
          tokens: event.tokens,
          seq: event.seq,
        });
        progress.tokens += event.tokens;
        break;
      case "CACHE_HIT": {
        const claim = claims.get(event.claim_id);
        if (claim) claim.cacheHit = true;
        progress.cacheHits += 1;
        break;
      }
      case "VERDICT_READY": {
        const claim = claims.get(event.claim_id);
        if (claim) claim.verdict = event;
        progress.done += 1;
        break;
      }
      case "PATCH_READY": {
        const claim = claims.get(event.claim_id);
        if (claim) claim.patchReady = true;
        progress.patches += 1;
        break;
      }
      case "RUN_COMPLETED":
      case "RUN_FAILED":
        progress.end = event;
        break;
    }
  }
  return progress;
}

/** The extracted claims the report does not list yet, for the thesis viewer's
 * pending pills and the header's count; none once the run has ended (a failed
 * run's unfinished claims were never audited). */
export function pendingClaims(
  progress: RunProgress,
  reported: ReadonlySet<string>,
): PendingClaim[] {
  if (progress.end) return [];
  return progress.claims
    // A claim with a verdict stays pending until the report fetched after it lists it.
    .filter((claim) => !reported.has(claim.claimId))
    .map((claim) => ({
      claim_id: claim.claimId,
      cite_key: claim.citeKey,
      line_start: claim.lineStart,
      line_end: claim.lineEnd,
    }));
}

/** "Judge", or "Judge (2nd)" for a step repeated after a failed quote check. */
export function stepLabels(steps: ClaimProgress["steps"]): string[] {
  const seen = new Map<PipelineStep, number>();
  return steps.map(({ agent }) => {
    const count = (seen.get(agent) ?? 0) + 1;
    seen.set(agent, count);
    return count === 1 ? STEP_LABEL[agent] : `${STEP_LABEL[agent]} (${ordinal(count)})`;
  });
}

function ordinal(n: number): string {
  const suffix = n % 10 === 2 && n % 100 !== 12 ? "nd" : n % 10 === 3 && n % 100 !== 13 ? "rd" : "th";
  return `${n}${suffix}`;
}

export function formatTokens(tokens: number): string {
  return tokens >= 1000 ? `${(tokens / 1000).toFixed(1)}k` : String(tokens);
}
