/* The revision and memory panel (TDD §9.3, right pane): the selected claim's
   suggested patch as a unified diff, its alternative citations, and the memory
   action. Accepting, dismissing and remembering need the patch review API and
   long-term memory, so those buttons are shown but disabled for now. Without a
   selection the panel lists the run's patches. */

import { BookmarkPlus, Check, Copy, ExternalLink, X } from "lucide-react";
import { useEffect, useState } from "react";

import { parseUnifiedDiff, variantOf } from "@/audit/claims";
import { lineLabel } from "@/audit/EvidenceInspector";
import type { CandidateCitation, ReportClaim, ReportPatch, ReviewState } from "@/audit/report";
import { StatusBadge } from "@/audit/StatusBadge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const NOT_YET = "Patch review is not available yet";

const REVIEW_LABEL: Record<ReviewState, string> = {
  PENDING: "Pending review",
  ACCEPTED: "Accepted",
  DISMISSED: "Dismissed",
};

const SOURCE_LABEL: Record<CandidateCitation["source"], string> = {
  openalex: "OpenAlex",
  semantic_scholar: "Semantic Scholar",
  arxiv: "arXiv",
};

export interface PatchPanelProps {
  claims: readonly ReportClaim[];
  claim: ReportClaim | null;
  onSelect: (claimId: string) => void;
}

export function PatchPanel({ claims, claim, onSelect }: PatchPanelProps) {
  if (!claim) {
    const patched = claims.filter((other) => other.patch);
    return (
      <div className="flex flex-col gap-3">
        <p className="text-sm text-muted-foreground">
          {patched.length === 0
            ? "No revisions were suggested in this run."
            : `${patched.length} suggested ${patched.length === 1 ? "revision" : "revisions"}`}
        </p>
        <ul className="flex flex-col gap-2">
          {patched.map((other) => (
            <li key={other.claim_id}>
              <button
                type="button"
                onClick={() => onSelect(other.claim_id)}
                className="flex w-full flex-col items-start gap-1.5 rounded-lg border bg-card p-3 text-left text-sm transition-colors outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring/50"
              >
                <span className="flex w-full items-center justify-between gap-2">
                  <span className="font-mono text-xs">{other.cite_key}</span>
                  <StatusBadge variant={variantOf(other)} />
                </span>
                <span className="text-muted-foreground">
                  {lineLabel(other.line_start, other.line_end)} ·{" "}
                  {other.patch?.unified_diff ? "text change" : "alternative citation"}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    );
  }

  const flagged = variantOf(claim) !== "supported";
  return (
    <div className="flex flex-col gap-5">
      {claim.patch ? (
        <PatchView patch={claim.patch} />
      ) : (
        <p className="text-sm text-muted-foreground">
          {claim.ungrounded
            ? "No revision is suggested for an unverified verdict."
            : variantOf(claim) === "supported"
              ? "The cited paper supports this claim; no revision is needed."
              : "No revision was suggested for this claim."}
        </p>
      )}
      {flagged && (
        <section aria-label="Memory" className="flex flex-col gap-2 border-t pt-4">
          <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Memory
          </h3>
          <p className="text-sm text-muted-foreground">
            A deliberate exception can be remembered, so that it is not raised again on the next
            audit.
          </p>
          <Button variant="outline" size="sm" disabled title="Author memory is not available yet">
            <BookmarkPlus aria-hidden />
            Remember this exception
          </Button>
        </section>
      )}
    </div>
  );
}

function PatchView({ patch }: { patch: ReportPatch }) {
  return (
    <section aria-label="Suggested revision" className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
          Suggested revision
        </h3>
        <span className="rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">
          {REVIEW_LABEL[patch.review_state]}
        </span>
      </div>
      <p className="text-sm leading-relaxed">{patch.rationale}</p>
      {patch.unified_diff && <DiffView diff={patch.unified_diff} />}
      <div className="flex flex-wrap gap-2">
        {patch.unified_diff && <CopyButton text={patch.unified_diff} />}
        <Button size="sm" disabled title={NOT_YET}>
          <Check aria-hidden />
          Accept
        </Button>
        <Button variant="ghost" size="sm" disabled title={NOT_YET}>
          <X aria-hidden />
          Dismiss
        </Button>
      </div>
      {patch.candidate_citations.length > 0 && (
        <section aria-label="Alternative citations" className="flex flex-col gap-2">
          <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Alternative citations
          </h3>
          {patch.candidate_citations.map((candidate) => (
            <CandidateCard key={candidate.doi ?? candidate.arxiv_id ?? candidate.title} candidate={candidate} />
          ))}
        </section>
      )}
    </section>
  );
}

function DiffView({ diff }: { diff: string }) {
  const lines = parseUnifiedDiff(diff).filter((line) => line.kind !== "file");
  return (
    <div
      className="overflow-x-auto rounded-lg border bg-card font-mono text-xs leading-relaxed"
      role="figure"
      aria-label="Unified diff"
    >
      <table className="w-full border-collapse">
        <tbody>
          {lines.map((line, index) => (
            <tr
              key={index}
              className={cn(
                line.kind === "add" && "bg-status-supported-soft",
                line.kind === "del" && "bg-status-contradicted-soft",
                line.kind === "hunk" && "bg-muted text-muted-foreground",
              )}
            >
              <td className="w-8 px-1.5 text-right text-muted-foreground select-none">
                {line.oldLine ?? ""}
              </td>
              <td className="w-8 px-1.5 text-right text-muted-foreground select-none">
                {line.newLine ?? ""}
              </td>
              <td
                className={cn(
                  "w-4 text-center select-none",
                  line.kind === "add" && "text-status-supported",
                  line.kind === "del" && "text-status-contradicted",
                )}
                aria-label={line.kind === "add" ? "added" : line.kind === "del" ? "removed" : undefined}
              >
                {line.kind === "add" ? "+" : line.kind === "del" ? "−" : ""}
              </td>
              <td className="pr-3 whitespace-pre-wrap break-all">{line.text}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  useEffect(() => {
    if (state === "idle") return;
    const timer = setTimeout(() => setState("idle"), 2000);
    return () => clearTimeout(timer);
  }, [state]);
  const copy = () => {
    if (!navigator.clipboard) return setState("failed");
    navigator.clipboard.writeText(text).then(
      () => setState("copied"),
      () => setState("failed"),
    );
  };
  return (
    <Button variant="outline" size="sm" onClick={copy}>
      {state === "copied" ? <Check aria-hidden /> : <Copy aria-hidden />}
      {state === "copied" ? "Copied" : state === "failed" ? "Copy failed" : "Copy patch"}
    </Button>
  );
}

function CandidateCard({ candidate }: { candidate: CandidateCitation }) {
  const link = candidate.doi
    ? `https://doi.org/${candidate.doi}`
    : candidate.arxiv_id
      ? `https://arxiv.org/abs/${candidate.arxiv_id}`
      : null;
  return (
    <article className="rounded-lg border bg-card p-3 text-sm">
      <p className="font-serif text-base leading-snug">{candidate.title}</p>
      <p className="mt-1 text-xs text-muted-foreground">
        {candidate.authors.join(", ")}
        {candidate.year ? ` · ${candidate.year}` : ""}
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
        <span>{SOURCE_LABEL[candidate.source]}</span>
        <span>Relevance {Math.round(candidate.relevance * 100)}%</span>
        {candidate.cite_key && <span className="font-mono">{candidate.cite_key}</span>}
        {link && (
          <a
            href={link}
            target="_blank"
            rel="noreferrer noopener"
            className="inline-flex items-center gap-0.5 text-primary underline-offset-4 hover:underline"
          >
            {candidate.doi ? "DOI" : "arXiv"}
            <ExternalLink className="size-3" aria-hidden />
          </a>
        )}
      </div>
    </article>
  );
}
