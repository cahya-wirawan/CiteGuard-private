import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useParams } from "react-router";
import { expect, test } from "vitest";

import { createQueryClient } from "@/App";
import type { AuditRunListItem } from "@/lib/api";
import { ProjectPage } from "@/pages/ProjectPage";
import { installFakeApi, json, problem } from "@/test/fakeApi";

const PROJECT = {
  id: "0190a3c4-0000-7000-8000-000000000042",
  title: "Robust Retrieval for Low-Resource QA",
  created_at: "2026-11-02T09:30:00Z",
};

const run = (n: number, fields: Partial<AuditRunListItem>): AuditRunListItem => ({
  id: `0190a3c4-0000-7000-a000-${String(n).padStart(12, "0")}`,
  project_id: PROJECT.id,
  status: "QUEUED",
  file_path: "chapters/related-work.tex",
  section_heading: null,
  bib_path: null,
  ablation_profile: "full",
  created_at: "2026-12-03T10:00:00Z",
  started_at: null,
  completed_at: null,
  claims_total: null,
  error: null,
  ...fields,
});

function RunPage() {
  const { runId } = useParams();
  return <p>Workbench of {runId}</p>;
}

function setup(configure: (fake: ReturnType<typeof installFakeApi>) => void) {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  fake.on(`GET /api/v1/projects/${PROJECT.id}/audits`, () => json(200, { items: [] }));
  configure(fake);
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[`/projects/${PROJECT.id}`]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectPage runsPollMs={25} />} />
          <Route path="/projects/:projectId/audits/:runId" element={<RunPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { fake, user };
}

test("an audit of a listed chapter is started and opens the workbench", async () => {
  let sent: unknown = null;
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () =>
      json(200, {
        items: [
          { path: "appendix.md", size: 12 },
          { path: "references.bib", size: 900 },
          { path: "chapters/related-work.tex", size: 4000 },
        ],
        truncated: false,
      }),
    );
    fake.on(`POST /api/v1/projects/${PROJECT.id}/audits`, (body) => {
      sent = body;
      return json(202, run(1, {}));
    });
  });

  const chapter = await screen.findByLabelText("Chapter");
  await waitFor(() => expect(chapter).toBeEnabled());
  expect(within(chapter).getAllByRole("option").map((o) => o.textContent)).toEqual([
    "appendix.md",
    "chapters/related-work.tex",
  ]);
  expect(screen.getByLabelText("Bibliography")).toHaveValue("references.bib");
  expect(await screen.findByText("No audits yet")).toBeInTheDocument();

  await user.selectOptions(chapter, "chapters/related-work.tex");
  await user.type(screen.getByLabelText("Section (optional)"), "Retrieval for Verification");
  await user.click(screen.getByRole("button", { name: "Start the audit" }));

  expect(await screen.findByText(`Workbench of ${run(1, {}).id}`)).toBeInTheDocument();
  expect(sent).toEqual({
    file_path: "chapters/related-work.tex",
    section_heading: "Retrieval for Verification",
    bib_path: "references.bib",
  });
});

test("without a file listing the chapter's path is typed, and refusals are explained", async () => {
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () =>
      problem(503, "projects_unavailable", "The API is not configured to read thesis files."),
    );
    fake.on(`POST /api/v1/projects/${PROJECT.id}/audits`, () =>
      problem(422, "chapter_not_found", "No such file in the project: chapters/x.tex"),
    );
  });

  const chapter = await screen.findByRole("textbox", { name: "Chapter" });
  expect(screen.getByText(/cannot be listed here/)).toBeInTheDocument();
  await user.type(chapter, "chapters/x.tex");
  await user.click(screen.getByRole("button", { name: "Start the audit" }));

  expect(await screen.findByText("No such file in the project: chapters/x.tex")).toBeInTheDocument();
});

test("the runs are listed and a running one moves on without a reload", async () => {
  const runs = [
    run(2, { status: "RUNNING", section_heading: "Background", started_at: "2026-12-03T10:00:01Z" }),
    run(1, { status: "FAILED", error: "ValueError: the chapter has no claims" }),
  ];
  const { fake } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, { items: [], truncated: false }));
    fake.on(`GET /api/v1/projects/${PROJECT.id}/audits`, () => json(200, { items: runs }));
  });

  const list = await screen.findByRole("list");
  const items = within(list).getAllByRole("link");
  expect(items).toHaveLength(2);
  expect(items[0]).toHaveTextContent("Running");
  expect(items[0]).toHaveTextContent("§ Background");
  expect(items[0]).toHaveAttribute("href", `/projects/${PROJECT.id}/audits/${runs[0]!.id}`);
  expect(items[1]).toHaveTextContent("Failed");
  expect(items[1]).toHaveTextContent("ValueError: the chapter has no claims");

  runs[0] = { ...runs[0]!, status: "COMPLETED", claims_total: 12, completed_at: "2026-12-03T10:02:00Z" };
  await waitFor(() => expect(within(list).getAllByRole("link")[0]).toHaveTextContent("Completed"));
  expect(within(list).getAllByRole("link")[0]).toHaveTextContent("12 claims");
  // Nothing is running any more, so the list is not fetched again.
  const fetches = () => fake.calls.filter((call) => call.endsWith("/audits")).length;
  const settled = fetches();
  await new Promise((resolve) => setTimeout(resolve, 150));
  expect(fetches()).toBe(settled);
});

test("a queued audit without an audit worker says what it is waiting for", async () => {
  setup((fake) => {
    fake.workers = { ingest: { running: true }, audit: { running: false } };
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, { items: [], truncated: false }));
    fake.on(`GET /api/v1/projects/${PROJECT.id}/audits`, () => json(200, { items: [run(1, {})] }));
  });
  const notice = await screen.findByTestId("waiting-for-audit-worker");
  expect(notice).toHaveTextContent("No audit worker is running");
  expect(within(await screen.findByRole("list")).getByRole("link")).toHaveTextContent("Queued");
});
