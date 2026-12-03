import { describe, expect, it } from "vitest";

import type { ClaimLineage } from "@/audit/graph";
import { conflictSentence, lineageModel } from "@/audit/lineage";
import type { AuditReport } from "@/audit/report";
import fixture from "@/test/fixtures/audit-report.json";
import lineages from "@/test/fixtures/claim-lineage.json";

const report = fixture as AuditReport;
const recorded = lineages as Record<string, ClaimLineage>;
const lineageOf = (citeKey: string, line: number) =>
  recorded[report.claims.find((c) => c.cite_key === citeKey && c.line_start === line)!.claim_id]!;

describe("lineageModel", () => {
  it("finds the cited paper's conflict with both results and their pages", () => {
    const model = lineageModel(lineageOf("novak2020", 22));
    expect(model.paper?.cite_key).toBe("novak2020");
    expect(model.chunk?.page_number).toBe(7);
    const [conflict] = model.conflicts;
    expect(model.conflicts).toHaveLength(1);
    expect(conflict!.other.cite_key).toBe("marsh2022");
    expect([conflict!.value, conflict!.otherValue]).toEqual(["91.8", "89.5"]);
    expect([conflict!.result?.page_number, conflict!.otherResult?.page_number]).toEqual([7, 6]);
    expect(conflictSentence(conflict!, "novak2020")).toBe(
      "marsh2022 reports 89.5, p. 6 where novak2020 reports 91.8, p. 7: " +
        "TabQuote on QuoteBench (test), exact-match accuracy.",
    );
    // The evidence passage reports the conflicting result itself.
    expect(model.chunkResults.map((r) => r.value_text)).toEqual(["91.8"]);
    expect(model.conflicting.has(model.chunkResults[0]!.node_id)).toBe(true);
    // marsh2022 both disagrees with and cites novak2020; it comes first.
    expect(model.neighbours[0]!.paper.cite_key).toBe("marsh2022");
    expect(new Set(model.neighbours[0]!.relations)).toEqual(new Set(["conflict", "cited-by"]));
  });

  it("orders a conflict before citations and keeps the direction of each", () => {
    const model = lineageModel(lineageOf("marsh2022", 14));
    expect(model.neighbours.map((n) => [n.paper.cite_key, n.relations])).toEqual([
      ["novak2020", expect.arrayContaining(["conflict", "cites"])],
      ["lindqvist2021", ["cites"]],
    ]);
    expect([model.conflicts[0]!.value, model.conflicts[0]!.otherValue]).toEqual(["89.5", "91.8"]);
  });

  it("has nothing for a paper that is not in the graph", () => {
    const model = lineageModel(lineageOf("dubois2023", 44));
    expect(model.paper).toBeNull();
    expect(model.neighbours).toEqual([]);
  });
});
