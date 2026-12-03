/* Automated accessibility checks with axe-core (MPL-2.0, a development
   dependency only: it is never bundled into the app). jsdom does no layout and
   no colour computation, so the colour-contrast rule is off here; the contrast
   of the tokens is checked in src/test/contrast.test.ts and in a real browser
   (TDD §9.1, W3-11). */

import axe from "axe-core";

/** WCAG 2.0, 2.1 and 2.2, levels A and AA. */
export const WCAG_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

export interface Violation {
  id: string;
  impact: string | null | undefined;
  help: string;
  targets: string[];
}

/** The serious and critical WCAG violations under `root`. */
export async function seriousViolations(root: Element = document.body): Promise<Violation[]> {
  const results = await axe.run(root, {
    runOnly: { type: "tag", values: WCAG_TAGS },
    rules: { "color-contrast": { enabled: false } },
    resultTypes: ["violations"],
  });
  return results.violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .map((v) => ({
      id: v.id,
      impact: v.impact,
      help: v.help,
      targets: v.nodes.map((node) => node.target.join(" ")),
    }));
}
