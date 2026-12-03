import { describe, expect, it } from "vitest";

import {
  groupClaims,
  locateGroups,
  parseNumericMismatch,
  parseUnifiedDiff,
  variantOf,
} from "@/audit/claims";
import type { AuditReport } from "@/audit/report";
import fixture from "@/test/fixtures/audit-report.json";
import source from "@/test/fixtures/related-work.tex?raw";

const report = fixture as AuditReport;

describe("groupClaims", () => {
  it("puts claims on the same sentence together, the worst first", () => {
    const groups = groupClaims(report.claims);
    expect(groups).toHaveLength(6);
    const shared = groups.filter((group) => group.claims.length > 1);
    expect(shared.map((group) => [group.lineStart, group.claims.length])).toEqual([
      [8, 2],
      [14, 2],
    ]);
    // Line 8: a cached SUPPORTED claim and an ungrounded one.
    expect(variantOf(shared[0]!.primary)).toBe("ungrounded");
    expect(shared[1]!.primary.status).toBe("CONTRADICTED");
  });
});

describe("locateGroups", () => {
  const located = locateGroups(source, groupClaims(report.claims));
  const text = (from: number, to: number) => source.slice(from, to);

  it("finds every sentence, also across lines and indented", () => {
    expect(located).toHaveLength(6);
    const multiline = located.find((entry) => entry.group.lineStart === 14)!;
    expect(text(multiline.sentence.from, multiline.sentence.to)).toBe(
      "Dense retrievers reach 71.3\\% recall@10 on the Scholarly Claims benchmark\n" +
        "\\citep[p.~4]{lindqvist2021}, while lexical retrieval reaches \\SI{64.8}{\\percent}\n" +
        "on the same split~\\citet*{marsh2022}.",
    );
    const item = located.find((entry) => entry.group.lineStart === 40)!;
    expect(text(item.sentence.from, item.sentence.to)).toMatch(/^\\item quote grounding/);
  });

  it("finds each claim's cite key inside its sentence", () => {
    const shared = located.find((entry) => entry.group.lineStart === 8)!;
    const keys = shared.group.claims.map((claim) => {
      const range = shared.cites.get(claim.claim_id)!;
      return text(range.from, range.to);
    });
    expect(keys).toEqual(["lindqvist2021", "okafor2019"]);
  });

  it("falls back to the claim's lines when the sentence is not in the source", () => {
    const [claim] = report.claims;
    const groups = groupClaims([{ ...claim!, claim_text: "A sentence that is not there." }]);
    const [entry] = locateGroups(source, groups);
    expect(text(entry!.sentence.from, entry!.sentence.to)).toBe(source.split("\n")[5]);
  });
});

describe("parseNumericMismatch", () => {
  it("reads the judge's delta", () => {
    expect(parseNumericMismatch("thesis=64.8% vs paper=62.4%")).toEqual({
      thesis: "64.8%",
      paper: "62.4%",
    });
    expect(parseNumericMismatch("the numbers differ")).toBeNull();
  });
});

describe("parseUnifiedDiff", () => {
  it("numbers the lines from the hunk header", () => {
    const patch = report.claims.find((claim) => claim.patch?.unified_diff)!.patch!;
    const lines = parseUnifiedDiff(patch.unified_diff!);
    expect(lines.slice(0, 3).map((line) => line.kind)).toEqual(["file", "file", "hunk"]);
    const removed = lines.find((line) => line.kind === "del")!;
    const added = lines.find((line) => line.kind === "add")!;
    expect([removed.oldLine, added.newLine]).toEqual([15, 15]);
    expect(added.text).toContain("\\SI{62.4}{\\percent}");
    expect(lines.at(-1)).toMatchObject({ kind: "context", oldLine: 18, newLine: 18 });
  });
});
