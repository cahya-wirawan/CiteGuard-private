import results from "virtual:benchmark-results";
import { describe, expect, test } from "vitest";

import {
  ablationGroups,
  METRICS,
  spread,
  summarise,
  type AblationSummary,
} from "@/benchmarks/summaries";
import full1 from "@/test/fixtures/ablation-results/2026-12-01-ablation-fictional-full-1.json";
import full2 from "@/test/fixtures/ablation-results/2026-12-02-ablation-fictional-full-2.json";
import denseOnly from "@/test/fixtures/ablation-results/2026-12-03-ablation-fictional-dense-only.json";

// Recorded by benchmarks/tests/test_ablation_runner.py from the runner's own
// results_document, so these are the format the runner writes.
const FILES = {
  "2026-12-01-ablation-fictional-full-1.json": full1,
  "2026-12-02-ablation-fictional-full-2.json": full2,
  "2026-12-03-ablation-fictional-dense-only.json": denseOnly,
};

export function fixtureSummaries() {
  return Object.entries(FILES).map(([name, document]) => summarise(name, document));
}

function lookup(value: unknown, path: readonly string[]): unknown {
  return path.reduce<unknown>(
    (current, key) => (current as Record<string, unknown> | undefined)?.[key],
    value,
  );
}

describe("ablation results files", () => {
  test("every metric of the dashboard is a field of the runner's scores", () => {
    for (const document of Object.values(FILES)) {
      for (const metric of METRICS) {
        const value = lookup(document.scores, metric.path);
        expect(value === null || typeof value === "number", metric.key).toBe(true);
      }
    }
  });

  test("a summary keeps the scores and the run, not the predictions", () => {
    const summary = summarise("2026-12-01-ablation-fictional-full-1.json", full1) as AblationSummary;
    expect(summary.kind).toBe("ablation");
    expect(summary).toMatchObject({
      profile: "full",
      suite: "fictional-suite",
      claims: full1.scores.claims,
      date: "2026-12-01T10:00:00+00:00",
      gitCommit: "0".repeat(40),
      developmentModels: false,
      traced: false,
    });
    expect(summary.metrics.macro_f1).toBe(full1.scores.accuracy.macro_f1);
    expect(summary.metrics.quote_groundedness).toBe(full1.scores.grounding.quote_groundedness);
    expect(summary.detectionRate.numeric_drift).toBe(1);
    expect(JSON.stringify(summary)).not.toMatch(/claim_text|exact_source_quote|predictions/);
  });

  test("runs of one suite form one group, the full system first, with repetitions", () => {
    const groups = ablationGroups(fixtureSummaries());
    expect(groups).toHaveLength(1);
    const [group] = groups;
    expect(group!.profiles.map((p) => [p.profile, p.runs.length])).toEqual([
      ["full", 2],
      ["dense-only", 1],
    ]);
    expect(group!.mixedModels).toBe(false);
    const f1 = spread(group!.profiles[0]!.runs.map((run) => run.metrics.macro_f1 ?? null));
    expect(f1).toEqual({
      mean: (full1.scores.accuracy.macro_f1 + full2.scores.accuracy.macro_f1) / 2,
      min: full2.scores.accuracy.macro_f1,
      max: full1.scores.accuracy.macro_f1,
      n: 2,
    });
  });

  test("runs with different models are flagged, and a development run is marked", () => {
    const other = structuredClone(denseOnly);
    other.metadata.models = { fast: "dev/luna", strong: "dev/luna", embedding: "x" };
    const summaries = [...fixtureSummaries().slice(0, 2), summarise("other.json", other)];
    const [group] = ablationGroups(summaries);
    expect(group!.mixedModels).toBe(true);
    expect(group!.developmentModels).toBe(true);
  });
});

test("spread ignores missing values", () => {
  expect(spread([null, null])).toBeNull();
  expect(spread([0.5, null])).toEqual({ mean: 0.5, min: 0.5, max: 0.5, n: 1 });
});

test("a file the dashboard cannot read is listed, not thrown", () => {
  expect(summarise("x.json", null)).toMatchObject({ kind: "unknown", reason: "not a JSON object" });
  expect(summarise("2026-01-02-y.json", { hello: 1 })).toMatchObject({
    kind: "unknown",
    date: "2026-01-02",
  });
});

describe("the committed results files (benchmarks/results/)", () => {
  test("the dashboard recognises every one", () => {
    expect(results.length).toBeGreaterThan(0);
    expect(results.filter((r) => r.kind === "unknown")).toEqual([]);
  });

  test("the memory, injection and defences results are read with their figures", () => {
    const memory = results.find((r) => r.kind === "memory");
    expect(memory?.kind === "memory" && memory.repetitions[0]!.runs.map((r) => r.label)).toEqual([
      "cold",
      "warm",
      "no-cache",
    ]);
    const injection = results.find((r) => r.kind === "injection");
    expect(injection?.kind === "injection" && injection.profiles.map((p) => p.profile)).toEqual([
      "full",
      "unsanitized",
    ]);
    expect(results.filter((r) => r.kind === "defences")).toHaveLength(2);
  });

  test("only summaries reach the bundle", () => {
    // The raw files hold per-claim fingerprints, reasoning, canaries and claim texts.
    expect(JSON.stringify(results)).not.toMatch(/claim_text|fingerprint|canary|reasoning|predictions/);
  });
});
