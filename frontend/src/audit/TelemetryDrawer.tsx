/* The live audit telemetry drawer (TDD §9.3, W3-03): a sheet below the three
   panes. Collapsed, it is one line: the stream's state, how many claims have a
   verdict, cache hits, the tokens the claims' model calls reported, and the link
   to the run's trace in LangFuse. Open, it lists each claim with its agent
   transitions as they arrive (Cache router → Retriever → Sanitizer → Judge →
   Quote verifier → …) and its verdict; a claim's row selects it in the panes. */

import { ChevronDown, ChevronUp, ExternalLink, Loader2, RotateCw, Zap } from "lucide-react";
import { type KeyboardEvent, useId, useRef, useState } from "react";

import { eventVariant } from "@/audit/claims";
import type { StreamState } from "@/audit/live";
import { CachedBadge, StatusBadge } from "@/audit/StatusBadge";
import { formatTokens, type RunProgress, stepLabels } from "@/audit/telemetry";
import { cn } from "@/lib/utils";

const STATE_LABEL: Record<StreamState, string> = {
  connecting: "Connecting",
  live: "Live",
  reconnecting: "Reconnecting",
  ended: "Finished",
  lost: "Connection lost",
};

export interface TelemetryDrawerProps {
  progress: RunProgress;
  state: StreamState;
  traceUrl: string | null;
  selectedClaimId: string | null;
  onSelect: (claimId: string) => void;
  /** Opens the stream again once it was lost. */
  onRetry?: () => void;
  defaultOpen?: boolean;
}

export function TelemetryDrawer({
  progress,
  state,
  traceUrl,
  selectedClaimId,
  onSelect,
  onRetry,
  defaultOpen = false,
}: TelemetryDrawerProps) {
  const [open, setOpen] = useState(defaultOpen);
  const panel = useId();
  const waitingNote = useId();
  const toggle = useRef<HTMLButtonElement>(null);
  // Escape inside the open drawer closes it and returns focus to its toggle; it
  // does not reach the workbench, which would clear the selected claim.
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== "Escape" || !open) return;
    event.stopPropagation();
    setOpen(false);
    toggle.current?.focus();
  };
  const total = progress.claims.length;
  const failed = progress.end?.type === "RUN_FAILED";
  const label = failed ? "Failed" : STATE_LABEL[state];

  return (
    <section
      aria-label="Telemetry"
      onKeyDown={onKeyDown}
      className="shrink-0 border-t bg-card/80 backdrop-blur"
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-5 py-2 text-xs">
        <button
          ref={toggle}
          type="button"
          aria-expanded={open}
          aria-controls={panel}
          onClick={() => setOpen((value) => !value)}
          className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 font-medium tracking-wide text-muted-foreground uppercase hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring focus-visible:outline-none"
        >
          {open ? <ChevronDown className="size-3.5" aria-hidden /> : <ChevronUp className="size-3.5" aria-hidden />}
          Telemetry
        </button>
        <span
          role="status"
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5",
            failed && "border-status-contradicted text-status-contradicted",
            state === "lost" && "border-status-partial text-status-partial",
          )}
        >
          {state === "live" && !progress.end ? (
            <span className="size-1.5 rounded-full bg-status-supported" aria-hidden />
          ) : state === "connecting" || state === "reconnecting" ? (
            <Loader2 className="size-3 animate-spin motion-reduce:animate-none" aria-hidden />
          ) : null}
          {label}
        </span>
        {state === "lost" && onRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-primary underline-offset-4 hover:underline focus-visible:ring-[3px] focus-visible:ring-ring focus-visible:outline-none"
          >
            <RotateCw className="size-3" aria-hidden />
            Reconnect
          </button>
        )}
        <span className="text-muted-foreground">
          <span className="font-mono text-foreground">{progress.done}</span>
          {total > 0 ? ` of ${total}` : ""} claims audited
        </span>
        <span className="inline-flex items-center gap-1 text-muted-foreground">
          <Zap className="size-3" aria-hidden />
          <span className="font-mono text-foreground">{progress.cacheHits}</span> from the cache
        </span>
        <span className="text-muted-foreground">
          <span className="font-mono text-foreground">{formatTokens(progress.tokens)}</span> tokens
        </span>
        <span className="ml-auto">
          {traceUrl ? (
            <a
              href={traceUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-primary underline underline-offset-4 hover:decoration-2"
            >
              Open the trace in LangFuse
              <ExternalLink className="size-3" aria-hidden />
            </a>
          ) : (
            <span className="text-muted-foreground">No trace (tracing is off)</span>
          )}
        </span>
      </div>
      <div id={panel} hidden={!open} className="max-h-60 overflow-y-auto border-t px-5 py-2">
        {total === 0 ? (
          <p className="py-2 text-sm text-muted-foreground">
            {progress.end ? "No claims were found in this chapter." : "Extracting the claims…"}
          </p>
        ) : (
          <ol className="divide-y" aria-label="Claims and their agent steps">
            {progress.claims.map((claim) => {
              const labels = stepLabels(claim.steps);
              const selected = claim.claimId === selectedClaimId;
              return (
                <li key={claim.claimId}>
                  {/* A claim without a verdict is not in the report yet, so there is
                      nothing to show in the panes: its row stays focusable (so its
                      steps can be read) but says it cannot be opened yet. */}
                  <button
                    type="button"
                    onClick={() => claim.verdict && onSelect(claim.claimId)}
                    aria-disabled={claim.verdict ? undefined : true}
                    aria-describedby={claim.verdict ? undefined : waitingNote}
                    aria-current={selected ? "true" : undefined}
                    className={cn(
                      "flex w-full flex-wrap items-center gap-x-3 gap-y-1 rounded-md px-2 py-1.5 text-left text-xs focus-visible:ring-[3px] focus-visible:ring-ring focus-visible:outline-none",
                      claim.verdict ? "hover:bg-accent/60" : "cursor-default",
                      selected && "bg-accent/60",
                    )}
                  >
                    <span className="w-36 shrink-0 font-mono">
                      L{claim.lineStart} · {claim.citeKey}
                    </span>
                    <span className="flex min-w-0 flex-1 flex-wrap items-center gap-1 text-muted-foreground">
                      <span>Extractor</span>
                      {labels.map((label, index) => (
                        <span key={claim.steps[index]!.seq} className="inline-flex items-center gap-1">
                          <span aria-hidden>→</span>
                          <span className="text-foreground">{label}</span>
                          {claim.steps[index]!.tokens > 0 && (
                            <span className="font-mono">
                              ({formatTokens(claim.steps[index]!.tokens)})
                            </span>
                          )}
                        </span>
                      ))}
                      {!claim.verdict && !progress.end && (
                        <span className="inline-flex items-center gap-1">
                          <span aria-hidden>→</span>
                          <Loader2 className="size-3 animate-spin motion-reduce:animate-none" aria-hidden />
                          <span>working</span>
                        </span>
                      )}
                    </span>
                    <span className="flex shrink-0 items-center gap-1.5">
                      {claim.cacheHit && <CachedBadge />}
                      {claim.verdict ? (
                        <StatusBadge variant={eventVariant(claim.verdict)} />
                      ) : progress.end ? (
                        <span className="text-muted-foreground">Not audited</span>
                      ) : (
                        <span className="text-muted-foreground">Auditing</span>
                      )}
                    </span>
                  </button>
                </li>
              );
            })}
          </ol>
        )}
        <p id={waitingNote} hidden>
          This claim opens in the panes once its verdict arrives.
        </p>
      </div>
    </section>
  );
}
