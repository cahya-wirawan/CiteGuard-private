import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AuditReport, ReportPatch, ReviewState } from "@/audit/report";
import {
  auditReportKey,
  findPatch,
  rememberedAfter,
  usePatchReview,
  withPatch,
} from "@/audit/review";
import { Workbench } from "@/audit/Workbench";
import { App, createQueryClient } from "@/App";
import { request } from "@/lib/api";
import { RECORDED_REVIEWS_KEY } from "@/pages/RecordedWorkbenchPage";
import { installFakeApi, json, problem } from "@/test/fakeApi";
import fixture from "@/test/fixtures/audit-report.json";
import source from "@/test/fixtures/related-work.tex?raw";

const recorded = fixture as AuditReport;
const RUN = recorded.run_id;
const claimOf = (citeKey: string) => recorded.claims.find((c) => c.cite_key === citeKey && c.patch)!;
const MARSH = claimOf("marsh2022"); // a diff
const DUBOIS = claimOf("dubois2023"); // citation-only, a remembered exception

/** The backend's state: the report and PATCH /patches/{id}, as the real API answers. */
function installServer() {
  const api = installFakeApi({ session: "valid" });
  const server = { report: structuredClone(recorded), patches: [] as unknown[] };
  api.on(`GET /api/v1/audits/${RUN}/report`, () => json(200, server.report));
  for (const claim of recorded.claims) {
    if (!claim.patch) continue;
    const patchId = claim.patch.patch_id;
    api.on(`PATCH /api/v1/patches/${patchId}`, (body) => {
      server.patches.push(body);
      const { review_state: state, remember } = body as {
        review_state: ReviewState;
        remember?: boolean;
      };
      server.report = withPatch(server.report, patchId, (p) => ({
        ...p,
        review_state: state,
        reviewed_at: state === "PENDING" ? null : "2026-12-03T10:00:00Z",
        remembered: state === "DISMISSED" ? (remember ?? p.remembered) : false,
      }));
      return json(200, findPatch(server.report, patchId));
    });
  }
  return { api, server };
}

function LiveWorkbench({ selected }: { selected: string }) {
  const { data } = useQuery({
    queryKey: auditReportKey(RUN),
    queryFn: () => request<AuditReport>(`/audits/${RUN}/report`),
  });
  const review = usePatchReview(RUN);
  if (!data) return <p>Loading…</p>;
  return (
    <Workbench
      report={data}
      source={source}
      selectedClaimId={selected}
      onSelect={() => {}}
      review={review}
    />
  );
}

/** A page load: a new query client, so the report comes from the server again. */
async function load(selected: string) {
  const page = render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <LiveWorkbench selected={selected} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await screen.findByRole("region", { name: "Revision" });
  return page;
}

const revision = () => screen.getByRole("region", { name: "Revision" });
const reviewStatus = () =>
  within(within(revision()).getByRole("region", { name: "Suggested revision" })).getByRole(
    "status",
  );

describe("reviewing a patch", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("accepting shows at once, persists, and survives a reload", async () => {
    const user = userEvent.setup();
    const { api, server } = installServer();
    let answer!: (response: Response) => void;
    const original = `PATCH /api/v1/patches/${MARSH.patch!.patch_id}`;
    api.on(original, (body) => {
      server.patches.push(body);
      server.report = withPatch(server.report, MARSH.patch!.patch_id, (p) => ({
        ...p,
        review_state: "ACCEPTED",
        reviewed_at: "2026-12-03T10:00:00Z",
      }));
      // The API answers only when the test says so: the decision shows before.
      return new Promise<Response>((resolve) => {
        answer = resolve;
      });
    });
    const page = await load(MARSH.claim_id);
    expect(await within(revision()).findByText("Pending review")).toBeInTheDocument();

    await user.click(within(revision()).getByRole("button", { name: "Accept" }));

    expect(reviewStatus()).toHaveTextContent("Accepted");
    expect(within(revision()).getByRole("button", { name: "Undo" })).toBeDisabled();
    expect(server.patches).toEqual([{ review_state: "ACCEPTED" }]);
    answer(json(200, findPatch(server.report, MARSH.patch!.patch_id)));
    await waitFor(() =>
      expect(within(revision()).getByRole("button", { name: "Undo" })).toBeEnabled(),
    );
    expect(within(revision()).getByText(/git apply/)).toBeInTheDocument();

    page.unmount();
    await load(MARSH.claim_id);
    await waitFor(() => expect(reviewStatus()).toHaveTextContent("Accepted"));
    expect(api.calls.filter((c) => c.endsWith("/report"))).toHaveLength(2);
  });

  it("Undo of a remembered dismissal forgets it; dismissing again persists", async () => {
    const user = userEvent.setup();
    const { server } = installServer();
    const page = await load(DUBOIS.claim_id);
    // Dismissed by a remembered exception when the run audited it.
    await waitFor(() => expect(reviewStatus()).toHaveTextContent("Dismissed"));
    expect(within(revision()).getByRole("button", { name: "Forget this exception" })).toBeEnabled();

    await user.click(within(revision()).getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(reviewStatus()).toHaveTextContent("Pending review"));
    expect(findPatch(server.report, DUBOIS.patch!.patch_id)?.remembered).toBe(false);
    expect(within(revision()).getByRole("button", { name: "Remember this exception" })).toBeEnabled();
    await user.click(within(revision()).getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(reviewStatus()).toHaveTextContent("Dismissed"));

    page.unmount();
    await load(DUBOIS.claim_id);
    await waitFor(() => expect(reviewStatus()).toHaveTextContent("Dismissed"));
    expect(within(revision()).getByText("This suggestion is dismissed for this run.")).toBeInTheDocument();
    expect(server.patches).toEqual([{ review_state: "PENDING" }, { review_state: "DISMISSED" }]);
  });

  it("Remember this exception dismisses and remembers; Forget forgets", async () => {
    const user = userEvent.setup();
    const { server } = installServer();
    const page = await load(MARSH.claim_id);
    await user.click(
      await within(revision()).findByRole("button", { name: "Remember this exception" }),
    );
    // Shown at once, before the answer.
    expect(reviewStatus()).toHaveTextContent("Dismissed");
    expect(within(revision()).getByText("Dismissed and remembered as an exception.")).toBeInTheDocument();
    await waitFor(() =>
      expect(within(revision()).getByRole("button", { name: "Forget this exception" })).toBeEnabled(),
    );
    expect(server.patches).toEqual([{ review_state: "DISMISSED", remember: true }]);

    page.unmount();
    await load(MARSH.claim_id);
    await user.click(
      await within(revision()).findByRole("button", { name: "Forget this exception" }),
    );
    await waitFor(() =>
      expect(within(revision()).getByRole("button", { name: "Remember this exception" })).toBeEnabled(),
    );
    expect(reviewStatus()).toHaveTextContent("Dismissed");
    expect(server.patches.at(-1)).toEqual({ review_state: "DISMISSED", remember: false });
    expect(findPatch(server.report, MARSH.patch!.patch_id)?.remembered).toBe(false);
  });

  it("rememberedAfter mirrors the API", () => {
    expect(rememberedAfter(false, "DISMISSED", true)).toBe(true);
    expect(rememberedAfter(true, "DISMISSED")).toBe(true);
    expect(rememberedAfter(true, "DISMISSED", false)).toBe(false);
    expect(rememberedAfter(true, "PENDING")).toBe(false);
    expect(rememberedAfter(true, "ACCEPTED")).toBe(false);
  });

  it("a refused decision is rolled back and explained", async () => {
    const user = userEvent.setup();
    const { api, server } = installServer();
    api.on(`PATCH /api/v1/patches/${MARSH.patch!.patch_id}`, () =>
      problem(404, "patch_not_found", "No such patch."),
    );
    await load(MARSH.claim_id);
    await user.click(await within(revision()).findByRole("button", { name: "Accept" }));

    expect(await within(revision()).findByRole("alert")).toHaveTextContent(
      "The decision was not saved: No such patch.",
    );
    expect(reviewStatus()).toHaveTextContent("Pending review");
    expect(within(revision()).getByRole("button", { name: "Accept" })).toBeEnabled();
    expect(findPatch(server.report, MARSH.patch!.patch_id)?.review_state).toBe("PENDING");
  });

  it("downloads the diff as a .patch file named after the chapter and lines", async () => {
    const user = userEvent.setup();
    installServer();
    // jsdom has no object URLs and its Blob has no text().
    const blobs: Blob[] = [];
    URL.createObjectURL = vi.fn((blob: Blob) => {
      blobs.push(blob);
      return "blob:patch";
    });
    URL.revokeObjectURL = vi.fn();
    const read = (blob: Blob) =>
      new Promise<string>((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.readAsText(blob);
      });
    const clicks: HTMLAnchorElement[] = [];
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        clicks.push(this);
      });
    await load(MARSH.claim_id);
    await user.click(await within(revision()).findByRole("button", { name: "Download .patch" }));

    expect(clicks.map((a) => a.download)).toEqual(["related-work-L15.patch"]);
    expect(blobs).toHaveLength(1);
    expect(await read(blobs[0]!)).toBe(MARSH.patch!.unified_diff);
    click.mockRestore();
    // @ts-expect-error -- jsdom has neither; remove the stand-ins again
    delete URL.createObjectURL;
    // @ts-expect-error -- as above
    delete URL.revokeObjectURL;
  });
});

describe("the recorded workbench keeps decisions in this browser", () => {
  beforeEach(() => localStorage.removeItem(RECORDED_REVIEWS_KEY));

  it("an accepted patch is still accepted after a reload", async () => {
    const user = userEvent.setup();
    const open = () =>
      render(
        <MemoryRouter initialEntries={[`/dev/workbench?claim=${MARSH.claim_id}`]}>
          <App queryClient={createQueryClient()} />
        </MemoryRouter>,
      );
    const page = open();
    await user.click(await within(await screen.findByRole("region", { name: "Revision" })).findByRole("button", { name: "Accept" }));
    await waitFor(() => expect(reviewStatus()).toHaveTextContent("Accepted"));
    const stored = JSON.parse(localStorage.getItem(RECORDED_REVIEWS_KEY)!) as Record<
      string,
      Pick<ReportPatch, "review_state">
    >;
    expect(stored[MARSH.patch!.patch_id]?.review_state).toBe("ACCEPTED");

    page.unmount();
    open();
    await waitFor(() => expect(reviewStatus()).toHaveTextContent("Accepted"));
  });
});
