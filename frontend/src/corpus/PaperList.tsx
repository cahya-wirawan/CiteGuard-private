import {
  CircleAlert,
  CircleCheck,
  CircleX,
  FilePlus2,
  LoaderCircle,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useState } from "react";

import type { BibEntry } from "@/corpus/bibtex";
import { Button } from "@/components/ui/button";
import type { IngestStatus, Paper } from "@/lib/api";
import { cn } from "@/lib/utils";

/* A status is always shown with an icon and a label, never by colour alone. */

const STATUS: Record<IngestStatus, { label: string; icon: LucideIcon; className: string }> = {
  PENDING: {
    label: "Indexing",
    icon: LoaderCircle,
    className: "bg-status-not-found-soft text-status-not-found [&_svg]:motion-safe:animate-spin",
  },
  INDEXED: {
    label: "Indexed",
    icon: CircleCheck,
    className: "bg-status-supported-soft text-status-supported",
  },
  FAILED: {
    label: "Failed",
    icon: CircleX,
    className: "bg-status-contradicted-soft text-status-contradicted",
  },
};

export function IngestBadge({ status }: { status: IngestStatus }) {
  const { label, icon: Icon, className } = STATUS[status];
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium",
        className,
      )}
    >
      <Icon className="size-3.5" aria-hidden />
      {label}
    </span>
  );
}

/** Seconds since `since`, updated every second while `active`. */
function useElapsed(since: string, active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return Math.max(0, Math.floor((now - new Date(since).getTime()) / 1000));
}

function formatElapsed(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

/** "under a minute", "31 min", "2 h 5 min": for how long a paper has waited. */
function formatWait(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 1) return "under a minute";
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

/** The knowledge graph of an indexed paper, which is built after it: the paper can
 * be searched and audited meanwhile, with less cross-paper context. */
function GraphState({ paper, waiting }: { paper: Paper; waiting?: boolean }) {
  if (paper.graph_status === "READY") return null;
  if (paper.graph_status === "FAILED") {
    return (
      <p className="flex items-start gap-1.5 text-xs text-status-partial">
        <CircleAlert className="mt-px size-3.5 shrink-0" aria-hidden />
        <span>
          {paper.graph_error ??
            "The knowledge graph could not be built; the paper can still be searched."}
        </span>
      </p>
    );
  }
  return (
    <p className="flex items-center gap-1.5 text-xs text-muted-foreground" aria-live="polite">
      <LoaderCircle className="size-3.5 shrink-0 motion-safe:animate-spin" aria-hidden />
      {waiting
        ? "Knowledge graph waiting for the ingest worker"
        : "Building the knowledge graph · the paper can already be searched"}
    </p>
  );
}

function PaperRow({
  paper,
  inBibliography,
  waiting,
}: {
  paper: Paper;
  inBibliography?: boolean;
  waiting?: boolean;
}) {
  const pending = paper.ingest_status === "PENDING";
  const elapsed = useElapsed(paper.created_at, pending);
  return (
    <li className="grid gap-2 px-5 py-4" data-testid={`paper-${paper.cite_key}`}>
      {/* min-w-0: a grid item is otherwise as wide as the untruncated title, and the
          card's overflow-hidden then cuts off the badge. */}
      <div className="flex min-w-0 items-start justify-between gap-4">
        <div className="min-w-0">
          <p className="font-mono text-xs text-muted-foreground">{paper.cite_key}</p>
          <p className="truncate font-serif text-base">
            {paper.title ?? <span className="italic text-muted-foreground">No title given</span>}
            {paper.pub_year && (
              <span className="text-muted-foreground"> ({paper.pub_year})</span>
            )}
          </p>
        </div>
        <span aria-live="polite" className="shrink-0">
          <IngestBadge status={paper.ingest_status} />
        </span>
      </div>
      {pending && waiting && (
        <p className="text-xs text-muted-foreground">
          Waiting for the ingest worker · queued {formatWait(elapsed)} ago
        </p>
      )}
      {pending && !waiting && (
        <div className="grid gap-1.5">
          <div
            role="progressbar"
            aria-label={`Indexing ${paper.cite_key}`}
            aria-valuetext="Indexing"
            className="h-1 overflow-hidden rounded-full bg-muted"
          >
            <div className="h-full w-1/3 rounded-full bg-primary/60 motion-safe:animate-indeterminate" />
          </div>
          <p className="text-xs text-muted-foreground">
            Parsing, chunking and embedding · {formatElapsed(elapsed)} so far · usually about a
            minute
          </p>
        </div>
      )}
      {paper.ingest_status === "INDEXED" && (
        <p className="text-xs text-muted-foreground">
          {paper.page_count !== null && `${plural(paper.page_count, "page")} · `}
          {plural(paper.chunk_count, "chunk")}
        </p>
      )}
      {paper.ingest_status === "INDEXED" && <GraphState paper={paper} waiting={waiting} />}
      {paper.ingest_status === "FAILED" && (
        <p className="text-xs text-destructive">
          {paper.ingest_error ?? "The paper could not be ingested."}
        </p>
      )}
      {inBibliography === false && (
        <p className="text-xs text-muted-foreground">Not in the loaded .bib</p>
      )}
    </li>
  );
}

export function PaperList({
  papers,
  bibKeys,
  waiting,
}: {
  papers: Paper[];
  bibKeys?: Set<string>;
  /** No ingest worker is running, so pending papers are queued, not in progress. */
  waiting?: boolean;
}) {
  return (
    <ul className="divide-y overflow-hidden rounded-xl border bg-card">
      {papers.map((paper) => (
        <PaperRow
          key={paper.id}
          paper={paper}
          inBibliography={bibKeys ? bibKeys.has(paper.cite_key) : undefined}
          waiting={waiting}
        />
      ))}
    </ul>
  );
}

function byline(entry: BibEntry): string {
  const authors = entry.authors ?? [];
  const names = authors.slice(0, 3).join(", ") + (authors.length > 3 ? " et al." : "");
  return [names, entry.year].filter(Boolean).join(" · ");
}

/** The .bib entries that have no PDF yet. */
export function MissingList({
  entries,
  onAdd,
}: {
  entries: BibEntry[];
  onAdd: (entry: BibEntry) => void;
}) {
  if (entries.length === 0) {
    return (
      <p className="rounded-xl border border-dashed px-5 py-6 text-sm text-muted-foreground">
        Every entry of the .bib has a PDF.
      </p>
    );
  }
  return (
    <ul className="divide-y overflow-hidden rounded-xl border bg-card">
      {entries.map((entry) => (
        <li key={entry.key} className="flex items-center justify-between gap-4 px-5 py-3">
          <div className="min-w-0">
            <p className="font-mono text-xs text-muted-foreground">{entry.key}</p>
            <p className="truncate font-serif">
              {entry.title ?? <span className="italic text-muted-foreground">No title</span>}
            </p>
            {byline(entry) && (
              <p className="truncate text-xs text-muted-foreground">{byline(entry)}</p>
            )}
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => onAdd(entry)}
            aria-label={`Add the PDF for ${entry.key}`}
          >
            <FilePlus2 aria-hidden />
            Add PDF
          </Button>
        </li>
      ))}
    </ul>
  );
}
