/* The workbench over the recorded audit report (src/test/fixtures), for working
   on the interface without a backend. It is routed at /dev/workbench in the
   development server only, so the fixture never reaches a production build. The
   live workbench, on a run started from the browser, follows with the live API
   (W3-03).

   The report goes through React Query like a live one, and patch decisions use
   the same `usePatchReview` hook; instead of PATCH /patches/{id} they are kept in
   this browser's localStorage, so a reload shows them as the API would,
   "Remember this exception" included (only the patch's `remembered` flag: there
   is no next audit over recorded data). The knowledge-graph mini-view reads the
   lineage recorded with the report (`claim-lineage.json`). */

import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";
import { useSearchParams } from "react-router";

import type { AuditReport, ReportPatch, ReviewState } from "@/audit/report";
import {
  auditReportKey,
  findPatch,
  rememberedAfter,
  usePatchReview,
  withPatch,
} from "@/audit/review";
import type { ClaimLineage } from "@/audit/graph";
import { Workbench } from "@/audit/Workbench";
import recorded from "@/test/fixtures/audit-report.json";
import lineages from "@/test/fixtures/claim-lineage.json";
import source from "@/test/fixtures/related-work.tex?raw";

const fixture = recorded as AuditReport;
const recordedLineages = lineages as Record<string, ClaimLineage>;

/** The recorded knowledge graph around each claim (W3-08), as the API answers it. */
export async function recordedLineage(claimId: string): Promise<ClaimLineage> {
  const lineage = recordedLineages[claimId];
  if (!lineage) throw new Error("No recorded lineage for this claim.");
  return lineage;
}
export const RECORDED_REVIEWS_KEY = "citeguard.recorded-reviews";

type Decisions = Record<string, Pick<ReportPatch, "review_state" | "reviewed_at" | "remembered">>;

function readDecisions(): Decisions {
  try {
    return JSON.parse(localStorage.getItem(RECORDED_REVIEWS_KEY) ?? "{}") as Decisions;
  } catch {
    return {};
  }
}

function recordedReport(): AuditReport {
  const decisions = readDecisions();
  return Object.entries(decisions).reduce(
    (report, [patchId, decision]) => withPatch(report, patchId, (p) => ({ ...p, ...decision })),
    fixture,
  );
}

async function reviewRecorded(
  patchId: string,
  reviewState: ReviewState,
  remember?: boolean,
): Promise<ReportPatch> {
  const patch = findPatch(recordedReport(), patchId);
  if (!patch) throw new Error("No such patch in the recorded report.");
  const decision = {
    review_state: reviewState,
    reviewed_at: reviewState === "PENDING" ? null : new Date().toISOString(),
    remembered: rememberedAfter(patch.remembered, reviewState, remember),
  };
  localStorage.setItem(
    RECORDED_REVIEWS_KEY,
    JSON.stringify({ ...readDecisions(), [patchId]: decision }),
  );
  return { ...patch, ...decision };
}

export default function RecordedWorkbenchPage() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("claim");
  const onSelect = useCallback(
    (claimId: string | null) =>
      setParams(claimId ? { claim: claimId } : {}, { replace: true }),
    [setParams],
  );
  const { data: report } = useQuery({
    queryKey: auditReportKey(fixture.run_id),
    queryFn: async () => recordedReport(),
    staleTime: Infinity,
  });
  const review = usePatchReview(fixture.run_id, reviewRecorded);
  if (!report) return null;
  return (
    <Workbench
      report={report}
      source={source}
      selectedClaimId={selected}
      onSelect={onSelect}
      review={review}
      loadLineage={recordedLineage}
      badge={
        <span className="rounded-full border border-dashed px-2 py-0.5 text-xs text-muted-foreground">
          Recorded data
        </span>
      }
    />
  );
}
