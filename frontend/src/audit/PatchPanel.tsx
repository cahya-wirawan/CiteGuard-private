/* The revision and memory panel (TDD §9.3, right pane): the selected claim's
   suggested patch as a unified diff with Copy and Download, Accept, Dismiss and
   Undo (PATCH /patches/{id}, through `review`), its alternative citations, and
   the memory action. "Remember this exception" (W3-05) dismisses the patch and
   keeps the finding in the author's long-term memory, so the next audit marks
   it as remembered instead of raising it; "Forget" undoes that. Without a
   selection the panel lists the run's patches with their review state. */

import {
  BookmarkCheck,
  BookmarkMinus,
  BookmarkPlus,
  Check,
  CircleDashed,
  Copy,
  Download,
  ExternalLink,
  Undo2,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";

import { parseUnifiedDiff, variantOf, verdictVariant } from "@/audit/claims";
import { lineLabel } from "@/audit/EvidenceInspector";
import type { CandidateCitation, ReportClaim, ReportPatch, ReviewState } from "@/audit/report";
import type { PatchReviewControl } from "@/audit/review";
import { StatusBadge } from "@/audit/StatusBadge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const NO_REVIEW = "Reviewing needs a live audit";

const REVIEW_LABEL: Record<ReviewState, string> = {
  PENDING: "Pending review",
  ACCEPTED: "Accepted",
  DISMISSED: "Dismissed",
};

const REVIEW_ICON: Record<ReviewState, typeof Check> = {
  PENDING: CircleDashed,
  ACCEPTED: Check,
  DISMISSED: X,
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
  /** Accept, Dismiss and Undo; without it the buttons are disabled. */
  review?: PatchReviewControl;
}

export function PatchPanel({ claims, claim, onSelect, review }: PatchPanelProps) {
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
                className="flex w-full flex-col items-start gap-1.5 rounded-lg border bg-card p-3 text-left text-sm transition-colors outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring"
              >
                <span className="flex w-full items-center justify-between gap-2">
                  <span className="font-mono text-xs">{other.cite_key}</span>
                  <StatusBadge variant={variantOf(other)} />
                </span>
                <span className="text-muted-foreground">
                  {lineLabel(other.line_start, other.line_end)} ·{" "}
                  {other.patch?.unified_diff ? "text change" : "alternative citation"}
                  {other.patch && other.patch.review_state !== "PENDING" && (
                    <> · {REVIEW_LABEL[other.patch.review_state].toLowerCase()}</>
                  )}
                  {other.patch?.remembered && <> · remembered</>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    );
  }

  const flagged = verdictVariant(claim) !== "supported";
  return (
    <div className="flex flex-col gap-5">
      {claim.patch ? (
        <PatchView patch={claim.patch} citeKey={claim.cite_key} review={review} />
      ) : (
        <p className="text-sm text-muted-foreground">
          {claim.ungrounded
            ? "No revision is suggested for an unverified verdict."
            : variantOf(claim) === "supported"
              ? "The cited paper supports this claim; no revision is needed."
              : "No revision was suggested for this claim."}
        </p>
      )}
      {flagged && <MemorySection claim={claim} review={review} />}
    </div>
  );
}

function MemorySection({ claim, review }: { claim: ReportClaim; review?: PatchReviewControl }) {
  const patch = claim.patch;
  const saving = patch !== null && review?.pendingPatchId === patch.patch_id;
  let text: string;
  if (!patch) {
    text =
      "Only a finding with a suggested revision can be remembered as an exception, by dismissing the revision.";
  } else if (patch.remembered) {
    text =
      "Remembered: the next audit does not raise this finding again while the sentence, its citation and the cited paper stay the same.";
  } else if (claim.suppressed_by) {
    text =
      "This finding matched a remembered exception when it was audited. The exception has been forgotten since, so the next audit raises it again.";
  } else {
    text =
      "A deliberate exception can be remembered: the revision is dismissed, and the next audit does not raise this finding again.";
  }
  return (
    <section aria-label="Memory" className="flex flex-col gap-2 border-t pt-4">
      <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">Memory</h3>
      <p className="flex gap-1.5 text-sm text-muted-foreground" role={patch?.remembered ? "status" : undefined}>
        {patch?.remembered && <BookmarkCheck className="mt-0.5 size-4 shrink-0" aria-hidden />}
        {text}
      </p>
      {patch?.remembered ? (
        <Button
          variant="outline"
          size="sm"
          disabled={!review || saving}
          title={review ? undefined : NO_REVIEW}
          onClick={() => review?.submit(patch.patch_id, "DISMISSED", false)}
        >
          <BookmarkMinus aria-hidden />
          Forget this exception
        </Button>
      ) : (
        <Button
          variant="outline"
          size="sm"
          disabled={!patch || !review || saving}
          title={!patch ? "There is no suggested revision to dismiss" : review ? undefined : NO_REVIEW}
          onClick={() => patch && review?.submit(patch.patch_id, "DISMISSED", true)}
        >
          <BookmarkPlus aria-hidden />
          Remember this exception
        </Button>
      )}
    </section>
  );
}

function PatchView({
  patch,
  citeKey,
  review,
}: {
  patch: ReportPatch;
  citeKey: string;
  review?: PatchReviewControl;
}) {
  const ReviewIcon = REVIEW_ICON[patch.review_state];
  const saving = review?.pendingPatchId === patch.patch_id;
  const error = review?.error?.patchId === patch.patch_id ? review.error.message : null;
  const decide = (state: ReviewState) => review?.submit(patch.patch_id, state);
  return (
    <section aria-label="Suggested revision" className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
          Suggested revision
        </h3>
        <span
          role="status"
          className={cn(
            "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs",
            patch.review_state === "ACCEPTED"
              ? "bg-status-supported-soft text-status-supported"
              : "bg-muted text-muted-foreground",
          )}
        >
          <ReviewIcon className="size-3" aria-hidden />
          {REVIEW_LABEL[patch.review_state]}
        </span>
      </div>
      <p className="text-sm leading-relaxed">{patch.rationale}</p>
      {patch.unified_diff && <DiffView diff={patch.unified_diff} />}
      {patch.unified_diff && (
        <div className="flex flex-wrap gap-2">
          <CopyButton text={patch.unified_diff} />
          <DownloadButton diff={patch.unified_diff} name={patchFileName(patch, citeKey)} />
        </div>
      )}
      <div className="flex flex-col gap-2 border-t pt-4" aria-busy={saving}>
        {patch.review_state === "PENDING" ? (
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              disabled={!review || saving}
              title={review ? undefined : NO_REVIEW}
              onClick={() => decide("ACCEPTED")}
            >
              <Check aria-hidden />
              Accept
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={!review || saving}
              title={review ? undefined : NO_REVIEW}
              onClick={() => decide("DISMISSED")}
            >
              <X aria-hidden />
              Dismiss
            </Button>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <p className="text-sm text-muted-foreground">
              {patch.review_state === "ACCEPTED"
                ? patch.unified_diff
                  ? "Apply it to your file yourself, e.g. with git apply; CiteGuard never changes the thesis."
                  : "Update the citation in your file yourself; CiteGuard never changes the thesis."
                : patch.remembered
                  ? "Dismissed and remembered as an exception."
                  : "This suggestion is dismissed for this run."}
            </p>
            <Button
              variant="ghost"
              size="sm"
              disabled={!review || saving}
              title={review ? undefined : NO_REVIEW}
              onClick={() => decide("PENDING")}
            >
              <Undo2 aria-hidden />
              Undo
            </Button>
          </div>
        )}
        {error && (
          <p role="alert" className="text-sm text-status-contradicted">
            The decision was not saved: {error}
          </p>
        )}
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

/** e.g. related-work-L15.patch, or marsh2022-L15.patch without a file. */
export function patchFileName(patch: ReportPatch, citeKey: string): string {
  const stem = patch.file_path?.split("/").pop()?.replace(/\.[^.]+$/, "") || citeKey;
  const lines =
    patch.line_start === patch.line_end
      ? `L${patch.line_start}`
      : `L${patch.line_start}-${patch.line_end}`;
  return `${stem}-${lines}.patch`;
}

function DownloadButton({ diff, name }: { diff: string; name: string }) {
  const download = () => {
    const url = URL.createObjectURL(new Blob([diff], { type: "text/x-diff" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    link.click();
    // The click has started the download; the URL is not needed after this task.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  };
  return (
    <Button variant="outline" size="sm" onClick={download}>
      <Download aria-hidden />
      Download .patch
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
            className="inline-flex items-center gap-0.5 text-primary underline underline-offset-4 hover:decoration-2"
          >
            {candidate.doi ? "DOI" : "arXiv"}
            <ExternalLink className="size-3" aria-hidden />
          </a>
        )}
      </div>
    </article>
  );
}
