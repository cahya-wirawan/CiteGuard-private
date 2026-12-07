/* The first steps in a project (W4-09): add a chapter, add the papers it cites,
   audit it, review the result. Each step is ticked from the project's own data, the
   same queries the pages use, so the list cannot drift from what the author sees;
   nothing about the list is stored on the server. It disappears once the latest
   finished audit has no patch left to review, or when the author hides it (kept
   per project in this browser). */

import { useQuery } from "@tanstack/react-query";
import { Circle, CircleCheck, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";

import { auditReportKey } from "@/audit/review";
import { useAudits, useProjectFiles } from "@/audit/runs";
import { focusTarget } from "@/components/AppShell";
import { Button } from "@/components/ui/button";
import { usePapers } from "@/corpus/queries";
import { api } from "@/lib/api";

/** The "Audit a chapter" card on the project page, which a step moves focus to. */
export const AUDIT_FORM_ID = "audit-a-chapter";

const CHAPTER = /\.(tex|md)$/i;

const hiddenKey = (projectId: string) => `citeguard:getting-started-hidden:${projectId}`;

function readHidden(projectId: string): boolean {
  try {
    return localStorage.getItem(hiddenKey(projectId)) === "1";
  } catch {
    return false;
  }
}

interface Step {
  title: string;
  text: string;
  done: boolean;
  action?: { label: string; to?: string; focus?: string };
}

export function GettingStarted({ projectId }: { projectId: string }) {
  const [hidden, setHidden] = useState(() => readHidden(projectId));
  const files = useProjectFiles(projectId);
  const papers = usePapers(projectId);
  const audits = useAudits(projectId);
  const finished = audits.data?.find((run) => run.status === "COMPLETED");
  const report = useQuery({
    queryKey: auditReportKey(finished?.id ?? ""),
    queryFn: () => api.auditReport(finished!.id),
    enabled: !hidden && finished !== undefined,
  });

  if (hidden || papers.isPending || audits.isPending || files.isPending) return null;
  if (finished && report.isPending) return null;

  const hasChapter = (files.data?.items ?? []).some((file) => CHAPTER.test(file.path));
  const hasPapers = (papers.data?.length ?? 0) > 0;
  const hasAudit = (audits.data?.length ?? 0) > 0;
  const toReview =
    report.data?.claims.filter((claim) => claim.patch?.review_state === "PENDING").length ?? 0;
  const reviewed = finished !== undefined && report.isSuccess && toReview === 0;
  if (reviewed) return null;

  const steps: Step[] = [
    {
      title: "Add a chapter",
      text: "Under Audit a chapter, choose Upload or paste a chapter and add its LaTeX, with its .bib file so that the cited papers can be found.",
      done: hasChapter,
      action: { label: "Go to Audit a chapter", focus: AUDIT_FORM_ID },
    },
    {
      title: "Add the papers it cites",
      text: "On the corpus page, list the papers the chapter cites and add them, or upload their PDFs. Each one is ready to search after about a minute.",
      done: hasPapers,
      action: { label: "Open the corpus", to: `/projects/${projectId}/corpus` },
    },
    {
      title: "Audit the chapter",
      text: "Choose the chapter under Audit a chapter and start the audit. The workbench opens and fills in claim by claim.",
      done: hasAudit,
      action: { label: "Go to Audit a chapter", focus: AUDIT_FORM_ID },
    },
    {
      title: "Review the result",
      text:
        toReview > 0
          ? `Read each verdict and its quote, and accept or dismiss the ${toReview === 1 ? "patch" : `${toReview} patches`} the audit suggests.`
          : "Read each verdict and its quote, and accept or dismiss the patches the audit suggests.",
      done: false,
      action: finished
        ? { label: "Open the audit", to: `/projects/${projectId}/audits/${finished.id}` }
        : undefined,
    },
  ];
  const current = steps.findIndex((step) => !step.done);

  const hide = () => {
    try {
      localStorage.setItem(hiddenKey(projectId), "1");
    } catch {
      // Without storage the list is hidden until the page is opened again.
    }
    setHidden(true);
  };

  return (
    <section aria-labelledby="getting-started-heading" className="rounded-xl border bg-card px-5 py-5">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 id="getting-started-heading" className="font-medium">
            Getting started
          </h2>
          <p className="mt-1 text-sm text-muted-foreground">
            {steps.filter((step) => step.done).length} of {steps.length} steps done
          </p>
        </div>
        <Button variant="ghost" size="sm" onClick={hide}>
          <X aria-hidden />
          Hide these steps
        </Button>
      </div>
      <ol className="mt-4 grid gap-1">
        {steps.map((step, index) => {
          const isCurrent = index === current;
          const Icon = step.done ? CircleCheck : Circle;
          return (
            <li
              key={step.title}
              aria-current={isCurrent ? "step" : undefined}
              className={`grid grid-cols-[1.25rem_minmax(0,1fr)] gap-x-3 rounded-lg px-3 py-3 ${isCurrent ? "bg-muted" : ""}`}
            >
              <Icon
                className={`mt-0.5 size-5 ${step.done ? "text-status-supported" : "text-muted-foreground"}`}
                aria-hidden
              />
              <div className="min-w-0">
                <p className={`font-medium ${step.done ? "text-muted-foreground" : ""}`}>
                  {step.title}
                  {step.done && <span className="sr-only"> (done)</span>}
                </p>
                {!step.done && (
                  <>
                    <p className="mt-1 text-sm text-muted-foreground">{step.text}</p>
                    {isCurrent && step.action && <StepAction {...step.action} />}
                  </>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function StepAction({ label, to, focus }: { label: string; to?: string; focus?: string }) {
  if (to) {
    return (
      <Button asChild size="sm" className="mt-3">
        <Link to={to}>{label}</Link>
      </Button>
    );
  }
  return (
    <Button size="sm" className="mt-3" onClick={() => focus && focusTarget(focus)}>
      {label}
    </Button>
  );
}
