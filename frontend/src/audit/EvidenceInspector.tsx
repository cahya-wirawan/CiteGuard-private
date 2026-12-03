/* The evidence inspector (TDD §9.3, centre pane): the selected claim's verdict,
   the numeric delta, the verbatim quote with its page, and the judge's reasoning.
   A finding that matched a remembered exception (W3-05) shows both the
   "remembered" status and the verdict as found. The knowledge-graph mini-view
   (W3-08) shows the cited paper's lineage and conflicts. Without a selection it
   shows the run's verdict counts. */

import { BookmarkCheck, ChevronLeft, ChevronRight, Network, TriangleAlert } from "lucide-react";

import {
  type ClaimGroup,
  parseNumericMismatch,
  STATUS_LABEL,
  type Variant,
  VARIANT_LABEL,
  variantOf,
  verdictVariant,
} from "@/audit/claims";
import { LineageSection, type LoadLineage } from "@/audit/LineageView";
import type { ReportClaim } from "@/audit/report";
import { CachedBadge, StatusBadge } from "@/audit/StatusBadge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function lineLabel(start: number, end: number): string {
  return start === end ? `Line ${start}` : `Lines ${start}–${end}`;
}

export interface EvidenceInspectorProps {
  runId: string;
  claims: readonly ReportClaim[];
  group: ClaimGroup | null;
  claim: ReportClaim | null;
  onSelect: (claimId: string) => void;
  /** Loads a claim's knowledge-graph lineage (W3-08); without it, no mini-view. */
  loadLineage?: LoadLineage;
}

export function EvidenceInspector({
  runId,
  claims,
  group,
  claim,
  onSelect,
  loadLineage,
}: EvidenceInspectorProps) {
  const index = claim ? claims.indexOf(claim) : -1;
  const step = (by: number) => {
    const next = claims[(index + by + claims.length) % claims.length];
    if (next) onSelect(next.claim_id);
  };

  return (
    <div className="flex flex-col gap-5">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground" aria-live="polite">
          {claim ? `Claim ${index + 1} of ${claims.length}` : `${claims.length} claims`}
        </p>
        <div className="flex gap-1">
          <Button variant="ghost" size="icon" aria-label="Previous claim (k)" onClick={() => step(-1)}>
            <ChevronLeft aria-hidden />
          </Button>
          <Button variant="ghost" size="icon" aria-label="Next claim (j)" onClick={() => step(claim ? 1 : 0)}>
            <ChevronRight aria-hidden />
          </Button>
        </div>
      </div>
      {claim && group ? (
        <ClaimEvidence
          runId={runId}
          group={group}
          claim={claim}
          onSelect={onSelect}
          loadLineage={loadLineage}
        />
      ) : (
        <RunOverview claims={claims} />
      )}
    </div>
  );
}

function RunOverview({ claims }: { claims: readonly ReportClaim[] }) {
  const counts = new Map<Variant, number>();
  for (const claim of claims) counts.set(variantOf(claim), (counts.get(variantOf(claim)) ?? 0) + 1);
  const cached = claims.filter((claim) => claim.cache_hit).length;
  const order: Variant[] = [
    "contradicted",
    "ungrounded",
    "not-found",
    "partial",
    "remembered",
    "supported",
  ];
  return (
    <div className="flex flex-col gap-4">
      <p className="font-serif text-lg leading-relaxed">
        Select an underlined sentence, a cite key or a margin pill to see its evidence.
      </p>
      <ul className="flex flex-col gap-2" aria-label="Verdicts in this run">
        {order
          .filter((variant) => counts.get(variant))
          .map((variant) => (
            <li key={variant} className="flex items-center justify-between">
              <StatusBadge variant={variant} />
              <span className="font-mono text-sm tabular-nums">{counts.get(variant)}</span>
            </li>
          ))}
        {cached > 0 && (
          <li className="flex items-center justify-between">
            <CachedBadge />
            <span className="font-mono text-sm tabular-nums">{cached}</span>
          </li>
        )}
      </ul>
      <p className="text-xs text-muted-foreground">
        Keyboard: <kbd className="font-mono">j</kbd> next claim, <kbd className="font-mono">k</kbd>{" "}
        previous, <kbd className="font-mono">Esc</kbd> clear.
      </p>
    </div>
  );
}

function ClaimEvidence({
  runId,
  group,
  claim,
  onSelect,
  loadLineage,
}: {
  runId: string;
  group: ClaimGroup;
  claim: ReportClaim;
  onSelect: (claimId: string) => void;
  loadLineage?: LoadLineage;
}) {
  const variant = variantOf(claim);
  const delta = claim.numeric_mismatch ? parseNumericMismatch(claim.numeric_mismatch) : null;
  const page = claim.evidence_ref?.page_number;

  return (
    <article className="flex flex-col gap-5" aria-label={`Evidence for ${claim.cite_key}`}>
      {group.claims.length > 1 && (
        <div role="tablist" aria-label="Citations in this sentence" className="flex flex-wrap gap-1.5">
          {group.claims.map((other) => (
            <button
              key={other.claim_id}
              type="button"
              role="tab"
              aria-selected={other === claim}
              onClick={() => onSelect(other.claim_id)}
              className={cn(
                "rounded-md border px-2 py-1 font-mono text-xs transition-colors outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50",
                other === claim ? "border-foreground/40 bg-card" : "text-muted-foreground hover:bg-accent",
              )}
            >
              {other.cite_key}
              <span className="sr-only">: {VARIANT_LABEL[variantOf(other)]}</span>
            </button>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge variant={variant} />
        {claim.suppressed_by && <StatusBadge variant={verdictVariant(claim)} />}
        {claim.cache_hit && <CachedBadge />}
        <span className="text-xs text-muted-foreground">
          Confidence {Math.round(claim.confidence * 100)}%
        </span>
      </div>

      {claim.suppressed_by && (
        <div className="flex gap-2 rounded-lg border border-dotted border-muted-foreground/60 bg-muted p-3 text-sm text-muted-foreground">
          <BookmarkCheck className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p>
            Not raised: you asked CiteGuard on{" "}
            {new Date(claim.suppressed_by.remembered_at).toLocaleDateString()} to remember this
            finding as an exception. The verdict shown is what this audit found; its suggested
            revision was dismissed.
          </p>
        </div>
      )}

      {claim.ungrounded && (
        <div className="flex gap-2 rounded-lg border border-dashed border-status-partial/60 bg-status-partial-soft p-3 text-sm text-status-partial">
          <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p>
            The judge answered <strong>{STATUS_LABEL[claim.status]}</strong>, but{" "}
            {claim.ungrounded_reason ?? "its quote could not be verified"}. Check this claim by hand.
          </p>
        </div>
      )}

      <section aria-label="Claim">
        <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
          Claim · {lineLabel(claim.line_start, claim.line_end)} · {claim.cite_key}
        </h3>
        <p className="mt-1.5 font-mono text-[13px] leading-relaxed break-words">{claim.claim_text}</p>
      </section>

      {claim.numeric_mismatch && (
        <section
          aria-label="Numeric mismatch"
          className="rounded-lg border border-status-contradicted/40 bg-status-contradicted-soft p-3"
        >
          {delta ? (
            <dl className="grid grid-cols-2 gap-3">
              <div>
                <dt className="text-xs text-muted-foreground">Thesis</dt>
                <dd className="font-mono text-xl text-status-contradicted tabular-nums">{delta.thesis}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted-foreground">Paper{page ? `, p. ${page}` : ""}</dt>
                <dd className="font-mono text-xl tabular-nums">{delta.paper}</dd>
              </div>
            </dl>
          ) : (
            <p className="font-mono text-sm">{claim.numeric_mismatch}</p>
          )}
        </section>
      )}

      {claim.exact_source_quote ? (
        <figure className="border-l-2 border-foreground/20 pl-4">
          <blockquote className="font-serif text-lg leading-relaxed">
            “{claim.exact_source_quote}”
          </blockquote>
          <figcaption className="mt-2 text-sm text-muted-foreground">
            <span className="font-mono">{claim.evidence_ref?.cite_key ?? claim.cite_key}</span>
            {page ? `, p. ${page}` : ""}
            {claim.ungrounded && " · quoted by the judge, not found verbatim"}
          </figcaption>
        </figure>
      ) : (
        <p className="rounded-lg bg-muted p-3 text-sm text-muted-foreground">
          No passage of the cited paper was found as evidence.
        </p>
      )}

      {loadLineage ? (
        // Keyed by claim, so the section opens afresh for each claim.
        <LineageSection key={claim.claim_id} runId={runId} claim={claim} load={loadLineage} />
      ) : (
        claim.graph_conflict_detected && (
          <div className="flex gap-2 rounded-lg border p-3 text-sm">
            <Network className="mt-0.5 size-4 shrink-0 text-status-cached" aria-hidden />
            <p>
              <strong className="font-medium">Knowledge-graph conflict.</strong> Another paper in
              the corpus reports a different value for this finding.
            </p>
          </div>
        )
      )}

      <section aria-label="Reasoning">
        <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
          Judge's reasoning
        </h3>
        <p className="mt-1.5 text-sm leading-relaxed">{claim.reasoning}</p>
      </section>

      {claim.evidence_ref && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <dt>Chunk</dt>
          <dd className="truncate font-mono">{claim.evidence_ref.chunk_id}</dd>
          <dt>Document</dt>
          <dd className="truncate font-mono" title={claim.evidence_ref.doc_sha256}>
            sha256 {claim.evidence_ref.doc_sha256.slice(0, 12)}…
          </dd>
        </dl>
      )}
    </article>
  );
}
