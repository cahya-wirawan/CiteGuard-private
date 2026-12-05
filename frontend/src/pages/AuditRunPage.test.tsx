import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, expect, test } from "vitest";

import type { ProgressEvent } from "@/audit/events";
import type { AuditReport, ReportClaim } from "@/audit/report";
import { createQueryClient } from "@/App";
import AuditRunPage from "@/pages/AuditRunPage";
import { installFakeApi, json, problem } from "@/test/fakeApi";
import { FakeEventSource, installFakeEventSource } from "@/test/fakeEventSource";
import fixture from "@/test/fixtures/audit-report.json";
import source from "@/test/fixtures/related-work.tex?raw";

const recorded = fixture as AuditReport;
const RUN = recorded.run_id;
const PROJECT = { id: recorded.project_id, title: "Thesis", created_at: "2026-11-30T09:00:00Z" };
const [OKAFOR, LINDQVIST] = recorded.claims as [ReportClaim, ReportClaim];

let seq = 0;
const at = "2026-12-03T10:00:00Z";
const base = () => ({ run_id: RUN, seq: seq++, emitted_at: at });

const extracted = (claim: ReportClaim): ProgressEvent => ({
  ...base(),
  type: "CLAIM_EXTRACTED",
  claim_id: claim.claim_id,
  file_path: recorded.file_path,
  line_start: claim.line_start,
  line_end: claim.line_end,
  cite_key: claim.cite_key,
});

const step = (claim: ReportClaim, agent: string, tokens = 0): ProgressEvent =>
  ({ ...base(), type: "AGENT_STEP", claim_id: claim.claim_id, agent, tokens }) as ProgressEvent;

const verdict = (claim: ReportClaim): ProgressEvent => ({
  ...base(),
  type: "VERDICT_READY",
  claim_id: claim.claim_id,
  status: claim.status,
  confidence: claim.confidence,
  cache_hit: claim.cache_hit,
  ungrounded: claim.ungrounded,
  suppressed: false,
});

interface World {
  report: AuditReport;
}

function setup(
  report: Partial<AuditReport> = {},
  configure: (fake: ReturnType<typeof installFakeApi>) => void = () => {},
) {
  seq = 0;
  const world: World = {
    report: { ...recorded, status: "RUNNING", summary: null, completed_at: null, claims: [], ...report },
  };
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  fake.on(`GET /api/v1/audits/${RUN}/report`, () => json(200, world.report));
  fake.on(`GET /api/v1/projects/${PROJECT.id}/files/source`, () =>
    json(200, { path: recorded.file_path, content: source, sha256: "0".repeat(64) }),
  );
  configure(fake);
  installFakeEventSource();
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[`/projects/${PROJECT.id}/audits/${RUN}`]}>
        <Routes>
          <Route path="/projects/:projectId/audits/:runId" element={<AuditRunPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { world, fake, user };
}

const thesis = () => screen.getByRole("region", { name: "Thesis" });
const telemetry = () => screen.getByRole("region", { name: "Telemetry" });
const drawerShown = () => screen.findByRole("region", { name: "Telemetry" });

beforeEach(() => localStorage.clear());

test("a running audit updates claim by claim without a reload", async () => {
  const { world, fake } = setup();
  await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
  const stream = FakeEventSource.latest();
  expect(stream.url).toBe(`/api/v1/audits/${RUN}/stream`);
  await drawerShown();

  // The extractor found two claims: both are pending in the viewer and the drawer.
  stream.emit(extracted(OKAFOR));
  stream.emit(extracted(LINDQVIST));
  expect(await within(telemetry()).findByText(/of 2 claims audited/)).toHaveTextContent("0 of 2 claims audited");
  expect(within(telemetry()).getByRole("status")).toHaveTextContent("Live");
  await waitFor(() => expect(thesis().querySelectorAll(".cg-pill.cg-pending")).toHaveLength(2));
  expect(within(telemetry()).getAllByText("Auditing")).toHaveLength(2);

  // The first claim goes through the workflow; the worker stores it, then says so.
  world.report = { ...world.report, claims: [OKAFOR] };
  stream.emit(step(OKAFOR, "cache_router"));
  stream.emit(step(OKAFOR, "evidence_retriever", 1200));
  stream.emit(step(OKAFOR, "evidence_sanitizer"));
  stream.emit(step(OKAFOR, "faithfulness_judge", 3400));
  stream.emit(step(OKAFOR, "quote_verifier"));
  stream.emit(step(OKAFOR, "cache_writer"));
  stream.emit(verdict(OKAFOR));

  await waitFor(() => expect(thesis().querySelector(".cg-pill.cg-supported")).not.toBeNull());
  expect(thesis().querySelectorAll(".cg-pill.cg-pending")).toHaveLength(1);
  expect(within(telemetry()).getByText(/of 2 claims audited/)).toHaveTextContent("1 of 2 claims audited");
  expect(within(telemetry()).getByText("4.6k")).toBeInTheDocument();
  const row = within(telemetry()).getByRole("button", { name: /L6 · okafor2019/ });
  expect(row).toHaveTextContent("Extractor→Cache router→Retriever(1.2k)→Sanitizer→Judge(3.4k)→Quote verifier→Cache writer");
  expect(within(row).getByText("Supported")).toBeInTheDocument();
  expect(screen.getByText("1 of 2")).toBeInTheDocument(); // the header's claim count
  const reportFetches = fake.calls.filter((call) => call.endsWith("/report")).length;
  expect(reportFetches).toBeGreaterThanOrEqual(2);

  // The second claim is served from the cache, and the run ends.
  world.report = {
    ...recorded,
    claims: [OKAFOR, LINDQVIST],
    summary: { ...recorded.summary!, claims_total: 2, cache_hits: 1, patches: 0 },
  };
  stream.emit(step(LINDQVIST, "cache_router"));
  stream.emit({ ...base(), type: "CACHE_HIT", claim_id: LINDQVIST.claim_id });
  stream.emit(verdict(LINDQVIST));
  stream.emit({ ...base(), type: "RUN_COMPLETED", claims_total: 2, cache_hits: 1 });

  await waitFor(() => expect(within(telemetry()).getByRole("status")).toHaveTextContent("Finished"));
  expect(stream.readyState).toBe(FakeEventSource.CLOSED);
  await waitFor(() => expect(thesis().querySelectorAll(".cg-pill.cg-pending")).toHaveLength(0));
  expect(within(telemetry()).getByText(/of 2 claims audited/)).toHaveTextContent("2 of 2 claims audited");
  expect(within(within(telemetry()).getByRole("button", { name: /L8 · lindqvist2021/ })).getByText("Cached")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByText("completed")).toBeInTheDocument()); // the header's run status
});

test("a claim's row in the drawer focuses it in every pane", async () => {
  const { world, user } = setup();
  await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
  const stream = FakeEventSource.latest();
  await drawerShown();
  world.report = { ...world.report, claims: [OKAFOR] };
  stream.emit(extracted(OKAFOR));
  stream.emit(verdict(OKAFOR));
  const row = await within(telemetry()).findByRole("button", { name: /L6 · okafor2019/ });
  await waitFor(() => expect(row).not.toHaveAttribute("aria-disabled"));
  await waitFor(() => expect(screen.getByRole("combobox", { name: "Go to claim" })).toHaveTextContent("L6 · okafor2019"));

  await user.click(row);

  const evidence = screen.getByRole("region", { name: "Evidence" });
  expect(await within(evidence).findByText(/Citation auditing dates back/)).toBeInTheDocument();
  expect(row).toHaveAttribute("aria-current", "true");
});

test("a finished run is replayed and links its trace", async () => {
  setup({ ...recorded, trace_url: "https://cloud.langfuse.com/project/p/traces/abc" });
  await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
  const stream = FakeEventSource.latest();
  stream.emit(extracted(OKAFOR));
  stream.emit(verdict(OKAFOR));
  stream.emit({ ...base(), type: "RUN_COMPLETED", claims_total: 1, cache_hits: 0 });

  await waitFor(() => expect(within(telemetry()).getByRole("status")).toHaveTextContent("Finished"));
  // A finished run opens with the drawer closed.
  expect(within(telemetry()).getByRole("button", { name: "Telemetry" })).toHaveAttribute("aria-expanded", "false");
  expect(within(telemetry()).getByRole("link", { name: "Open the trace in LangFuse" })).toHaveAttribute(
    "href",
    "https://cloud.langfuse.com/project/p/traces/abc",
  );
});

test("a refused stream is reopened after the last event it delivered", async () => {
  const { fake } = setup();
  await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
  const first = FakeEventSource.latest();
  first.emit(extracted(OKAFOR));
  first.emit(extracted(LINDQVIST));

  // An expired access token: the API refuses the reconnect, the run is still going.
  first.refuse();

  await waitFor(() => expect(FakeEventSource.instances).toHaveLength(2), { timeout: 3000 });
  expect(FakeEventSource.latest().url).toBe(`/api/v1/audits/${RUN}/stream?after=1`);
  expect(fake.calls).toContain("GET /api/v1/auth/me");
  // A replayed event it already has is dropped.
  FakeEventSource.latest().emit({ ...extracted(LINDQVIST), seq: 1 });
  FakeEventSource.latest().emit({ ...base(), seq: 2, type: "RUN_FAILED", error: "ValueError: boom" });
  await waitFor(() => expect(within(telemetry()).getByRole("status")).toHaveTextContent("Failed"));
  expect(within(telemetry()).getAllByText(/L\d+ · /)).toHaveLength(2);
  expect(within(telemetry()).getAllByText("Not audited")).toHaveLength(2);
});

test("a run whose stream is refused after it ended is not reopened", async () => {
  const { world } = setup();
  await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
  world.report = { ...recorded };
  // 204: the run ended and the client already has every event.
  FakeEventSource.latest().refuse();

  await waitFor(() => expect(within(telemetry()).getByRole("status")).toHaveTextContent("Finished"));
  await new Promise((resolve) => setTimeout(resolve, 700));
  expect(FakeEventSource.instances).toHaveLength(1);
});

test("a missing chapter source still shows the claims", async () => {
  setup({ ...recorded }, (fake) =>
    fake.on(`GET /api/v1/projects/${PROJECT.id}/files/source`, () =>
      problem(503, "projects_unavailable", "The API is not configured to read thesis files."),
    ),
  );
  expect(
    await screen.findByText(/The chapter's text is not available: The API is not configured/),
  ).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "Go to claim" })).toHaveTextContent("L44 · dubois2023");
});

test("another user's run looks missing", async () => {
  setup({}, (fake) =>
    fake.on(`GET /api/v1/audits/${RUN}/report`, () => problem(404, "audit_not_found", "No such audit.")),
  );
  expect(await screen.findByRole("heading", { name: "Audit not found" })).toBeInTheDocument();
  expect(FakeEventSource.instances).toHaveLength(0);
});

test("a queued run without an audit worker says it waits for one", async () => {
  setup({ status: "QUEUED", started_at: null }, (fake) => {
    fake.workers = { ingest: { running: true }, audit: { running: false } };
  });
  expect(await screen.findByTestId("waiting-for-audit-worker")).toHaveTextContent(
    "No audit worker is running: this audit starts as soon as one does.",
  );
});
