import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import type { AuditReport } from "@/audit/report";
import { Workbench } from "@/audit/Workbench";
import { App, createQueryClient } from "@/App";
import fixture from "@/test/fixtures/audit-report.json";
import source from "@/test/fixtures/related-work.tex?raw";

const report = fixture as AuditReport;
const claimId = (citeKey: string, status: string) =>
  report.claims.find((c) => c.cite_key === citeKey && c.status === status)!.claim_id;

function Harness({ initial = null }: { initial?: string | null }) {
  const [selected, setSelected] = useState<string | null>(initial);
  return (
    <MemoryRouter>
      <Workbench report={report} source={source} selectedClaimId={selected} onSelect={setSelected} />
    </MemoryRouter>
  );
}

const panes = () => ({
  thesis: screen.getByRole("region", { name: "Thesis" }),
  evidence: screen.getByRole("region", { name: "Evidence" }),
  revision: screen.getByRole("region", { name: "Revision" }),
});

describe("Workbench", () => {
  it("renders the recorded report in three panes", async () => {
    render(<Harness />);
    expect(screen.getByRole("heading", { name: "chapters/related-work.tex" })).toBeInTheDocument();
    const { thesis, evidence, revision } = panes();
    // Every claim is in the claim menu. jsdom has no layout, so CodeMirror renders
    // only the first lines; their sentences (lines 6, 8 and 14-16) are decorated.
    const menu = within(thesis).getByRole("combobox", { name: "Go to claim" });
    expect(within(menu).getAllByRole("option")).toHaveLength(9);
    expect(within(menu).getByRole("option", { name: "L14 · marsh2022 · Contradicted" })).toBeInTheDocument();
    await waitFor(() => expect(thesis.querySelector(".cg-claim.cg-contradicted")).not.toBeNull());
    expect(thesis.querySelector(".cg-claim.cg-ungrounded")).not.toBeNull();
    expect(thesis.querySelector(".cg-pill.cg-contradicted")).toHaveTextContent("✕2");
    expect(thesis.querySelector(".cg-pill.cg-supported")).toHaveTextContent("✓");
    expect(within(evidence).getByText("8 claims")).toBeInTheDocument();
    expect(within(evidence).getByText("Cached")).toBeInTheDocument();
    expect(within(revision).getByText("2 suggested revisions")).toBeInTheDocument();
    expect(within(evidence).getByText("Remembered exception")).toBeInTheDocument();
    expect(within(menu).getByRole("option", { name: "L44 · dubois2023 · Remembered exception" })).toBeInTheDocument();
  });

  it("clicking a cite key focuses that claim in every pane", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const { thesis, evidence, revision } = panes();
    const marsh = await waitFor(() => {
      const cite = thesis.querySelector<HTMLElement>(
        `[data-cite-claim-id="${claimId("marsh2022", "CONTRADICTED")}"]`,
      );
      expect(cite).not.toBeNull();
      return cite!;
    });
    await user.click(marsh);

    expect(within(evidence).getByText("Claim 5 of 8")).toBeInTheDocument();
    expect(within(evidence).getByText("Contradicted")).toBeInTheDocument();
    const delta = within(evidence).getByRole("region", { name: "Numeric mismatch" });
    expect(within(delta).getByText("64.8%")).toBeInTheDocument();
    expect(within(delta).getByText("62.4%")).toBeInTheDocument();
    expect(within(delta).getByText("Paper, p. 6")).toBeInTheDocument();
    expect(
      within(evidence).getByText("“BM25 reaches a recall@10 of 62.4% on the same split.”"),
    ).toBeInTheDocument();
    // The sentence cites two papers; both are offered as tabs.
    expect(within(evidence).getByRole("tab", { name: /marsh2022/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    const diff = within(revision).getByRole("figure", { name: "Unified diff" });
    expect(diff).toHaveTextContent("\\SI{62.4}{\\percent}");
    expect(within(revision).getByRole("button", { name: "Copy patch" })).toBeEnabled();
    expect(within(revision).getByRole("button", { name: "Accept" })).toBeDisabled();

    await waitFor(() =>
      expect(thesis.querySelector(".cg-claim-selected.cg-contradicted")).not.toBeNull(),
    );
    expect(thesis.querySelector(".cg-pill-selected")).toHaveAttribute("aria-pressed", "true");
  });

  it("selects a sentence's worst claim from its margin pill, and the other through its tab", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const { thesis, evidence, revision } = panes();
    const pill = await waitFor(() => {
      const found = thesis.querySelector<HTMLElement>(".cg-pill.cg-ungrounded");
      expect(found).not.toBeNull();
      return found!;
    });
    expect(pill.title).toBe("Line 8. lindqvist2021: Supported, okafor2019: Needs review");
    await user.click(pill);

    expect(within(evidence).getByText("Needs review")).toBeInTheDocument();
    expect(within(evidence).getByText(/not verbatim in the retrieved chunks/)).toBeInTheDocument();
    expect(within(revision).getByText(/unverified verdict/)).toBeInTheDocument();

    await user.click(within(evidence).getByRole("tab", { name: /lindqvist2021/ }));
    expect(within(evidence).getByText("Supported")).toBeInTheDocument();
    expect(within(evidence).getByText("Cached")).toBeInTheDocument();
    await waitFor(() =>
      expect(
        thesis.querySelector(`.cg-cite-selected[data-cite-claim-id="${claimId("lindqvist2021", "SUPPORTED")}"]`),
      ).not.toBeNull(),
    );
  });

  it("shows alternative citations for a missing paper and the graph conflict", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const { evidence, revision } = panes();
    await user.click(within(revision).getByRole("button", { name: /dubois2023/ }));
    // The recorded author keeps this finding as a remembered exception (W3-05):
    // it is shown as remembered, with the verdict as found beside it.
    expect(within(evidence).getByText("Remembered exception")).toBeInTheDocument();
    expect(within(evidence).getByText(/Not raised: you asked CiteGuard/)).toBeInTheDocument();
    expect(within(evidence).getByText("Not found")).toBeInTheDocument();
    expect(within(evidence).getByText(/No passage of the cited paper/)).toBeInTheDocument();
    expect(within(revision).getByText("A Survey of Citation Verification Systems")).toBeInTheDocument();
    expect(within(revision).getByRole("link", { name: "DOI" })).toHaveAttribute(
      "href",
      "https://doi.org/10.5555/fictional.2024.031",
    );
    expect(within(revision).queryByRole("figure", { name: "Unified diff" })).toBeNull();
    expect(within(revision).getByText("Dismissed and remembered as an exception.")).toBeInTheDocument();
    // Without a review control (no live audit) the memory cannot be changed.
    expect(within(revision).getByRole("button", { name: "Forget this exception" })).toBeDisabled();

    await user.keyboard("k"); // the claim before it: the graph conflict is two back
    await user.keyboard("k");
    expect(within(evidence).getByText(/Knowledge-graph conflict/)).toBeInTheDocument();
  });

  it("selects a claim from the claim menu", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const { thesis, evidence } = panes();
    await user.selectOptions(
      within(thesis).getByRole("combobox", { name: "Go to claim" }),
      "L40 · novak2020 · Supported",
    );
    expect(within(evidence).getByText("Claim 7 of 8")).toBeInTheDocument();
    expect(within(evidence).getByText(/Quotes that cross a page break/)).toBeInTheDocument();
  });

  it("steps through the claims with j and k and clears with Escape", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const { evidence } = panes();
    await user.keyboard("j");
    expect(within(evidence).getByText("Claim 1 of 8")).toBeInTheDocument();
    await user.keyboard("k");
    expect(within(evidence).getByText("Claim 8 of 8")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(within(evidence).getByText("8 claims")).toBeInTheDocument();
  });
});

describe("the recorded workbench route", () => {
  it("renders the fixture at /dev/workbench with the claim named in the URL", async () => {
    const id = claimId("marsh2022", "CONTRADICTED");
    render(
      <MemoryRouter initialEntries={[`/dev/workbench?claim=${id}`]}>
        <App queryClient={createQueryClient()} />
      </MemoryRouter>,
    );
    expect(await screen.findByText("Recorded data")).toBeInTheDocument();
    expect(screen.getByText("Claim 5 of 8")).toBeInTheDocument();
  });
});
