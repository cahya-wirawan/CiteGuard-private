/* W3-11 done-when: keyboard navigation works across the three panes, and a
   status is never conveyed by colour alone. */

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { VARIANT_LABEL, type Variant } from "@/audit/claims";
import type { AuditReport } from "@/audit/report";
import { StatusBadge } from "@/audit/StatusBadge";
import { Workbench } from "@/audit/Workbench";
import fixture from "@/test/fixtures/audit-report.json";
import source from "@/test/fixtures/related-work.tex?raw";
import { indexCss as css } from "@/test/tokens";

const report = fixture as AuditReport;

function Harness() {
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <MemoryRouter>
      <Workbench report={report} source={source} selectedClaimId={selected} onSelect={setSelected} />
    </MemoryRouter>
  );
}

const region = (name: string) => screen.getByRole("region", { name });
const editor = () => region("Thesis").querySelector<HTMLElement>(".cm-content")!;

describe("keyboard", () => {
  it("Tab reaches every pane in order, through the thesis text and out of it", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await waitFor(() => expect(editor()).toBeInTheDocument());

    // The first stops are the three skip links.
    await user.tab();
    expect(document.activeElement).toHaveTextContent("Skip to the thesis");
    await user.tab();
    expect(document.activeElement).toHaveTextContent("Skip to the evidence");
    await user.tab();
    expect(document.activeElement).toHaveTextContent("Skip to the revision");

    // Then the header, the claim menu and the chapter's text, which Tab leaves.
    const visited: HTMLElement[] = [];
    for (let i = 0; i < 40 && !region("Revision").contains(document.activeElement); i++) {
      await user.tab();
      visited.push(document.activeElement as HTMLElement);
    }
    const menu = within(region("Thesis")).getByRole("combobox", { name: "Go to claim" });
    const order = [menu, editor()].map((element) => visited.indexOf(element));
    expect(order.every((index) => index >= 0)).toBe(true);
    expect(order[0]).toBeLessThan(order[1]!);
    // The stop after the editor is in the evidence pane: no keyboard trap.
    expect(region("Evidence").contains(visited[order[1]! + 1]!)).toBe(true);
    expect(region("Revision").contains(document.activeElement)).toBe(true);
    // The editor is read-only and says how to move between claims.
    expect(editor()).toHaveAttribute("aria-readonly", "true");
    expect(editor()).toHaveAccessibleDescription(/Press j or k/);
  });

  it("the skip links move focus into each pane", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    for (const [link, pane] of [
      ["Skip to the evidence", "Evidence"],
      ["Skip to the revision", "Revision"],
      ["Skip to the thesis", "Thesis"],
    ] as const) {
      await user.click(screen.getByRole("link", { name: link }));
      expect(document.activeElement).toBe(region(pane));
      await user.tab();
      expect(region(pane).contains(document.activeElement)).toBe(true);
    }
  });

  it("j, k and Escape move the selection, and every pane and the live region follow", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await waitFor(() => expect(editor()).toBeInTheDocument());
    editor().focus();

    await user.keyboard("j");
    const first = report.claims[0]!;
    const menu = within(region("Thesis")).getByRole("combobox", { name: "Go to claim" });
    expect(menu).toHaveValue(first.claim_id);
    expect(within(region("Evidence")).getByText(`Claim 1 of ${report.claims.length}`)).toBeInTheDocument();
    const statuses = screen.getAllByRole("status");
    expect(statuses.some((s) => s.textContent?.includes(`line ${first.line_start}, ${first.cite_key}`))).toBe(
      true,
    );

    await user.keyboard("j");
    expect(menu).toHaveValue(report.claims[1]!.claim_id);
    await user.keyboard("k");
    expect(menu).toHaveValue(first.claim_id);
    await user.keyboard("{Escape}");
    expect(menu).toHaveValue("");
    // Focus stayed in the text the whole time.
    expect(document.activeElement).toBe(editor());
  });

  it("the claim menu selects a claim with the keyboard alone", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const menu = within(region("Thesis")).getByRole("combobox", { name: "Go to claim" });
    const target = report.claims.find((c) => c.status === "CONTRADICTED")!;
    menu.focus();
    await user.selectOptions(menu, target.claim_id);
    expect(within(region("Evidence")).getAllByText("Contradicted").length).toBeGreaterThan(0);
    // Typing in the menu does not trigger the j / k shortcuts.
    await user.keyboard("j");
    expect(menu).toHaveValue(target.claim_id);
  });

  it("claims of a live run without a verdict are listed, but not selectable yet", () => {
    render(
      <MemoryRouter>
        <Workbench
          report={{ ...report, status: "RUNNING", claims: report.claims.slice(0, 1) }}
          source={source}
          selectedClaimId={null}
          onSelect={() => {}}
          pending={[{ claim_id: "pending-1", cite_key: "okafor2019", line_start: 30, line_end: 30 }]}
        />
      </MemoryRouter>,
    );
    const option = screen.getByRole("option", { name: "L30 · okafor2019 · Being audited" });
    expect(option).toBeDisabled();
    expect(screen.getAllByRole("status").some((s) => s.textContent === "1 of 2 claims audited.")).toBe(true);
  });
});

describe("status without colour", () => {
  const variants = Object.keys(VARIANT_LABEL) as Variant[];

  it.each(variants)("the %s badge has an icon and a text label", (variant) => {
    const { container } = render(<StatusBadge variant={variant} />);
    expect(container.textContent).toBe(VARIANT_LABEL[variant]);
    expect(container.querySelector("svg[aria-hidden='true']")).not.toBeNull();
  });

  it.each(variants)("a %s cite key in the text ends in its own glyph", (variant) => {
    expect(css).toMatch(new RegExp(`\\.cg-cite\\.cg-${variant}::after\\s*\\{\\s*content: "[^"]+"`));
  });

  it("the margin pills differ by glyph and the underlines by style, not only by colour", async () => {
    render(<Harness />);
    const thesis = region("Thesis");
    await waitFor(() => expect(thesis.querySelector(".cg-pill.cg-contradicted")).not.toBeNull());
    const glyphs = new Set(
      [...thesis.querySelectorAll<HTMLElement>(".cg-pill")].map((pill) => pill.textContent?.[0]),
    );
    expect(glyphs.size).toBeGreaterThan(1);
    expect(css).toMatch(/\.cg-claim\.cg-ungrounded\s*\{\s*text-decoration-style: dashed/);
    expect(css).toMatch(/\.cg-claim\.cg-remembered\s*\{\s*text-decoration-style: dotted/);
  });
});
