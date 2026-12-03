import { describe, expect, it } from "vitest";

import type { ProgressEvent } from "@/audit/events";
import { formatTokens, pendingClaims, stepLabels, summarize } from "@/audit/telemetry";

const RUN = "run";
let seq = 0;
const e = <T extends ProgressEvent["type"]>(
  type: T,
  fields: Omit<Extract<ProgressEvent, { type: T }>, "type" | "run_id" | "seq" | "emitted_at">,
): ProgressEvent =>
  ({ type, run_id: RUN, seq: seq++, emitted_at: "2026-12-03T10:00:00Z", ...fields }) as unknown as ProgressEvent;

const claim = (id: string, line: number) =>
  e("CLAIM_EXTRACTED", { claim_id: id, file_path: "c.tex", line_start: line, line_end: line, cite_key: `k${line}` });

describe("summarize", () => {
  it("follows each claim from extraction to verdict", () => {
    seq = 0;
    const events = [
      claim("a", 3),
      claim("b", 7),
      e("AGENT_STEP", { claim_id: "a", agent: "evidence_retriever", tokens: 500 }),
      e("AGENT_STEP", { claim_id: "a", agent: "faithfulness_judge", tokens: 1500 }),
      e("VERDICT_READY", { claim_id: "a", status: "CONTRADICTED", confidence: 0.9, cache_hit: false, ungrounded: false, suppressed: false }),
      e("PATCH_READY", { claim_id: "a", patch_id: "p" }),
      e("CACHE_HIT", { claim_id: "b" }),
    ];
    const progress = summarize(events);
    expect(progress.claims.map((c) => c.claimId)).toEqual(["a", "b"]);
    expect([progress.done, progress.cacheHits, progress.tokens, progress.patches]).toEqual([1, 1, 2000, 1]);
    expect(progress.claims[0]).toMatchObject({ patchReady: true, verdict: { status: "CONTRADICTED" } });
    expect(progress.claims[1]).toMatchObject({ cacheHit: true, verdict: null });
    expect(progress.lastSeq).toBe(6);
    expect(progress.end).toBeNull();

    // Until the report lists a claim, it is pending, even with its verdict in.
    expect(pendingClaims(progress, new Set()).map((c) => c.claim_id)).toEqual(["a", "b"]);
    expect(pendingClaims(progress, new Set(["a"]))).toEqual([
      { claim_id: "b", cite_key: "k7", line_start: 7, line_end: 7 },
    ]);
    // A claim the report already lists is not pending, even before its verdict's event.
    expect(pendingClaims(progress, new Set(["a", "b"]))).toEqual([]);
    // Once the run has ended nothing is pending.
    const ended = summarize([...events, e("RUN_FAILED", { error: "boom" })]);
    expect(ended.end?.type).toBe("RUN_FAILED");
    expect(pendingClaims(ended, new Set())).toEqual([]);
  });
});

describe("stepLabels", () => {
  it("numbers a repeated step", () => {
    const steps = (["faithfulness_judge", "quote_verifier", "faithfulness_judge", "quote_verifier", "faithfulness_judge"] as const)
      .map((agent, i) => ({ agent, tokens: 0, seq: i }));
    expect(stepLabels(steps)).toEqual(["Judge", "Quote verifier", "Judge (2nd)", "Quote verifier (2nd)", "Judge (3rd)"]);
  });
});

it("formats token counts", () => {
  expect([formatTokens(0), formatTokens(999), formatTokens(4600)]).toEqual(["0", "999", "4.6k"]);
});
