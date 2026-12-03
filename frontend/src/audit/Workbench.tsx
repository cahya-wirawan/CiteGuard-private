/* The three-pane audit workbench (TDD §9.3): thesis viewer 40%, evidence
   inspector 35%, revision and memory panel 25%. One selected claim drives all
   three panes; the page that renders the workbench owns the selection, so it can
   keep it in the URL. */

import { Zap } from "lucide-react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import { groupClaims, locateGroups, VARIANT_LABEL, variantOf } from "@/audit/claims";
import { EvidenceInspector } from "@/audit/EvidenceInspector";
import type { LoadLineage } from "@/audit/LineageView";
import { PatchPanel } from "@/audit/PatchPanel";
import type { AuditReport } from "@/audit/report";
import type { PatchReviewControl } from "@/audit/review";
import { type PendingClaim, ThesisViewer } from "@/audit/ThesisViewer";
import { PageTitle, SkipLink } from "@/components/AppShell";
import { ThemeToggle } from "@/components/ThemeToggle";

export interface WorkbenchProps {
  report: AuditReport;
  /** The audited chapter; claim lines are 1-based lines of this text. */
  source: string;
  selectedClaimId: string | null;
  onSelect: (claimId: string | null) => void;
  /** Shown next to the file name, such as a note that the data is recorded. */
  badge?: ReactNode;
  /** Accepting and dismissing patches (`usePatchReview`); read-only without it. */
  review?: PatchReviewControl;
  /** A claim's knowledge-graph lineage (`api.claimLineage`); no mini-view without it. */
  loadLineage?: LoadLineage;
  /** Claims of a live run still being audited (W3-03), shown with pending pills. */
  pending?: PendingClaim[];
  /** Below the panes, such as the live run's telemetry drawer. */
  footer?: ReactNode;
}

const NO_PENDING: PendingClaim[] = [];

/** How often a live run's progress is announced to screen readers, at most. */
const PROGRESS_ANNOUNCE_MS = 10_000;

const PANES = [
  { id: "pane-thesis", label: "Skip to the thesis" },
  { id: "pane-evidence", label: "Skip to the evidence" },
  { id: "pane-revision", label: "Skip to the revision" },
] as const;

/** The value, updated at most every `ms` milliseconds unless `now` is set (a
 * finished run is announced at once). Keeps a polite live region from reading
 * every claim of a fast run. */
function useThrottled(value: string, ms: number, now: boolean): string {
  const [shown, setShown] = useState(value);
  const last = useRef(0);
  useEffect(() => {
    if (value === shown) return;
    const wait = now ? 0 : Math.max(0, last.current + ms - Date.now());
    const timer = setTimeout(() => {
      last.current = Date.now();
      setShown(value);
    }, wait);
    return () => clearTimeout(timer);
  }, [value, shown, ms, now]);
  return shown;
}

export function Workbench({
  report,
  source,
  selectedClaimId,
  onSelect,
  badge,
  review,
  loadLineage,
  pending = NO_PENDING,
  footer,
}: WorkbenchProps) {
  const groups = useMemo(() => groupClaims(report.claims), [report.claims]);
  const located = useMemo(() => locateGroups(source, groups), [source, groups]);
  const claim = report.claims.find((c) => c.claim_id === selectedClaimId) ?? null;
  const group = claim ? (groups.find((g) => g.claims.includes(claim)) ?? null) : null;

  // j / k step through the claims in document order and Escape clears the
  // selection, unless the reader is typing somewhere. The page may apply a
  // selection later (a URL change is a transition), so a repeated key steps on
  // from the last key's claim rather than from the rendered one.
  const current = useRef(selectedClaimId);
  current.current = selectedClaimId;
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, [contenteditable='true']")) return;
      const claims = report.claims;
      if (claims.length === 0) return;
      const index = claims.findIndex((c) => c.claim_id === current.current);
      let next: string | null;
      if (event.key === "j") {
        next = claims[index < 0 ? 0 : (index + 1) % claims.length]!.claim_id;
      } else if (event.key === "k") {
        next = claims[index <= 0 ? claims.length - 1 : index - 1]!.claim_id;
      } else if (event.key === "Escape" && current.current) {
        next = null;
      } else {
        return;
      }
      event.preventDefault();
      current.current = next;
      onSelect(next);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [report.claims, onSelect]);

  // What a screen reader hears, politely: the claim the panes now show, and a
  // live run's progress at most every ten seconds (at once when it ends).
  const position = claim ? report.claims.indexOf(claim) + 1 : 0;
  const selection = claim
    ? `Claim ${position} of ${report.claims.length}, line ${claim.line_start}, ${claim.cite_key}: ${VARIANT_LABEL[variantOf(claim)]}.`
    : "";
  const live = pending.length > 0 || report.status === "QUEUED" || report.status === "RUNNING";
  const finished = report.status === "COMPLETED" || report.status === "FAILED";
  const progressText = live
    ? `${report.claims.length} of ${report.claims.length + pending.length} claims audited.`
    : finished && report.status === "FAILED"
      ? "The audit failed."
      : finished
        ? `The audit is finished: ${report.claims.length} claims.`
        : "";
  const progress = useThrottled(progressText, PROGRESS_ANNOUNCE_MS, finished);

  const summary = report.summary;
  return (
    <div className="flex h-svh flex-col">
      <PageTitle title={`${report.file_path} · Audit`} />
      <nav aria-label="Skip links" className="contents">
        {PANES.map((pane) => (
          <SkipLink key={pane.id} target={pane.id}>
            {pane.label}
          </SkipLink>
        ))}
      </nav>
      <p role="status" className="sr-only">
        {selection}
      </p>
      <p role="status" className="sr-only">
        {progress}
      </p>
      <header className="flex shrink-0 flex-wrap items-center gap-x-5 gap-y-2 border-b bg-card/60 px-5 py-3 backdrop-blur">
        <Link to="/projects" className="rounded-sm font-serif text-xl font-semibold tracking-tight">
          CiteGuard
        </Link>
        <div className="flex min-w-0 items-baseline gap-2">
          <h1 className="truncate font-mono text-sm">{report.file_path}</h1>
          {report.section_heading && (
            <span className="truncate text-sm text-muted-foreground">§ {report.section_heading}</span>
          )}
          {badge}
        </div>
        <dl className="ml-auto flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <Stat label="Run">{report.status.toLowerCase()}</Stat>
          <Stat label="Profile">{report.ablation_profile}</Stat>
          <Stat label="Claims">
            {pending.length > 0
              ? `${report.claims.length} of ${report.claims.length + pending.length}`
              : report.claims.length}
          </Stat>
          {summary && (
            <>
              <Stat label="Patches">{summary.patches}</Stat>
              <Stat
                label={
                  <>
                    <Zap className="inline size-3" aria-hidden />
                    <span className="sr-only">Cache hits</span>
                  </>
                }
              >
                {summary.cache_hits}
              </Stat>
              <Stat label="Time">{summary.seconds.toFixed(0)} s</Stat>
            </>
          )}
        </dl>
        <ThemeToggle />
      </header>
      {report.error && (
        <p role="alert" className="border-b bg-status-contradicted-soft px-5 py-2 text-sm text-status-contradicted">
          {report.error}
        </p>
      )}
      <main
        id="main"
        className="grid min-h-0 flex-1 grid-cols-1 overflow-y-auto lg:grid-cols-[40fr_35fr_25fr] lg:overflow-hidden"
      >
        <Pane
          id="pane-thesis"
          title="Thesis"
          className="h-[70svh] lg:h-auto"
          action={
            <select
              aria-label="Go to claim"
              value={selectedClaimId ?? ""}
              onChange={(event) => onSelect(event.target.value || null)}
              className="h-7 max-w-[16rem] rounded-md border border-input bg-card px-2 text-xs text-foreground outline-none focus-visible:ring-[3px] focus-visible:ring-ring"
            >
              <option value="">Go to claim…</option>
              {report.claims.map((c) => (
                <option key={c.claim_id} value={c.claim_id}>
                  {`L${c.line_start} · ${c.cite_key} · ${VARIANT_LABEL[variantOf(c)]}`}
                </option>
              ))}
              {/* A live run's claims without a verdict: listed, so the keyboard
                  and screen readers learn of them as the margin's "…" pills
                  show them, but not selectable until the verdict arrives. */}
              {pending.map((c) => (
                <option key={c.claim_id} value={c.claim_id} disabled>
                  {`L${c.line_start} · ${c.cite_key} · Being audited`}
                </option>
              ))}
            </select>
          }
        >
          <ThesisViewer
            source={source}
            located={located}
            pending={pending}
            selectedClaimId={selectedClaimId}
            onSelect={onSelect}
          />
        </Pane>
        <Pane id="pane-evidence" title="Evidence" className="lg:border-l" scroll>
          <EvidenceInspector
            runId={report.run_id}
            claims={report.claims}
            group={group}
            claim={claim}
            onSelect={onSelect}
            loadLineage={loadLineage}
          />
        </Pane>
        <Pane id="pane-revision" title="Revision" className="lg:border-l" scroll>
          <PatchPanel claims={report.claims} claim={claim} onSelect={onSelect} review={review} />
        </Pane>
      </main>
      {footer}
    </div>
  );
}

function Stat({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="flex items-baseline gap-1">
      <dt>{label}</dt>
      <dd className="font-mono text-foreground">{children}</dd>
    </div>
  );
}

/* A pane is a labelled region and the target of its skip link (tabIndex -1, so
   the link moves focus into it and the next Tab continues inside the pane). */
function Pane({
  id,
  title,
  className,
  scroll = false,
  action,
  children,
}: {
  id: string;
  title: string;
  className?: string;
  scroll?: boolean;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section
      id={id}
      tabIndex={-1}
      aria-label={title}
      className={`flex min-h-0 flex-col border-b outline-none focus-visible:ring-[3px] focus-visible:ring-ring focus-visible:ring-inset lg:border-b-0 ${className ?? ""}`}
    >
      <div className="flex h-12 shrink-0 items-center justify-between gap-3 px-5">
        <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
          {title}
        </h2>
        {action}
      </div>
      <div className={scroll ? "min-h-0 flex-1 overflow-y-auto px-5 pb-6" : "min-h-0 flex-1"}>
        {children}
      </div>
    </section>
  );
}
