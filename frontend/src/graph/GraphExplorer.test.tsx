import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import type { ExplorerRelation, ProjectGraph } from "@/audit/graph";
import { App, createQueryClient } from "@/App";
import { GraphExplorer, RELATION_FILTERS } from "@/graph/GraphExplorer";
import recorded from "@/test/fixtures/project-graph.json";

const graph = recorded as ProjectGraph;

function Harness({ data = graph }: { data?: ProjectGraph }) {
  const [relations, setRelations] = useState<ExplorerRelation[]>(
    RELATION_FILTERS.map((f) => f.relation),
  );
  return <GraphExplorer graph={data} relations={relations} onRelationsChange={setRelations} />;
}

const table = () => screen.getByRole("table", { name: "Relations shown" });

describe("GraphExplorer", () => {
  it("draws every paper and lists every relation as text", () => {
    render(<Harness />);
    for (const key of ["lindqvist2021", "marsh2022", "novak2020", "okafor2019"]) {
      expect(screen.getByRole("button", { name: new RegExp(`^${key}, paper`) })).toBeInTheDocument();
    }
    expect(screen.getByRole("button", { name: "marsh2022, paper, in a conflict" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "TabQuote, method" })).toBeInTheDocument();
    expect(table()).toHaveTextContent(
      "marsh2022 reports 89.5 where novak2020 reports 91.8: TabQuote on QuoteBench (test), exact-match accuracy.",
    );
    expect(table()).toHaveTextContent("marsh2022 cites novak2020.");
    expect(table()).toHaveTextContent("novak2020 proposes TabQuote.");
    expect(table()).toHaveTextContent("marsh2022 evaluates TabQuote.");
  });

  it("filters the relations", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const conflicts = screen.getByRole("button", { name: /Conflicts/ });
    expect(conflicts).toHaveAttribute("aria-pressed", "true");
    await user.click(conflicts);
    expect(conflicts).toHaveAttribute("aria-pressed", "false");
    expect(table()).not.toHaveTextContent("reports 89.5");
    expect(table()).toHaveTextContent("marsh2022 cites novak2020.");

    await user.click(screen.getByRole("button", { name: /Reported results/ }));
    expect(screen.queryByRole("button", { name: "TabQuote, method" })).toBeNull();
    expect(table()).not.toHaveTextContent("proposes");
    await user.click(screen.getByRole("button", { name: /Citations/ }));
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("lists the relations and results of a selected node, by keyboard too", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const novak = screen.getByRole("button", { name: /^novak2020, paper/ });
    novak.focus();
    await user.keyboard("{Enter}");
    expect(novak).toHaveAttribute("aria-pressed", "true");
    const selection = screen.getByRole("complementary", { name: "Selection" });
    expect(within(selection).getByText("Numbers in Tables are Hard to Quote")).toBeInTheDocument();
    expect(within(selection).getByRole("list", { name: "Relations of the selection" })).toHaveTextContent(
      "marsh2022 reports 89.5 where novak2020 reports 91.8",
    );
    expect(within(selection).getByRole("list", { name: "Reported results" })).toHaveTextContent(
      "TabQuote on QuoteBench (test), exact-match accuracy, p. 7",
    );

    await user.click(screen.getByRole("button", { name: "TabQuote, method" }));
    const results = within(selection).getByRole("list", { name: "Reported results" });
    expect(results).toHaveTextContent("novak2020: TabQuote on QuoteBench (test), exact-match accuracy, p. 7");
    expect(results).toHaveTextContent("marsh2022: TabQuote on QuoteBench (test), exact-match accuracy, p. 6");
  });

  it("says when no paper is indexed yet", () => {
    render(<Harness data={{ ...graph, nodes: [], edges: [] }} />);
    expect(screen.getByText(/No paper of this project is in the knowledge graph yet/)).toBeInTheDocument();
  });
});

describe("the recorded graph route", () => {
  it("renders the fixture at /dev/graph", async () => {
    render(
      <MemoryRouter initialEntries={["/dev/graph"]}>
        <App queryClient={createQueryClient()} />
      </MemoryRouter>,
    );
    expect(await screen.findByText("Recorded data")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "marsh2022, paper, in a conflict" })).toBeInTheDocument();
  });
});
