/* The live audit workbench, /projects/:projectId/audits/:runId (TDD §9.3, W3-03).

   The report (GET /audits/{run}/report) and the chapter's text (GET
   /projects/{id}/files/source) fill the three panes; the run's progress stream
   (GET /audits/{run}/stream, src/audit/live.ts) moves them on claim by claim
   without a reload: a claim the extractor found shows a pending pill until its
   verdict arrives, and the report is fetched again after each verdict and patch.
   The telemetry drawer shows the stream itself. The selected claim is in the
   URL (`?claim=`), as in the recorded workbench. */

import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useCallback, useMemo } from "react";
import { Link, useParams, useSearchParams } from "react-router";

import { useAuditStream } from "@/audit/live";
import { auditReportKey, usePatchReview } from "@/audit/review";
import { pendingClaims, summarize } from "@/audit/telemetry";
import { TelemetryDrawer } from "@/audit/TelemetryDrawer";
import { Workbench } from "@/audit/Workbench";
import { AppShell, PageTitle } from "@/components/AppShell";
import { ErrorState, isNotFound, LoadingState, NotFoundState } from "@/components/states";
import { api, ApiError, describeError } from "@/lib/api";
import { useWaitingForWorker } from "@/lib/workers";

export const fileSourceKey = (projectId: string, path: string) =>
  ["file-source", projectId, path] as const;

export default function AuditRunPage() {
  const { projectId = "", runId = "" } = useParams();
  // A new run starts with a fresh stream and selection.
  return <AuditRun key={runId} projectId={projectId} runId={runId} />;
}

function AuditRun({ projectId, runId }: { projectId: string; runId: string }) {
  const [params, setParams] = useSearchParams();
  const selected = params.get("claim");
  const onSelect = useCallback(
    (claimId: string | null) => setParams(claimId ? { claim: claimId } : {}, { replace: true }),
    [setParams],
  );

  const report = useQuery({
    queryKey: auditReportKey(runId),
    queryFn: () => api.auditReport(runId),
  });
  const filePath = report.data?.file_path;
  const source = useQuery({
    queryKey: fileSourceKey(projectId, filePath ?? ""),
    queryFn: () => api.fileSource(projectId, filePath ?? ""),
    enabled: filePath !== undefined,
    staleTime: Infinity,
    // An answer from the API (no such file, files not readable) will not change.
    retry: (failures, error) => !(error instanceof ApiError) && failures < 2,
  });
  const stream = useAuditStream(runId, { enabled: report.isSuccess });
  const waiting = useWaitingForWorker(
    "audit",
    report.data?.status === "QUEUED" || report.data?.status === "RUNNING",
  );
  const review = usePatchReview(runId);
  const loadLineage = useCallback((claimId: string) => api.claimLineage(runId, claimId), [runId]);

  const progress = useMemo(() => summarize(stream.events), [stream.events]);
  const claims = report.data?.claims;
  const pending = useMemo(
    () => pendingClaims(progress, new Set((claims ?? []).map((claim) => claim.claim_id))),
    [progress, claims],
  );

  if (report.isPending) {
    return (
      <>
        <PageTitle title="Audit" />
        <LoadingState label="Loading the audit…" className="p-6" />
      </>
    );
  }
  if (report.isError) {
    const missing = isNotFound(report.error);
    return (
      <AppShell title={missing ? "Audit not found" : "Audit"}>
        <BackToProject projectId={projectId} />
        {missing ? (
          <NotFoundState title="Audit not found" />
        ) : (
          <ErrorState error={report.error} onRetry={() => void report.refetch()} className="mt-6" />
        )}
      </AppShell>
    );
  }
  if (source.isPending && filePath !== undefined) {
    return (
      <>
        <PageTitle title="Audit" />
        <LoadingState label="Loading the chapter…" className="p-6" />
      </>
    );
  }

  return (
    <Workbench
      report={report.data}
      source={source.data?.content ?? ""}
      selectedClaimId={selected}
      onSelect={onSelect}
      review={review}
      loadLineage={loadLineage}
      pending={pending}
      badge={
        <>
          <Link
            to={`/projects/${projectId}`}
            className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="size-3" aria-hidden />
            Project
          </Link>
          {waiting && (
            <span role="status" className="text-xs text-status-partial" data-testid="waiting-for-audit-worker">
              No audit worker is running: this audit starts as soon as one does.
            </span>
          )}
          {source.isError && (
            <span role="alert" className="text-xs text-status-partial">
              The chapter's text is not available: {describeError(source.error)}
            </span>
          )}
        </>
      }
      footer={
        <TelemetryDrawer
          progress={progress}
          state={stream.state}
          traceUrl={report.data.trace_url}
          selectedClaimId={selected}
          onSelect={onSelect}
          onRetry={stream.retry}
          defaultOpen={report.data.status === "QUEUED" || report.data.status === "RUNNING"}
        />
      }
    />
  );
}

function BackToProject({ projectId }: { projectId: string }) {
  return (
    <Link
      to={`/projects/${projectId}`}
      className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="size-4" aria-hidden />
      Back to the project
    </Link>
  );
}
