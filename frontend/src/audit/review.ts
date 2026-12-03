/* Reviewing suggested patches (TDD §7.1 PATCH /patches/{id}, §9.3).

   The report is server state under `auditReportKey(runId)`. A decision is shown at
   once (optimistic update) and rolled back for that one patch if the API refuses
   it; the API's answer, the patch as stored, then replaces the guess. Accepting
   only records the decision: CiteGuard never changes the thesis, the author
   applies the diff. */

import { type QueryClient, useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import type { AuditReport, ReportPatch, ReviewState } from "@/audit/report";
import { api, describeError } from "@/lib/api";

export const auditReportKey = (runId: string) => ["audit-report", runId] as const;

/** What the patch panel needs to offer Accept, Dismiss and Undo. */
export interface PatchReviewControl {
  submit: (patchId: string, reviewState: ReviewState) => void;
  /** The patch whose decision is being saved, if any. */
  pendingPatchId: string | null;
  /** The last refused decision, shown next to that patch until the next try. */
  error: { patchId: string; message: string } | null;
}

/** The report with one patch replaced (or changed by `update`). */
export function withPatch(
  report: AuditReport,
  patchId: string,
  update: (patch: ReportPatch) => ReportPatch,
): AuditReport {
  return {
    ...report,
    claims: report.claims.map((claim) =>
      claim.patch?.patch_id === patchId ? { ...claim, patch: update(claim.patch) } : claim,
    ),
  };
}

export function findPatch(report: AuditReport | undefined, patchId: string): ReportPatch | null {
  return report?.claims.find((claim) => claim.patch?.patch_id === patchId)?.patch ?? null;
}

function setPatch(client: QueryClient, runId: string, patchId: string, patch: ReportPatch) {
  client.setQueryData<AuditReport>(auditReportKey(runId), (report) =>
    report ? withPatch(report, patchId, () => patch) : report,
  );
}

interface Variables {
  patchId: string;
  reviewState: ReviewState;
}

export function usePatchReview(
  runId: string,
  send: (patchId: string, reviewState: ReviewState) => Promise<ReportPatch> = api.reviewPatch,
): PatchReviewControl {
  const client = useQueryClient();
  const [error, setError] = useState<PatchReviewControl["error"]>(null);
  const mutation = useMutation({
    mutationFn: ({ patchId, reviewState }: Variables) => send(patchId, reviewState),
    onMutate: async ({ patchId, reviewState }) => {
      setError(null);
      await client.cancelQueries({ queryKey: auditReportKey(runId) });
      const previous = findPatch(client.getQueryData(auditReportKey(runId)), patchId);
      if (previous) {
        setPatch(client, runId, patchId, {
          ...previous,
          review_state: reviewState,
          reviewed_at: reviewState === "PENDING" ? null : new Date().toISOString(),
        });
      }
      return { previous };
    },
    onError: (failure, { patchId }, context) => {
      // Only this patch goes back: a decision on another patch may be in flight.
      if (context?.previous) setPatch(client, runId, patchId, context.previous);
      setError({ patchId, message: describeError(failure) });
    },
    onSuccess: (stored, { patchId }) => setPatch(client, runId, patchId, stored),
  });
  return {
    submit: (patchId, reviewState) => mutation.mutate({ patchId, reviewState }),
    pendingPatchId: mutation.isPending ? mutation.variables.patchId : null,
    error,
  };
}
