import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { expect, test } from "vitest";

import type { ProjectGraph } from "@/audit/graph";
import { App, createQueryClient } from "@/App";
import { ProjectGraphPage } from "@/pages/ProjectGraphPage";
import { installFakeApi, json, problem } from "@/test/fakeApi";
import recorded from "@/test/fixtures/project-graph.json";

const PROJECT = {
  id: "0190a3c4-0000-7000-8000-000000000042",
  title: "Robust Retrieval for Low-Resource QA",
  created_at: "2026-11-02T09:30:00Z",
};
const GRAPH = `GET /api/v1/projects/${PROJECT.id}/graph`;

function renderPage() {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[`/projects/${PROJECT.id}/graph`]}>
        <Routes>
          <Route path="/projects/:projectId/graph" element={<ProjectGraphPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

test("the explorer shows the project's graph from the API", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  fake.on(GRAPH, () => json(200, { ...(recorded as ProjectGraph), project_id: PROJECT.id }));
  renderPage();
  expect(await screen.findByRole("button", { name: "marsh2022, paper, in a conflict" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Knowledge graph" })).toBeInTheDocument();
  expect(fake.calls).toContain(GRAPH);
});

test("an unreachable graph is said so", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  fake.on(GRAPH, () => problem(503, "graph_unavailable", "The knowledge graph is not reachable."));
  renderPage();
  expect(
    await screen.findByText(/not reachable right now/, {}, { timeout: 5000 }),
  ).toBeInTheDocument();
});

test("another user's project is not found", async () => {
  const fake = installFakeApi({ session: "valid", projects: [] });
  fake.on(GRAPH, () => problem(404, "project_not_found", "Project not found."));
  renderPage();
  expect(await screen.findByText("Project not found")).toBeInTheDocument();
});

test("the project page links to the explorer", async () => {
  installFakeApi({ session: "valid", projects: [PROJECT] });
  render(
    <MemoryRouter initialEntries={[`/projects/${PROJECT.id}`]}>
      <App queryClient={createQueryClient()} />
    </MemoryRouter>,
  );
  expect(await screen.findByRole("link", { name: /Knowledge graph/ })).toHaveAttribute(
    "href",
    `/projects/${PROJECT.id}/graph`,
  );
});
