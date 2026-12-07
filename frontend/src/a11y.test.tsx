/* W3-11: every page passes axe's WCAG 2.2 A/AA rules without a serious or
   critical violation, in the light and the dark theme (src/test/axe.ts). */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, test } from "vitest";

import { App, createQueryClient } from "@/App";
import { setTheme } from "@/lib/theme";
import { seriousViolations } from "@/test/axe";
import { installFakeApi, json, problem } from "@/test/fakeApi";
import { installFakeEventSource } from "@/test/fakeEventSource";
import report from "@/test/fixtures/audit-report.json";
import graph from "@/test/fixtures/project-graph.json";
import source from "@/test/fixtures/related-work.tex?raw";

const PROJECT = { id: report.project_id, title: "Thesis", created_at: "2026-11-30T09:00:00Z" };
const RUN = report.run_id;
const P = `/api/v1/projects/${PROJECT.id}`;

function world(session: "valid" | "none" = "valid") {
  const fake = installFakeApi({ session, projects: [PROJECT] });
  fake.on(`GET ${P}/audits`, () =>
    json(200, {
      items: [
        {
          id: RUN,
          status: "COMPLETED",
          file_path: report.file_path,
          section_heading: null,
          ablation_profile: "full",
          claims_total: report.claims.length,
          error: null,
          created_at: report.created_at,
          started_at: report.created_at,
          completed_at: report.completed_at,
        },
      ],
    }),
  );
  fake.on(`GET ${P}/files`, () =>
    json(200, { items: [{ path: report.file_path, size: source.length }] }),
  );
  fake.on(`GET ${P}/files/source`, () =>
    json(200, { path: report.file_path, content: source, sha256: "0".repeat(64) }),
  );
  fake.on(`GET ${P}/graph`, () => json(200, graph));
  fake.on(`GET /api/v1/audits/${RUN}/report`, () => json(200, report));
  fake.on(`GET /api/v1/audits/${RUN}/stream`, () => new Response(null, { status: 204 }));
  installFakeEventSource();
  return fake;
}

function renderAt(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <App queryClient={createQueryClient()} />
    </MemoryRouter>,
  );
}

const PAGES: { name: string; path: string; ready: () => Promise<unknown>; session?: "none" }[] = [
  {
    name: "landing",
    path: "/",
    session: "none",
    ready: () => screen.findByRole("heading", { level: 1 }),
  },
  { name: "about", path: "/about", ready: () => screen.findAllByRole("link", { name: "Open your projects" }) },
  {
    name: "login",
    path: "/login",
    session: "none",
    ready: () => screen.findByRole("heading", { name: "Log in" }),
  },
  {
    name: "register",
    path: "/register",
    session: "none",
    ready: () => screen.findByLabelText("Password"),
  },
  { name: "welcome", path: "/welcome", ready: () => screen.findByRole("heading", { name: "Welcome to CiteGuard" }) },
  { name: "projects", path: "/projects", ready: () => screen.findByRole("link", { name: /Thesis/ }) },
  {
    name: "project",
    path: `/projects/${PROJECT.id}`,
    ready: () => screen.findByRole("link", { name: new RegExp(report.file_path) }),
  },
  {
    name: "project with the upload panel",
    path: `/projects/${PROJECT.id}`,
    ready: async () => {
      await screen.findByRole("link", { name: new RegExp(report.file_path) });
      fireEvent.click(screen.getByRole("button", { name: "Upload or paste a chapter" }));
      fireEvent.click(screen.getByRole("radio", { name: "Paste text" }));
      return screen.findByLabelText("Chapter (LaTeX)");
    },
  },
  {
    name: "corpus",
    path: `/projects/${PROJECT.id}/corpus`,
    ready: () => screen.findByText("No papers yet"),
  },
  {
    name: "graph explorer",
    path: `/projects/${PROJECT.id}/graph`,
    ready: () => screen.findByRole("heading", { name: "Knowledge graph" }),
  },
  {
    name: "live workbench",
    path: `/projects/${PROJECT.id}/audits/${RUN}?claim=${report.claims[0]!.claim_id}`,
    ready: () => screen.findByRole("region", { name: "Evidence" }),
  },
  {
    name: "recorded workbench",
    path: `/dev/workbench?claim=${report.claims[0]!.claim_id}`,
    ready: () => screen.findByRole("region", { name: "Revision" }),
  },
  {
    name: "benchmarks",
    path: "/benchmarks",
    ready: () => screen.findByRole("heading", { name: "Ablations" }),
  },
  { name: "404", path: "/no/such/page", ready: () => screen.findByText("Page not found") },
];

describe.each(["light", "dark"] as const)("in the %s theme", (theme) => {
  beforeEach(() => setTheme(theme));
  afterEach(() => setTheme("system"));

  test.each(PAGES)("the $name page has no serious accessibility violation", async (page) => {
    world(page.session);
    renderAt(page.path);
    await page.ready();
    expect(document.documentElement.classList.contains("dark")).toBe(theme === "dark");
    expect(await seriousViolations()).toEqual([]);
  });
});

test("a 503 from the graph is an alert with a way to try again", async () => {
  const fake = world();
  fake.on(`GET ${P}/graph`, () => problem(503, "graph_unavailable", "Neo4j is down."));
  renderAt(`/projects/${PROJECT.id}/graph`);
  // React Query retries a 5xx twice before the error shows.
  const alert = await screen.findByRole("alert", {}, { timeout: 8000 });
  expect(alert).toHaveTextContent("The knowledge graph is not reachable right now");
  expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(await seriousViolations()).toEqual([]);
}, 15_000);

test.each(["light", "dark"] as const)(
  "deleting an upload asks first, without a serious violation (%s)",
  async (theme) => {
    setTheme(theme);
    const fake = world();
    fake.on(`GET ${P}/files`, () =>
      json(200, { items: [{ path: "uploads/20261205-100000/chapter.tex", size: 10 }] }),
    );
    renderAt(`/projects/${PROJECT.id}`);
    fireEvent.click(await screen.findByRole("button", { name: "Delete this upload" }));
    expect(screen.getByRole("group", { name: /Delete uploads/ })).toBeInTheDocument();
    expect(await seriousViolations()).toEqual([]);
    setTheme("system");
  },
);

test.each(["light", "dark"] as const)(
  "the review table of the cited papers has no serious violation (%s)",
  async (theme) => {
    setTheme(theme);
    const fake = world();
    const entry = { in_bib: true, authors: ["Erik Lindqvist"], year: 2021, doi: null, in_corpus: false };
    fake.on(`POST ${P}/papers/discover`, () =>
      json(200, {
        entries: [
          { ...entry, cite_key: "lindqvist2021", title: "Dense Retrieval for Claim Verification", arxiv_id: "2105.01234" },
          { ...entry, cite_key: "marsh2022", title: "Fusion Retrieval: When Lexical Beats Dense", arxiv_id: null },
          { ...entry, cite_key: "dubois2023", title: null, arxiv_id: null, in_bib: false },
        ],
      }),
    );
    fake.on(`POST ${P}/papers/lookup`, (body) => {
      const exact = Boolean((body as { arxiv_id?: string }).arxiv_id);
      return json(200, {
        found: true, match: exact ? "arxiv" : "title", title: null, authors: [], year: null, doi: null,
        arxiv_id: null, pdf_url: "https://arxiv.org/pdf/2105.01234", pdf_source: "arxiv",
      });
    });
    renderAt(`/projects/${PROJECT.id}/corpus`);
    const list = await screen.findByRole("button", { name: "List the cited papers" });
    await waitFor(() => expect(list).toBeEnabled());
    fireEvent.click(list);
    await screen.findByText("matched by title only: check it");
    expect(await seriousViolations()).toEqual([]);
    setTheme("system");
  },
);

test.each(["light", "dark"] as const)(
  "papers in every ingestion and graph state have no serious violation (%s)",
  async (theme) => {
    setTheme(theme);
    const fake = world();
    const paper = {
      title: "A Fictional Paper", pub_year: 2021, doi: null, doc_sha256: "a".repeat(64),
      source_url: null, page_count: null, chunk_count: 0, ingest_error: null,
      graph_status: "PENDING", graph_error: null, created_at: new Date().toISOString(),
    } as const;
    fake.papers[PROJECT.id] = [
      { ...paper, id: "p1", cite_key: "pending2021", ingest_status: "PENDING" },
      { ...paper, id: "p2", cite_key: "building2021", ingest_status: "INDEXED", page_count: 4, chunk_count: 12 },
      {
        ...paper, id: "p3", cite_key: "graphless2021", ingest_status: "INDEXED", page_count: 4,
        chunk_count: 12, graph_status: "FAILED", graph_error: "The knowledge graph failed 4 times.",
      },
      { ...paper, id: "p4", cite_key: "ready2021", ingest_status: "INDEXED", graph_status: "READY" },
      { ...paper, id: "p5", cite_key: "scan2021", ingest_status: "FAILED", ingest_error: "No text layer." },
    ];
    renderAt(`/projects/${PROJECT.id}/corpus`);
    await screen.findByText("The knowledge graph failed 4 times.");
    expect(screen.getByText(/Building the knowledge graph/)).toBeInTheDocument();
    expect(await seriousViolations()).toEqual([]);
    setTheme("system");
  },
);
