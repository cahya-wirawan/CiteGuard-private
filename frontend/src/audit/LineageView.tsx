/* The knowledge-graph mini-view in the evidence inspector (TDD §9.3, W3-08):
   the cited paper and the papers around it as a small diagram, a conflicting
   paper first, then the same relations and the evidence passage's results as
   text. The diagram is decoration for sighted readers; the lists carry every
   fact, so status is never conveyed by the drawing (or its colour) alone. */

import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Network, TriangleAlert } from "lucide-react";
import { useId, useState } from "react";

import type { ClaimLineage } from "@/audit/graph";
import {
  conflictSentence,
  type LineageModel,
  lineageModel,
  measurement,
  type Neighbour,
  relationLabel,
  resultValue,
} from "@/audit/lineage";
import type { ReportClaim } from "@/audit/report";
import { ApiError, describeError } from "@/lib/api";
import { cn } from "@/lib/utils";

export type LoadLineage = (claimId: string) => Promise<ClaimLineage>;

export const claimLineageKey = (runId: string, claimId: string) =>
  ["claim-lineage", runId, claimId] as const;

/** The toggleable section; open at first when the claim has a graph conflict. */
export function LineageSection({
  runId,
  claim,
  load,
}: {
  runId: string;
  claim: ReportClaim;
  load: LoadLineage;
}) {
  const [open, setOpen] = useState(claim.graph_conflict_detected);
  const panel = useId();
  const query = useQuery({
    queryKey: claimLineageKey(runId, claim.claim_id),
    queryFn: () => load(claim.claim_id),
    enabled: open,
    staleTime: 60_000,
  });

  return (
    <section aria-label="Knowledge graph" className="rounded-lg border">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panel}
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-sm outline-none hover:bg-accent/60 focus-visible:ring-[3px] focus-visible:ring-ring/50"
      >
        <Network className="size-4 shrink-0 text-status-cached" aria-hidden />
        <span className="font-medium">Knowledge graph</span>
        {claim.graph_conflict_detected && (
          <span className="inline-flex items-center gap-1 rounded-full bg-status-contradicted-soft px-2 py-0.5 text-xs font-medium text-status-contradicted">
            <TriangleAlert className="size-3" aria-hidden />
            Conflict
          </span>
        )}
        <ChevronDown
          className={cn("ml-auto size-4 text-muted-foreground transition-transform", open && "rotate-180")}
          aria-hidden
        />
      </button>
      {open && (
        <div id={panel} className="border-t px-3 py-3">
          {claim.graph_conflict_detected && (
            <p className="mb-3 text-sm">
              Another paper in the corpus reports a different value for this finding.
            </p>
          )}
          {query.isPending && (
            <p className="text-sm text-muted-foreground" role="status">
              Loading the knowledge graph…
            </p>
          )}
          {query.isError && (
            <p className="text-sm text-muted-foreground" role="alert">
              {query.error instanceof ApiError && query.error.status === 503
                ? "The knowledge graph is not reachable right now. The verdict above does not depend on it."
                : describeError(query.error)}
            </p>
          )}
          {query.data && <LineageView lineage={query.data} />}
        </div>
      )}
    </section>
  );
}

export function LineageView({ lineage }: { lineage: ClaimLineage }) {
  const model = lineageModel(lineage);
  if (!model.paper) {
    return (
      <p className="text-sm text-muted-foreground">
        <span className="font-mono">{lineage.cite_key}</span> is not in the knowledge graph: its
        PDF has not been indexed for this project.
      </p>
    );
  }
  const citeKey = model.paper.cite_key ?? lineage.cite_key;
  return (
    <div className="flex flex-col gap-4">
      <LineageDiagram model={model} citeKey={citeKey} />
      {model.conflicts.length > 0 && (
        <div>
          <h4 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Conflicting results
          </h4>
          <ul className="mt-1.5 flex flex-col gap-1.5" aria-label="Conflicting results">
            {model.conflicts.map((conflict) => (
              <li
                key={`${conflict.other.node_id}|${measurement(conflict.edge)}`}
                className="flex gap-2 rounded-md bg-status-contradicted-soft p-2 text-sm text-status-contradicted"
              >
                <TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                <span>{conflictSentence(conflict, citeKey)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div>
        <h4 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
          {model.chunk?.page_number
            ? `Results in the evidence passage, p. ${model.chunk.page_number}`
            : "Results in the evidence passage"}
        </h4>
        {model.chunkResults.length > 0 ? (
          <ul className="mt-1.5 flex flex-col gap-1" aria-label="Results in the evidence passage">
            {model.chunkResults.map((result) => (
              <li key={result.node_id} className="flex items-baseline justify-between gap-3 text-sm">
                <span className="min-w-0">{measurement(result)}</span>
                <span className="flex shrink-0 items-baseline gap-1.5">
                  {model.conflicting.has(result.node_id) && (
                    <span className="text-xs font-medium text-status-contradicted">in conflict</span>
                  )}
                  <span className="font-mono tabular-nums">{resultValue(result)}</span>
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-1.5 text-sm text-muted-foreground">
            {model.chunk ? "No reported results were extracted from it." : "No evidence passage."}
          </p>
        )}
      </div>
      {model.neighbours.length > 0 && (
        <div>
          <h4 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Related papers
          </h4>
          <ul className="mt-1.5 flex flex-col gap-1" aria-label="Related papers">
            {model.neighbours.map((entry) => (
              <li key={entry.paper.node_id} className="text-sm">
                <span className="font-mono">{entry.paper.cite_key}</span>
                {entry.paper.title && (
                  <span className="text-muted-foreground"> · {entry.paper.title}</span>
                )}
                <span className="block text-xs text-muted-foreground">
                  {entry.relations.map((r) => relationLabel(r, citeKey)).join("; ")}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {lineage.truncated && (
        <p className="text-xs text-muted-foreground">Some neighbours are not shown.</p>
      )}
    </div>
  );
}

const WIDTH = 360;
const ROW = 48;
const FOCUS = { x: 4, width: 132, height: 48 };
const OTHER = { x: 224, width: 132, height: 38 };

function shorten(text: string, length: number): string {
  return text.length > length ? `${text.slice(0, length - 1)}…` : text;
}

/** Focus paper on the left, each related paper on the right, one edge each. */
function LineageDiagram({ model, citeKey }: { model: LineageModel; citeKey: string }) {
  const rows = Math.max(model.neighbours.length, 1);
  const height = rows * ROW + 8;
  const focusY = height / 2;
  const title = useId();
  // Marker IDs must be valid in url(#…); useId's may contain other characters.
  const base = `cg-lineage-${title.replace(/[^A-Za-z0-9_-]/g, "")}`;
  const arrows = { plain: `${base}-arrow`, conflict: `${base}-arrow-conflict` };
  const summary =
    model.neighbours.length === 0
      ? `${citeKey}: no citations or conflicts with other papers in the corpus.`
      : `${citeKey} and ${model.neighbours.length} related papers; the lists below describe them.`;
  return (
    <svg
      viewBox={`0 0 ${WIDTH} ${height}`}
      className="w-full max-w-md text-foreground"
      role="img"
      aria-labelledby={title}
    >
      <title id={title}>{summary}</title>
      <defs>
        <marker id={arrows.plain} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M0,0 L8,4 L0,8 z" className="fill-muted-foreground" />
        </marker>
        <marker id={arrows.conflict} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M0,0 L8,4 L0,8 z" className="fill-status-contradicted" />
        </marker>
      </defs>
      {model.neighbours.map((entry, index) => (
        <Edge
          key={entry.paper.node_id}
          entry={entry}
          index={index}
          focusY={focusY}
          arrows={arrows}
        />
      ))}
      <g>
        <rect
          x={FOCUS.x}
          y={focusY - FOCUS.height / 2}
          width={FOCUS.width}
          height={FOCUS.height}
          rx={8}
          className="fill-card stroke-foreground/50"
          strokeWidth={1.5}
        />
        <text x={FOCUS.x + 10} y={focusY - 4} className="fill-foreground font-mono text-[12px]">
          {shorten(citeKey, 17)}
        </text>
        <text x={FOCUS.x + 10} y={focusY + 13} className="fill-muted-foreground text-[11px]">
          {model.chunk?.page_number ? `cited · evidence p. ${model.chunk.page_number}` : "cited paper"}
        </text>
      </g>
      {model.neighbours.map((entry, index) => {
        const y = index * ROW + 4 + (ROW - OTHER.height) / 2;
        const conflict = entry.conflicts.length > 0;
        const values = entry.conflicts[0];
        return (
          <g key={entry.paper.node_id}>
            <rect
              x={OTHER.x}
              y={y}
              width={OTHER.width}
              height={OTHER.height}
              rx={6}
              className={cn(
                conflict ? "fill-status-contradicted-soft stroke-status-contradicted" : "fill-card stroke-border",
              )}
              strokeWidth={conflict ? 1.5 : 1}
            />
            <text x={OTHER.x + 8} y={y + 15} className="fill-foreground font-mono text-[11px]">
              {shorten(entry.paper.cite_key ?? entry.paper.label, 18)}
            </text>
            <text
              x={OTHER.x + 8}
              y={y + 29}
              className={cn("text-[10px]", conflict ? "fill-status-contradicted" : "fill-muted-foreground")}
            >
              {conflict && values
                ? `${values.otherValue ?? "?"} vs ${values.value ?? "?"}`
                : shorten(relationLabel(entry.relations[0]!, citeKey), 22)}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

function Edge({
  entry,
  index,
  focusY,
  arrows,
}: {
  entry: Neighbour;
  index: number;
  focusY: number;
  arrows: { plain: string; conflict: string };
}) {
  const y = index * ROW + 4 + ROW / 2;
  const x1 = FOCUS.x + FOCUS.width;
  const x2 = OTHER.x;
  const conflict = entry.conflicts.length > 0;
  const mid = (x1 + x2) / 2;
  const path = `M${x1},${focusY} C${mid},${focusY} ${mid},${y} ${x2},${y}`;
  const marker = conflict ? arrows.conflict : arrows.plain;
  // An arrow points from the citing paper to the cited one, and for a conflict
  // from the later paper to the earlier, as in the graph.
  const towardsOther = conflict
    ? entry.conflicts[0]!.edge.target === entry.paper.node_id
    : entry.relations.includes("cites");
  return (
    <path
      d={path}
      fill="none"
      className={conflict ? "stroke-status-contradicted" : "stroke-muted-foreground/60"}
      strokeWidth={conflict ? 1.75 : 1.25}
      strokeDasharray={conflict ? "5 3" : undefined}
      markerEnd={towardsOther ? `url(#${marker})` : undefined}
      markerStart={towardsOther ? undefined : `url(#${marker})`}
    />
  );
}
