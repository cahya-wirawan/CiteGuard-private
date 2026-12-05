import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, expect, test } from "vitest";

import { createQueryClient } from "@/App";
import type { Paper } from "@/lib/api";
import { CorpusPage } from "@/pages/CorpusPage";
import { installFakeApi, problem } from "@/test/fakeApi";

const PROJECT = {
  id: "0190a3c4-0000-7000-8000-000000000042",
  title: "Robust Retrieval for Low-Resource QA",
  created_at: "2026-11-02T09:30:00Z",
};

const BIB = String.raw`
@inproceedings{vaswani2017attention,
  author = {Vaswani, Ashish and Shazeer, Noam},
  title = {Attention Is All You Need},
  year = {2017},
  doi = {10.48550/arXiv.1706.03762}
}
@article{lindqvist2024, title = {Dense Retrieval for {QA}}, author = {Lindqvist, Maja}, year = 2024}
`;

const pdf = (name: string, type = "application/pdf") =>
  new File(["%PDF-1.7\n%%EOF\n"], name, { type });

function renderCorpus() {
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[`/projects/${PROJECT.id}/corpus`]}>
        <Routes>
          <Route path="/projects/:projectId/corpus" element={<CorpusPage pollIntervalMs={25} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return user;
}

const dropZone = () => screen.getByRole("button", { name: /drop a pdf here|choose another/i });

beforeEach(() => localStorage.clear());

test("a dropped PDF goes from pending to indexed", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  const user = renderCorpus();
  expect(await screen.findByText("No papers yet")).toBeInTheDocument();

  fireEvent.drop(dropZone(), { dataTransfer: { files: [pdf("attention.pdf")] } });
  expect(await screen.findByText("attention.pdf")).toBeInTheDocument();
  await user.type(screen.getByLabelText("Cite key"), "vaswani2017attention");
  await user.type(screen.getByLabelText("Title"), "Attention Is All You Need");
  await user.type(screen.getByLabelText("Year"), "2017");
  await user.click(screen.getByRole("button", { name: "Upload and index" }));

  const row = await screen.findByTestId("paper-vaswani2017attention");
  expect(within(row).getByText("Indexing")).toBeInTheDocument();
  expect(within(row).getByRole("progressbar", { name: "Indexing vaswani2017attention" })).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("vaswani2017attention was uploaded. The list shows its indexing.");
  expect(fake.papers[PROJECT.id]?.[0]).toMatchObject({ title: "Attention Is All You Need", pub_year: 2017 });

  // The ingest worker finishes; the next poll shows it without a reload.
  fake.ingest("vaswani2017attention", { ingest_status: "INDEXED", page_count: 15, chunk_count: 48 });
  expect(await within(row).findByText("Indexed")).toBeInTheDocument();
  expect(within(row).getByText("15 pages · 48 chunks")).toBeInTheDocument();
  expect(within(row).queryByRole("progressbar")).not.toBeInTheDocument();

  // Nothing is pending any more, so polling stops.
  const lists = () => fake.calls.filter((call) => call.endsWith("/papers") && call.startsWith("GET")).length;
  const settled = lists();
  await new Promise((resolve) => setTimeout(resolve, 150));
  expect(lists()).toBe(settled);
});

test("a failed paper shows its reason", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  fake.papers[PROJECT.id] = [
    {
      id: "p1",
      cite_key: "scan2019",
      title: "A Scanned Paper",
      pub_year: 2019,
      doi: null,
      doc_sha256: "a".repeat(64),
      source_url: null,
      ingest_status: "FAILED",
      page_count: null,
      chunk_count: 0,
      ingest_error: "the PDF has no extractable text (a scan without OCR?)",
      created_at: "2026-12-01T10:00:00Z",
    } satisfies Paper,
  ];
  renderCorpus();
  const row = await screen.findByTestId("paper-scan2019");
  expect(within(row).getByText("Failed")).toBeInTheDocument();
  expect(within(row).getByText(/no extractable text/)).toBeInTheDocument();
});

test.each([
  [413, "pdf_too_large", "The PDF exceeds 50 MB.", "The PDF exceeds 50 MB."],
  [415, "unsupported_media_type", "", "This file is not a PDF."],
  [503, "broker_unavailable", "", "The ingestion queue is not available, so nothing was stored."],
  [409, "duplicate_cite_key", "The project already has a paper with cite key 'x2020'.", "already has a paper"],
])("an upload answered %i explains why", async (status, code, detail, shown) => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  fake.on(`POST /api/v1/projects/${PROJECT.id}/papers`, () => problem(status, code, detail || undefined));
  const user = renderCorpus();
  await screen.findByText("No papers yet");
  fireEvent.drop(dropZone(), { dataTransfer: { files: [pdf("x.pdf")] } });
  await user.type(screen.getByLabelText("Cite key"), "x2020");
  await user.click(screen.getByRole("button", { name: "Upload and index" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(shown);
  expect(screen.queryByTestId("paper-x2020")).not.toBeInTheDocument();
});

test("a file that is not a PDF and a missing cite key are caught before uploading", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  const user = renderCorpus();
  await screen.findByText("No papers yet");
  fireEvent.drop(dropZone(), { dataTransfer: { files: [pdf("notes.docx", "application/msword")] } });
  expect(await screen.findByRole("alert")).toHaveTextContent("not a PDF");
  fireEvent.drop(dropZone(), { dataTransfer: { files: [pdf("paper.pdf")] } });
  await user.click(screen.getByRole("button", { name: "Upload and index" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("cite key");
  await user.type(screen.getByLabelText("Cite key"), "has space");
  await user.click(screen.getByRole("button", { name: "Upload and index" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("no spaces");
  expect(fake.calls).not.toContain(`POST /api/v1/projects/${PROJECT.id}/papers`);
});

test("a loaded .bib lists the keys without a PDF and fills in the form", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  const user = renderCorpus();
  await screen.findByText("No papers yet");

  const input = document.querySelector<HTMLInputElement>('input[accept^=".bib"]');
  expect(input).not.toBeNull();
  await user.upload(input!, new File([BIB], "references.bib", { type: "text/x-bibtex" }));
  const missing = await screen.findByRole("region", { name: /without a pdf/i });
  expect(within(missing).getByText("vaswani2017attention")).toBeInTheDocument();
  expect(within(missing).getByText("Ashish Vaswani, Noam Shazeer · 2017")).toBeInTheDocument();
  expect(screen.getByText(/2 entries, 2 without a PDF/)).toBeInTheDocument();

  // A file named after the arXiv ID is matched to its entry.
  fireEvent.drop(dropZone(), { dataTransfer: { files: [pdf("1706.03762v7.pdf")] } });
  expect(await screen.findByDisplayValue("vaswani2017attention")).toBeInTheDocument();
  expect(screen.getByLabelText("Title")).toHaveValue("Attention Is All You Need");
  expect(screen.getByLabelText("DOI")).toHaveValue("10.48550/arxiv.1706.03762");
  await user.click(screen.getByRole("button", { name: "Upload and index" }));
  await screen.findByTestId("paper-vaswani2017attention");
  await waitFor(() => expect(within(missing).queryByText("vaswani2017attention")).not.toBeInTheDocument());

  // "Add PDF" picks the key and its metadata.
  await user.click(within(missing).getByRole("button", { name: "Add the PDF for lindqvist2024" }));
  expect(screen.getByLabelText("Cite key")).toHaveValue("lindqvist2024");
  expect(screen.getByLabelText("Title")).toHaveValue("Dense Retrieval for QA");
  expect(dropZone()).toHaveFocus();

  // The .bib stays loaded after a reload, and was never sent to the API.
  expect(localStorage.getItem(`citeguard.bibliography.${PROJECT.id}`)).toContain("lindqvist2024");
  expect(fake.calls.filter((call) => call.startsWith("POST"))).toEqual([
    `POST /api/v1/projects/${PROJECT.id}/papers`,
  ]);
});

test("another user's project is not found", async () => {
  installFakeApi({ session: "valid", projects: [] });
  renderCorpus();
  expect(await screen.findByRole("heading", { name: "Project not found" })).toBeInTheDocument();
});

test("without an ingest worker a pending paper is shown as waiting, not as in progress", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  fake.workers = { ingest: { running: false }, audit: { running: true } };
  fake.papers[PROJECT.id] = [
    {
      id: "0190a3c4-0000-7000-9000-000000000001",
      cite_key: "vaswani2017attention",
      title: "Attention Is All You Need",
      pub_year: 2017,
      doi: null,
      doc_sha256: "a".repeat(64),
      source_url: null,
      ingest_status: "PENDING",
      page_count: null,
      chunk_count: 0,
      ingest_error: null,
      created_at: new Date(Date.now() - 31 * 60_000).toISOString(),
    } as Paper,
  ];
  renderCorpus();

  const notice = await screen.findByTestId("waiting-for-ingest-worker");
  expect(notice).toHaveTextContent("No ingest worker is running");
  expect(notice).toHaveTextContent("docker compose --profile workers up -d");
  const row = screen.getByTestId("paper-vaswani2017attention");
  expect(within(row).getByText(/Waiting for the ingest worker · queued 31 min/)).toBeInTheDocument();
  expect(within(row).queryByRole("progressbar")).not.toBeInTheDocument();
  expect(within(row).queryByText(/Parsing, chunking/)).not.toBeInTheDocument();

  // A worker started and indexed it: nothing is queued, so the notice goes.
  fake.workers = { ingest: { running: true }, audit: { running: true } };
  fake.ingest("vaswani2017attention", { ingest_status: "INDEXED", page_count: 15, chunk_count: 48 });
  expect(await within(row).findByText("Indexed")).toBeInTheDocument();
  expect(screen.queryByTestId("waiting-for-ingest-worker")).not.toBeInTheDocument();
});

test("the worker status is asked only while a paper is pending, and an unknown one changes nothing", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  fake.on("GET /api/v1/workers", () => problem(503, "broker_unavailable", "Not available."));
  fake.papers[PROJECT.id] = [
    {
      id: "0190a3c4-0000-7000-9000-000000000001",
      cite_key: "vaswani2017attention",
      title: null,
      pub_year: null,
      doi: null,
      doc_sha256: "a".repeat(64),
      source_url: null,
      ingest_status: "PENDING",
      page_count: null,
      chunk_count: 0,
      ingest_error: null,
      created_at: new Date().toISOString(),
    } as Paper,
  ];
  renderCorpus();
  const row = await screen.findByTestId("paper-vaswani2017attention");
  await waitFor(() => expect(fake.calls).toContain("GET /api/v1/workers"));
  expect(within(row).getByText(/Parsing, chunking/)).toBeInTheDocument();
  expect(screen.queryByTestId("waiting-for-ingest-worker")).not.toBeInTheDocument();

  fake.ingest("vaswani2017attention", { ingest_status: "INDEXED", page_count: 1, chunk_count: 1 });
  expect(await within(row).findByText("Indexed")).toBeInTheDocument();
  const asked = fake.calls.filter((call) => call === "GET /api/v1/workers").length;
  await new Promise((resolve) => setTimeout(resolve, 150));
  expect(fake.calls.filter((call) => call === "GET /api/v1/workers").length).toBe(asked);
});
