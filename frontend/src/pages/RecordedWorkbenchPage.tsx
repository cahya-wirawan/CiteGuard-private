/* The workbench over the recorded audit report (src/test/fixtures), for working
   on the interface without a backend. It is routed at /dev/workbench in the
   development server only, so the fixture never reaches a production build. The
   live workbench, on a run started from the browser, follows with the live API. */

import { useCallback } from "react";
import { useSearchParams } from "react-router";

import type { AuditReport } from "@/audit/report";
import { Workbench } from "@/audit/Workbench";
import recorded from "@/test/fixtures/audit-report.json";
import source from "@/test/fixtures/related-work.tex?raw";

const report = recorded as AuditReport;

export default function RecordedWorkbenchPage() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("claim");
  const onSelect = useCallback(
    (claimId: string | null) =>
      setParams(claimId ? { claim: claimId } : {}, { replace: true }),
    [setParams],
  );
  return (
    <Workbench
      report={report}
      source={source}
      selectedClaimId={selected}
      onSelect={onSelect}
      badge={
        <span className="rounded-full border border-dashed px-2 py-0.5 text-xs text-muted-foreground">
          Recorded data
        </span>
      }
    />
  );
}
