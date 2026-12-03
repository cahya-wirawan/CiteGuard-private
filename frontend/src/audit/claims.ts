/* What the workbench derives from a report: each claim's display variant, the
   sentences claims share, where they are in the chapter, the numeric delta and
   the lines of a unified diff. Pure functions, so they are tested without a
   browser. */

import type { EntailmentStatus, ReportClaim } from "@/audit/report";

/** How a claim is shown. An ungrounded claim keeps its verdict, but the verdict is
 * not backed by a verbatim quote, so it is shown as needing review instead. A
 * finding that matched one of the author's remembered exceptions (W3-05) keeps
 * its verdict too, but is shown as remembered, since it is not raised. */
export type Variant =
  | "supported"
  | "partial"
  | "contradicted"
  | "not-found"
  | "ungrounded"
  | "remembered";

const VARIANT_OF: Record<EntailmentStatus, Variant> = {
  SUPPORTED: "supported",
  PARTIALLY_SUPPORTED: "partial",
  CONTRADICTED: "contradicted",
  NOT_FOUND: "not-found",
};

export const STATUS_LABEL: Record<EntailmentStatus, string> = {
  SUPPORTED: "Supported",
  PARTIALLY_SUPPORTED: "Partially supported",
  CONTRADICTED: "Contradicted",
  NOT_FOUND: "Not found",
};

export const VARIANT_LABEL: Record<Variant, string> = {
  supported: "Supported",
  partial: "Partially supported",
  contradicted: "Contradicted",
  "not-found": "Not found",
  ungrounded: "Needs review",
  remembered: "Remembered exception",
};

/** Lower is worse: a sentence is underlined in the colour of its worst claim. */
const SEVERITY: Record<Variant, number> = {
  contradicted: 0,
  ungrounded: 1,
  "not-found": 2,
  partial: 3,
  remembered: 4,
  supported: 5,
};

/** The verdict as found, whether or not it was suppressed. */
export function verdictVariant(claim: ReportClaim): Variant {
  return claim.ungrounded ? "ungrounded" : VARIANT_OF[claim.status];
}

export function variantOf(claim: ReportClaim): Variant {
  return claim.suppressed_by ? "remembered" : verdictVariant(claim);
}

/** The variant of a VERDICT_READY event, before the report has the claim. */
export function eventVariant(event: {
  status: EntailmentStatus;
  ungrounded: boolean;
  suppressed: boolean;
}): Variant {
  if (event.suppressed) return "remembered";
  return event.ungrounded ? "ungrounded" : VARIANT_OF[event.status];
}

/** A sentence of the chapter and the claims made in it, one per cite key. */
export interface ClaimGroup {
  key: string;
  claims: ReportClaim[];
  /** The worst claim, which the sentence's underline and margin pill show. */
  primary: ReportClaim;
  lineStart: number;
  lineEnd: number;
}

export function groupClaims(claims: readonly ReportClaim[]): ClaimGroup[] {
  const groups = new Map<string, ClaimGroup>();
  for (const claim of claims) {
    const key = `${claim.line_start}:${claim.line_end}:${claim.claim_text}`;
    const group = groups.get(key);
    if (group) {
      group.claims.push(claim);
      if (SEVERITY[variantOf(claim)] < SEVERITY[variantOf(group.primary)]) group.primary = claim;
    } else {
      groups.set(key, {
        key,
        claims: [claim],
        primary: claim,
        lineStart: claim.line_start,
        lineEnd: claim.line_end,
      });
    }
  }
  return [...groups.values()];
}

export interface Range {
  from: number;
  to: number;
}

export interface LocatedGroup {
  group: ClaimGroup;
  /** The sentence in the source. */
  sentence: Range;
  /** Each claim's cite key inside the sentence, when it is found there. */
  cites: Map<string, Range>;
}

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Character offsets of each group's sentence and cite keys in `source`. The
 * extractor joins a sentence's lines with single spaces, so whitespace matches
 * any whitespace. A sentence that is not found covers its lines instead. */
export function locateGroups(source: string, groups: readonly ClaimGroup[]): LocatedGroup[] {
  const starts = [0];
  for (let i = 0; i < source.length; i++) if (source[i] === "\n") starts.push(i + 1);
  const lineStart = (line: number) => starts[Math.min(line, starts.length) - 1] ?? 0;
  const lineEnd = (line: number) =>
    line < starts.length ? (starts[line] ?? source.length) - 1 : source.length;

  const located: LocatedGroup[] = [];
  for (const group of groups) {
    if (group.lineStart > starts.length) continue;
    const regionFrom = lineStart(group.lineStart);
    const regionTo = lineEnd(group.lineEnd);
    const region = source.slice(regionFrom, regionTo);

    const words = group.primary.claim_text.trim().split(/\s+/).map(escape);
    const match = new RegExp(words.join("\\s+")).exec(region);
    let sentence: Range;
    if (match) {
      sentence = { from: regionFrom + match.index, to: regionFrom + match.index + match[0].length };
    } else {
      const lead = region.length - region.trimStart().length;
      const trail = region.length - region.trimEnd().length;
      sentence = { from: regionFrom + lead, to: Math.max(regionFrom + lead, regionTo - trail) };
    }

    const text = source.slice(sentence.from, sentence.to);
    const cites = new Map<string, Range>();
    for (const claim of group.claims) {
      const key = new RegExp(`(?<=[{,\\s])${escape(claim.cite_key)}(?=[,}\\s])`).exec(text);
      if (key) {
        cites.set(claim.claim_id, {
          from: sentence.from + key.index,
          to: sentence.from + key.index + claim.cite_key.length,
        });
      }
    }
    located.push({ group, sentence, cites });
  }
  return located;
}

/** `thesis=64.8% vs paper=62.4%`, the form the judge is told to use (TDD §3.3). */
export function parseNumericMismatch(text: string): { thesis: string; paper: string } | null {
  const match = /^\s*thesis\s*=\s*(.+?)\s+vs\.?\s+paper\s*=\s*(.+?)\s*$/i.exec(text);
  return match?.[1] && match[2] ? { thesis: match[1], paper: match[2] } : null;
}

export interface DiffLine {
  kind: "file" | "hunk" | "add" | "del" | "context";
  text: string;
  /** Line numbers in the old and the new file, for context, removed and added lines. */
  oldLine?: number;
  newLine?: number;
}

export function parseUnifiedDiff(diff: string): DiffLine[] {
  const lines = diff.endsWith("\n") ? diff.slice(0, -1).split("\n") : diff.split("\n");
  const out: DiffLine[] = [];
  let oldLine = 0;
  let newLine = 0;
  for (const line of lines) {
    if (line.startsWith("--- ") || line.startsWith("+++ ")) {
      out.push({ kind: "file", text: line });
    } else if (line.startsWith("@@")) {
      const header = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
      oldLine = Number(header?.[1] ?? 0);
      newLine = Number(header?.[2] ?? 0);
      out.push({ kind: "hunk", text: line });
    } else if (line.startsWith("+")) {
      out.push({ kind: "add", text: line.slice(1), newLine: newLine++ });
    } else if (line.startsWith("-")) {
      out.push({ kind: "del", text: line.slice(1), oldLine: oldLine++ });
    } else if (!line.startsWith("\\")) {
      out.push({ kind: "context", text: line.slice(1), oldLine: oldLine++, newLine: newLine++ });
    }
  }
  return out;
}
