import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { ClaimLineage } from "@/audit/graph";
import type { AuditReport } from "@/audit/report";
import { Workbench } from "@/audit/Workbench";
import { createQueryClient } from "@/App";
import { ApiError } from "@/lib/api";
import fixture from "@/test/fixtures/audit-report.json";
import lineages from "@/test/fixtures/claim-lineage.json";
import source from "@/test/fixtures/related-work.tex?raw";

const report = fixture as AuditReport;
const recorded = lineages as Record<string, ClaimLineage>;
const claimAt = (citeKey: string, line: number) =>
  report.claims.find((c) => c.cite_key === citeKey && c.line_start === line)!;

function Harness({
  initial,
  load,
}: {
  initial: string;
  load: (claimId: string) => Promise<ClaimLineage>;
}) {
  const [selected, setSelected] = useState<string | null>(initial);
  const [client] = useState(createQueryClient);
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Workbench
          report={report}
          source={source}
          selectedClaimId={selected}
          onSelect={setSelected}
          loadLineage={load}
        />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

const fromRecording = (claimId: string) => Promise.resolve(recorded[claimId]!);
const evidencePane = () => screen.getByRole("region", { name: "Evidence" });

describe("the knowledge-graph mini-view", () => {
  it("shows the seeded contradiction from the claim it affects", async () => {
    const load = vi.fn(fromRecording);
    const claim = claimAt("novak2020", 22);
    render(<Harness initial={claim.claim_id} load={load} />);
    const graph = within(evidencePane()).getByRole("region", { name: "Knowledge graph" });

    // A claim with a graph conflict opens the mini-view at once.
    expect(within(graph).getByRole("button", { name: /Knowledge graph/ })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    const conflicts = await within(graph).findByRole("list", { name: "Conflicting results" });
    expect(conflicts).toHaveTextContent(
      "marsh2022 reports 89.5, p. 6 where novak2020 reports 91.8, p. 7: TabQuote on QuoteBench (test), exact-match accuracy.",
    );
    expect(load).toHaveBeenCalledWith(claim.claim_id);
    const results = within(graph).getByRole("list", { name: "Results in the evidence passage" });
    expect(results).toHaveTextContent("91.8");
    expect(results).toHaveTextContent("in conflict");
    expect(within(graph).getByRole("heading", { name: /p\. 7/ })).toBeInTheDocument();
    const related = within(graph).getByRole("list", { name: "Related papers" });
    expect(related).toHaveTextContent("marsh2022");
    expect(related).toHaveTextContent("cites novak2020");
    // The diagram is described in words too.
    expect(within(graph).getByRole("img")).toHaveAccessibleName(/novak2020 and 1 related papers/);
  });

  it("stays closed for other claims until it is opened, then loads", async () => {
    const user = userEvent.setup();
    const load = vi.fn(fromRecording);
    const claim = claimAt("lindqvist2021", 14);
    render(<Harness initial={claim.claim_id} load={load} />);
    const toggle = within(evidencePane()).getByRole("button", { name: /Knowledge graph/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(load).not.toHaveBeenCalled();

    await user.click(toggle);
    const results = await within(evidencePane()).findByRole("list", {
      name: "Results in the evidence passage",
    });
    expect(results).toHaveTextContent("dense retriever on Scholarly Claims (test), recall@10");
    expect(results).toHaveTextContent("71.3%");
    expect(within(evidencePane()).getByRole("list", { name: "Related papers" })).toHaveTextContent(
      "cites lindqvist2021",
    );
  });

  it("says when the cited paper is not in the graph", async () => {
    const user = userEvent.setup();
    render(<Harness initial={claimAt("dubois2023", 44).claim_id} load={fromRecording} />);
    await user.click(within(evidencePane()).getByRole("button", { name: /Knowledge graph/ }));
    expect(await within(evidencePane()).findByText(/is not in the knowledge graph/)).toBeInTheDocument();
  });

  it("says when the graph is not reachable", async () => {
    const down = () =>
      Promise.reject(new ApiError(503, "graph_unavailable", "The knowledge graph is not reachable."));
    render(<Harness initial={claimAt("novak2020", 22).claim_id} load={down} />);
    expect(
      await within(evidencePane()).findByText(/not reachable right now/, {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    // The verdict is still there.
    expect(within(evidencePane()).getByText(/Table 3 reports 91.8/)).toBeInTheDocument();
  });
});
