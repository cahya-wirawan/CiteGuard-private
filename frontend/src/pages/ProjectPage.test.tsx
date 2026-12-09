import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useParams } from "react-router";
import { expect, test, vi } from "vitest";

import { createQueryClient } from "@/App";
import type { AuditRunListItem } from "@/lib/api";
import { ProjectPage } from "@/pages/ProjectPage";
import { AUDIT_FORM_ID } from "@/projects/GettingStarted";
import fixture from "@/test/fixtures/audit-report.json";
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

const AUDITS = /audits/i;

test("the runs are listed and a running one moves on without a reload", async () => {
  const runs = [
    run(2, { status: "RUNNING", section_heading: "Background", started_at: "2026-12-03T10:00:01Z" }),
    run(1, { status: "FAILED", error: "ValueError: the chapter has no claims" }),
  ];
  const { fake } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, { items: [], truncated: false }));
    fake.on(`GET /api/v1/projects/${PROJECT.id}/audits`, () => json(200, { items: runs }));
  });

  const list = await screen.findByRole("list", { name: AUDITS });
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
  expect(within(await screen.findByRole("list", { name: AUDITS })).getByRole("link")).toHaveTextContent("Queued");
});

test("a chapter and its .bib are uploaded and the audit form selects them", async () => {
  let form: FormData | null = null;
  let sent: unknown = null;
  const uploaded = {
    chapter: { path: "uploads/20261205-183012/related-work.tex", size: 30 },
    bibliography: { path: "uploads/20261205-183012/references.bib", size: 20 },
  };
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () =>
      json(200, {
        items: form ? [uploaded.chapter, uploaded.bibliography] : [],
        truncated: false,
      }),
    );
    fake.on(`POST /api/v1/projects/${PROJECT.id}/files`, (body) => {
      form = body as FormData;
      return json(201, uploaded);
    });
    fake.on(`POST /api/v1/projects/${PROJECT.id}/audits`, (body) => {
      sent = body;
      return json(202, run(1, { file_path: uploaded.chapter.path }));
    });
  });

  // With no chapter to choose, the upload panel is open from the start.
  const panel = await screen.findByRole("form", { name: "Upload or paste a chapter" });
  const add = within(panel).getByRole("button", { name: "Add the chapter" });
  expect(add).toBeDisabled();
  await user.upload(
    within(panel).getByLabelText("Chapter (.tex)"),
    new File(["Text \\cite{x}.\n"], "related-work.tex", { type: "text/x-tex" }),
  );
  await user.upload(
    within(panel).getByLabelText("Bibliography (.bib, optional)"),
    new File(["@misc{x, title={X}}\n"], "references.bib"),
  );
  await user.click(add);

  await waitFor(() => expect(screen.queryByRole("form", { name: "Upload or paste a chapter" })).toBeNull());
  expect((form!.get("chapter") as File).name).toBe("related-work.tex");
  expect((form!.get("bibliography") as File).name).toBe("references.bib");
  expect(screen.getByLabelText("Chapter")).toHaveValue(uploaded.chapter.path);
  expect(screen.getByLabelText("Bibliography")).toHaveValue(uploaded.bibliography.path);

  await user.click(screen.getByRole("button", { name: "Start the audit" }));
  expect(await screen.findByText(`Workbench of ${run(1, {}).id}`)).toBeInTheDocument();
  expect(sent).toEqual({ file_path: uploaded.chapter.path, bib_path: uploaded.bibliography.path });
});

test("pasted text is sent as a chapter file, and refusals are explained", async () => {
  const forms: FormData[] = [];
  const { user } = setup((fake) => {
    const pastedFile = { path: "uploads/20261205-183100/chapter.tex", size: 17 };
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () =>
      json(200, {
        items: [...(forms.length === 2 ? [pastedFile] : []), { path: "chapters/intro.tex", size: 10 }],
        truncated: false,
      }),
    );
    fake.on(`POST /api/v1/projects/${PROJECT.id}/files`, (body) => {
      forms.push(body as FormData);
      return forms.length === 1
        ? problem(422, "not_utf8", "The chapter is not UTF-8 text.")
        : json(201, { chapter: { path: "uploads/20261205-183100/chapter.tex", size: 17 }, bibliography: null });
    });
  });

  // A chapter is listed, so the panel starts closed.
  const chapter = await screen.findByLabelText("Chapter");
  await waitFor(() => expect(chapter).toHaveValue("chapters/intro.tex"));
  expect(screen.queryByRole("form", { name: "Upload or paste a chapter" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Upload or paste a chapter" }));
  const panel = screen.getByRole("form", { name: "Upload or paste a chapter" });
  await user.click(within(panel).getByRole("radio", { name: "Paste text" }));
  await user.type(within(panel).getByLabelText("Chapter (LaTeX)"), "Pasted sentence.");
  await user.click(within(panel).getByRole("button", { name: "Add the chapter" }));

  expect(await within(panel).findByText("The chapter is not UTF-8 text.")).toBeInTheDocument();
  const first = forms[0]!.get("chapter") as File;
  expect(first.name).toBe("chapter.tex");
  // jsdom's File has no text(); FileReader reads it.
  const text = await new Promise<string>((resolve) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.readAsText(first);
  });
  expect(text).toBe("Pasted sentence.");
  expect(forms[0]!.get("bibliography")).toBeNull();

  await user.click(within(panel).getByRole("button", { name: "Add the chapter" }));
  await waitFor(() => expect(chapter).toHaveValue("uploads/20261205-183100/chapter.tex"));
  // The listed bibliography choice is kept when no .bib was sent.
  expect(screen.getByLabelText("Bibliography")).toHaveValue("");
});

test("a server that keeps no uploads says so", async () => {
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, { items: [], truncated: false }));
    fake.on(`POST /api/v1/projects/${PROJECT.id}/files`, () =>
      problem(503, "uploads_unavailable", "This server does not accept thesis uploads."),
    );
  });
  const panel = await screen.findByRole("form", { name: "Upload or paste a chapter" });
  await user.upload(within(panel).getByLabelText("Chapter (.tex)"), new File(["x"], "c.tex"));
  await user.click(within(panel).getByRole("button", { name: "Add the chapter" }));
  expect(await within(panel).findByText(/does not accept uploaded chapters/)).toBeInTheDocument();
});

test("a LaTeX project is uploaded as a .zip, a chapter in a folder is selected and skipped files are listed", async () => {
  let form: FormData | null = null;
  const version = "uploads/20261209-160000";
  const uploaded = {
    items: [
      { path: `${version}/main.tex`, size: 40 },
      { path: `${version}/references.bib`, size: 900 },
      { path: `${version}/chapters/introduction.tex`, size: 2000 },
      { path: `${version}/chapters/related-work.tex`, size: 4000 },
    ],
    skipped: [{ path: "chapters/appendix.tex", reason: "not_utf8" }],
    ignored: 7,
  };
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () =>
      json(200, { items: form ? uploaded.items : [], truncated: false }),
    );
    fake.on(`POST /api/v1/projects/${PROJECT.id}/files/archive`, (body) => {
      form = body as FormData;
      return json(201, uploaded);
    });
  });

  const panel = await screen.findByRole("form", { name: "Upload or paste a chapter" });
  await user.click(within(panel).getByRole("radio", { name: "Upload a project" }));
  const add = within(panel).getByRole("button", { name: "Add the project" });
  expect(add).toBeDisabled();
  await user.upload(
    within(panel).getByLabelText("LaTeX project (.zip)"),
    new File(["PK"], "thesis.zip", { type: "application/zip" }),
  );
  await user.click(add);

  await waitFor(() => expect(screen.queryByRole("form", { name: "Upload or paste a chapter" })).toBeNull());
  expect((form!.get("archive") as File).name).toBe("thesis.zip");
  // The first chapter inside a folder, not main.tex, which mostly holds \input lines.
  expect(screen.getByLabelText("Chapter")).toHaveValue(`${version}/chapters/introduction.tex`);
  expect(screen.getByLabelText("Bibliography")).toHaveValue(`${version}/references.bib`);
  const summary = screen.getByRole("status");
  expect(summary).toHaveTextContent("Added 4 files from the project; 7 other entries were left out.");
  expect(summary).toHaveTextContent("chapters/appendix.tex, not UTF-8 text");
});

test("a project archive the server refuses is explained", async () => {
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, { items: [], truncated: false }));
    fake.on(`POST /api/v1/projects/${PROJECT.id}/files/archive`, () =>
      problem(422, "no_thesis_files", "The archive has no .tex, .md or .bib file that can be audited."),
    );
  });
  const panel = await screen.findByRole("form", { name: "Upload or paste a chapter" });
  await user.click(within(panel).getByRole("radio", { name: "Upload a project" }));
  await user.upload(within(panel).getByLabelText("LaTeX project (.zip)"), new File(["PK"], "figures.zip"));
  await user.click(within(panel).getByRole("button", { name: "Add the project" }));
  expect(await within(panel).findByText(/has no .tex, .md or .bib file/)).toBeInTheDocument();
});

test("an uploaded chapter is deleted after a confirmation, and a file in use is kept", async () => {
  const older = { path: "uploads/20261205-100000/chapter.tex", size: 10 };
  const newer = { path: "uploads/20261205-183012/related-work.tex", size: 30 };
  const bib = { path: "uploads/20261205-183012/references.bib", size: 20 };
  let items = [newer, bib, older, { path: "chapters/intro.tex", size: 10 }];
  const deleted: string[] = [];
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, { items, truncated: false }));
    fake.on(`DELETE /api/v1/projects/${PROJECT.id}/files`, () => {
      const url = new URL(String(vi.mocked(fetch).mock.calls.at(-1)![0]), "http://localhost");
      deleted.push(url.searchParams.get("path") ?? "");
      return deleted.length === 1
        ? problem(409, "file_in_use", `An audit that is queued or running reads ${newer.path}.`)
        : ((items = items.filter((file) => file.path !== newer.path)), new Response(null, { status: 204 }));
    });
  });

  const chapter = await screen.findByLabelText("Chapter");
  await waitFor(() => expect(chapter).toHaveValue(newer.path));
  expect(screen.getByLabelText("Bibliography")).toHaveValue(bib.path);
  // One delete button for the chosen chapter and one for the chosen .bib.
  expect(screen.getAllByRole("button", { name: "Delete this upload" })).toHaveLength(2);

  await user.click(screen.getAllByRole("button", { name: "Delete this upload" })[0]!);
  const confirm = screen.getByRole("group", { name: `Delete ${newer.path}` });
  await user.click(within(confirm).getByRole("button", { name: "Delete" }));
  expect(await within(confirm).findByText(/queued or running reads/)).toBeInTheDocument();
  expect(chapter).toHaveValue(newer.path);

  await user.click(within(confirm).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(chapter).toHaveValue(older.path));
  expect(screen.queryByRole("group", { name: `Delete ${newer.path}` })).toBeNull();
  expect(within(chapter).getAllByRole("option").map((o) => o.textContent)).toEqual([
    older.path,
    "chapters/intro.tex",
  ]);

  expect(deleted).toEqual([newer.path, newer.path]);
  // A file of the project directory has no delete button.
  await user.selectOptions(chapter, "chapters/intro.tex");
  expect(screen.getAllByRole("button", { name: "Delete this upload" })).toHaveLength(1);
});

test("deleting can be cancelled", async () => {
  const { user, fake } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () =>
      json(200, { items: [{ path: "uploads/20261205-100000/chapter.tex", size: 10 }], truncated: false }),
    );
  });
  await waitFor(() => expect(screen.getByLabelText("Chapter")).toHaveValue("uploads/20261205-100000/chapter.tex"));
  await user.click(screen.getByRole("button", { name: "Delete this upload" }));
  await user.click(screen.getByRole("button", { name: "Keep it" }));
  expect(screen.getByRole("button", { name: "Delete this upload" })).toBeInTheDocument();
  expect(fake.calls.some((call) => call.startsWith("DELETE"))).toBe(false);
});

/* The getting-started steps (src/projects/GettingStarted.tsx). */

const CHAPTER_FILES = { items: [{ path: "chapters/results.tex", size: 10 }], truncated: false };

function withReport(reviewState: "PENDING" | "ACCEPTED") {
  return {
    ...fixture,
    claims: fixture.claims.map((claim) =>
      claim.patch ? { ...claim, patch: { ...claim.patch, review_state: reviewState } } : claim,
    ),
  };
}

test("a new project lists the first steps and starts with adding a chapter", async () => {
  localStorage.clear();
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, { items: [], truncated: false }));
  });

  const steps = await screen.findByRole("region", { name: "Getting started" });
  expect(within(steps).getByText("0 of 4 steps done")).toBeInTheDocument();
  const current = within(steps)
    .getAllByRole("listitem")
    .find((item) => item.getAttribute("aria-current") === "step");
  expect(current).toHaveTextContent("Add a chapter");

  await user.click(within(steps).getByRole("button", { name: "Go to Audit a chapter" }));
  expect(document.activeElement).toBe(document.getElementById(AUDIT_FORM_ID));
});

test("with a chapter, papers and a finished audit, the step left is the review", async () => {
  localStorage.clear();
  const finished = run(1, { status: "COMPLETED", claims_total: 8, completed_at: "2026-12-03T10:02:00Z" });
  setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, CHAPTER_FILES));
    fake.on(`GET /api/v1/projects/${PROJECT.id}/papers`, () => json(200, { items: [{ id: "p" }] }));
    fake.on(`GET /api/v1/projects/${PROJECT.id}/audits`, () => json(200, { items: [finished] }));
    fake.on(`GET /api/v1/audits/${finished.id}/report`, () => json(200, withReport("PENDING")));
  });

  const steps = await screen.findByRole("region", { name: "Getting started" });
  expect(within(steps).getByText("3 of 4 steps done")).toBeInTheDocument();
  expect(within(steps).getByText(/accept or dismiss the 2 patches the audit suggests/)).toBeInTheDocument();
  expect(within(steps).getByRole("link", { name: "Open the audit" })).toHaveAttribute(
    "href",
    `/projects/${PROJECT.id}/audits/${finished.id}`,
  );
});

test("the steps are gone once the finished audit has nothing left to review", async () => {
  localStorage.clear();
  const finished = run(1, { status: "COMPLETED", claims_total: 8, completed_at: "2026-12-03T10:02:00Z" });
  const { fake } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, CHAPTER_FILES));
    fake.on(`GET /api/v1/projects/${PROJECT.id}/audits`, () => json(200, { items: [finished] }));
    fake.on(`GET /api/v1/audits/${finished.id}/report`, () => json(200, withReport("ACCEPTED")));
  });

  await waitFor(() => expect(fake.calls).toContain(`GET /api/v1/audits/${finished.id}/report`));
  await screen.findByRole("link", { name: /Completed/ });
  expect(screen.queryByRole("region", { name: "Getting started" })).not.toBeInTheDocument();
});

test("hidden steps stay hidden for that project", async () => {
  localStorage.clear();
  const { user } = setup((fake) => {
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files`, () => json(200, { items: [], truncated: false }));
  });

  await user.click(await screen.findByRole("button", { name: "Hide these steps" }));

  expect(screen.queryByRole("region", { name: "Getting started" })).not.toBeInTheDocument();
  expect(localStorage.getItem(`citeguard:getting-started-hidden:${PROJECT.id}`)).toBe("1");
});
