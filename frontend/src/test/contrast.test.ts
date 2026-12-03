/* W3-11: the tokens of src/index.css meet WCAG 2.2 AA in both themes. Text needs
   4.5:1 (1.4.3); a control's boundary and the focus ring 3:1 against what they
   sit on (1.4.11). The table is in TDD §9.1, "Implementation (W3-11)". */

import { describe, expect, test } from "vitest";

import { contrast, DARK, LIGHT } from "@/test/tokens";

const STATUSES = ["supported", "partial", "contradicted", "not-found", "cached"];

const TEXT: [string, string][] = [
  ["foreground", "background"],
  ["foreground", "card"],
  ["muted-foreground", "background"],
  ["muted-foreground", "card"],
  ["muted-foreground", "muted"],
  ["muted-foreground", "accent"],
  ["primary", "background"],
  ["primary", "card"],
  ["primary-foreground", "primary"],
  ["secondary-foreground", "secondary"],
  ["accent-foreground", "accent"],
  ["destructive", "card"],
  ["destructive-foreground", "destructive"],
  ...STATUSES.flatMap((s): [string, string][] => [
    [`status-${s}`, `status-${s}-soft`],
    [`status-${s}`, "card"],
    [`status-${s}`, "background"],
  ]),
];

const NON_TEXT: [string, string][] = [
  ["input", "card"],
  ["input", "background"],
  ["ring", "card"],
  ["ring", "background"],
  ["ring", "accent"],
  ...STATUSES.map((s): [string, string] => [`status-${s}`, "card"]),
];

describe.each([
  ["light", LIGHT],
  ["dark", DARK],
] as const)("the %s theme", (_, tokens) => {
  test.each(TEXT)("%s text on %s has at least 4.5:1", (fg, bg) => {
    expect(contrast(tokens[fg]!, tokens[bg]!)).toBeGreaterThanOrEqual(4.5);
  });
  test.each(NON_TEXT)("%s against %s has at least 3:1", (fg, bg) => {
    expect(contrast(tokens[fg]!, tokens[bg]!)).toBeGreaterThanOrEqual(3);
  });
});
