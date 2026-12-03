/* The knowledge-graph explorer (TDD §9.3, W3-08): the project's papers on a
   ring, the methods they report results for inside it, and the relations the
   reader filters on: citations, conflicting results, reported results. A node
   is a button: selecting it highlights its edges and lists its relations. The
   relation table below the drawing carries every fact as text, so neither the
   drawing nor its colours are needed to read the graph. */

import { Network, TriangleAlert } from "lucide-react";
import { type KeyboardEvent, useId, useMemo, useState } from "react";

import type { ExplorerRelation, GraphEdge, GraphNode, ProjectGraph } from "@/audit/graph";
import { measurement, resultValue } from "@/audit/lineage";
import { EmptyState } from "@/components/states";
import { cn } from "@/lib/utils";

export const RELATION_FILTERS: { relation: ExplorerRelation; label: string }[] = [
  { relation: "CITES", label: "Citations" },
  { relation: "CONTRADICTS", label: "Conflicts" },
  { relation: "REPORTED_METRIC", label: "Reported results" },
];

const WIDTH = 720;
const HEIGHT = 520;
const CENTRE = { x: WIDTH / 2, y: HEIGHT / 2 };
const PAPER_RING = 200;
const METHOD_RING = 92;
const PAPER_RADIUS = 9;
const METHOD_RADIUS = 7;

interface Point {
  x: number;
  y: number;
  angle: number;
}

function ring(count: number, radius: number): Point[] {
  return Array.from({ length: count }, (_, index) => {
    const angle = -Math.PI / 2 + (2 * Math.PI * index) / Math.max(count, 1);
    return {
      x: CENTRE.x + radius * Math.cos(angle),
      y: CENTRE.y + radius * Math.sin(angle),
      angle,
    };
  });
}

/** The edges a set of filters shows; results themselves are listed, not drawn. */
function shown(edge: GraphEdge, relations: ReadonlySet<ExplorerRelation>): boolean {
  if (edge.relation === "CITES" || edge.relation === "CONTRADICTS") {
    return relations.has(edge.relation);
  }
  return (
    relations.has("REPORTED_METRIC") &&
    (edge.relation === "PROPOSES" || edge.relation === "EVALUATES")
  );
}

function label(node: GraphNode): string {
  return node.kind === "PAPER" ? (node.cite_key ?? node.label) : node.label;
}

function edgeSentence(edge: GraphEdge, byId: Map<string, GraphNode>): string {
  const source = byId.get(edge.source);
  const target = byId.get(edge.target);
  const a = source ? label(source) : "?";
  const b = target ? label(target) : "?";
  switch (edge.relation) {
    case "CITES":
      return `${a} cites ${b}.`;
    case "CONTRADICTS":
      return `${a} reports ${edge.value ?? "?"} where ${b} reports ${edge.other_value ?? "?"}: ${measurement(edge)}.`;
    case "PROPOSES":
      return `${a} proposes ${b}.`;
    case "EVALUATES":
      return `${a} evaluates ${b}.`;
    default:
      return `${a} ${edge.relation.toLowerCase()} ${b}.`;
  }
}

export interface GraphExplorerProps {
  graph: ProjectGraph;
  relations: readonly ExplorerRelation[];
  onRelationsChange: (relations: ExplorerRelation[]) => void;
}

export function GraphExplorer({ graph, relations, onRelationsChange }: GraphExplorerProps) {
  const active = useMemo(() => new Set(relations), [relations]);
  const [selected, setSelected] = useState<string | null>(null);
  const markerBase = `cg-explorer-${useId().replace(/[^A-Za-z0-9_-]/g, "")}`;

  const byId = useMemo(() => new Map(graph.nodes.map((n) => [n.node_id, n])), [graph.nodes]);
  const papers = graph.nodes.filter((n) => n.kind === "PAPER");
  const methods = active.has("REPORTED_METRIC") ? graph.nodes.filter((n) => n.kind === "METHOD") : [];
  const positions = new Map<string, Point>();
  ring(papers.length, PAPER_RING).forEach((p, i) => positions.set(papers[i]!.node_id, p));
  ring(methods.length, METHOD_RING).forEach((p, i) => positions.set(methods[i]!.node_id, p));
  const edges = graph.edges.filter(
    (edge) => shown(edge, active) && positions.has(edge.source) && positions.has(edge.target),
  );
  const counts = Object.fromEntries(
    RELATION_FILTERS.map(({ relation }) => [
      relation,
      graph.edges.filter((edge) => shown(edge, new Set([relation]))).length,
    ]),
  ) as Record<ExplorerRelation, number>;
  const selectedNode = selected ? (byId.get(selected) ?? null) : null;
  const touches = (edge: GraphEdge) => edge.source === selected || edge.target === selected;

  const toggle = (relation: ExplorerRelation) =>
    onRelationsChange(
      RELATION_FILTERS.map((f) => f.relation).filter((r) =>
        r === relation ? !active.has(r) : active.has(r),
      ),
    );
  const select = (nodeId: string) => setSelected(selected === nodeId ? null : nodeId);
  const onKey = (nodeId: string) => (event: KeyboardEvent) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      select(nodeId);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Relations shown">
        {RELATION_FILTERS.map(({ relation, label: name }) => (
          <button
            key={relation}
            type="button"
            aria-pressed={active.has(relation)}
            onClick={() => toggle(relation)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-sm outline-none transition-colors focus-visible:ring-[3px] focus-visible:ring-ring",
              active.has(relation)
                ? relation === "CONTRADICTS"
                  ? "border-status-contradicted/50 bg-status-contradicted-soft text-status-contradicted"
                  : "border-foreground/30 bg-card"
                : "text-muted-foreground hover:bg-accent",
            )}
          >
            {relation === "CONTRADICTS" && <TriangleAlert className="size-3.5" aria-hidden />}
            {name}
            <span className="font-mono text-xs tabular-nums">{counts[relation]}</span>
          </button>
        ))}
        {graph.truncated && (
          <span className="text-xs text-muted-foreground">
            The corpus is large; part of it is not shown.
          </span>
        )}
      </div>

      {papers.length === 0 ? (
        <EmptyState icon={Network} title="The knowledge graph is empty">
          No paper of this project is in the knowledge graph yet. Papers appear here once they are
          indexed.
        </EmptyState>
      ) : (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_18rem]">
          <svg
            viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
            className="w-full rounded-xl border bg-card"
            aria-label={`Knowledge graph: ${papers.length} papers, ${edges.length} relations shown; the table below lists them`}
            role="group"
          >
            <defs>
              {(["plain", "conflict", "method"] as const).map((kind) => (
                <marker
                  key={kind}
                  id={`${markerBase}-${kind}`}
                  viewBox="0 0 8 8"
                  refX="7"
                  refY="4"
                  markerWidth="6"
                  markerHeight="6"
                  orient="auto"
                >
                  <path
                    d="M0,0 L8,4 L0,8 z"
                    className={
                      kind === "conflict"
                        ? "fill-status-contradicted"
                        : kind === "method"
                          ? "fill-status-cached"
                          : "fill-muted-foreground"
                    }
                  />
                </marker>
              ))}
            </defs>
            {edges.map((edge) => {
              const from = positions.get(edge.source)!;
              const to = positions.get(edge.target)!;
              const dx = to.x - from.x;
              const dy = to.y - from.y;
              const length = Math.hypot(dx, dy) || 1;
              const toMethod = edge.relation === "PROPOSES" || edge.relation === "EVALUATES";
              const end = toMethod ? METHOD_RADIUS + 3 : PAPER_RADIUS + 3;
              const x1 = from.x + (dx / length) * (PAPER_RADIUS + 2);
              const y1 = from.y + (dy / length) * (PAPER_RADIUS + 2);
              const x2 = to.x - (dx / length) * end;
              const y2 = to.y - (dy / length) * end;
              // A conflict bends away from a citation between the same papers.
              const bend = edge.relation === "CONTRADICTS" ? 28 : 0;
              const cx = (x1 + x2) / 2 - (dy / length) * bend;
              const cy = (y1 + y2) / 2 + (dx / length) * bend;
              const dim = selected !== null && !touches(edge);
              const kind = edge.relation === "CONTRADICTS" ? "conflict" : toMethod ? "method" : "plain";
              return (
                <path
                  key={`${edge.source}|${edge.target}|${edge.relation}`}
                  d={`M${x1},${y1} Q${cx},${cy} ${x2},${y2}`}
                  fill="none"
                  markerEnd={`url(#${markerBase}-${kind})`}
                  strokeWidth={edge.relation === "CONTRADICTS" ? 2 : 1.25}
                  strokeDasharray={
                    edge.relation === "CONTRADICTS" ? "6 4" : edge.relation === "EVALUATES" ? "2 3" : undefined
                  }
                  className={cn(
                    edge.relation === "CONTRADICTS"
                      ? "stroke-status-contradicted"
                      : toMethod
                        ? "stroke-status-cached/70"
                        : "stroke-muted-foreground/70",
                    dim && "opacity-25",
                  )}
                />
              );
            })}
            {[...papers, ...methods].map((node) => {
              const point = positions.get(node.node_id)!;
              const paper = node.kind === "PAPER";
              const right = Math.cos(point.angle) >= -0.01;
              const radius = paper ? PAPER_RADIUS : METHOD_RADIUS;
              const isSelected = node.node_id === selected;
              const dim =
                selected !== null && !isSelected && !edges.some((e) => touches(e) && (e.source === node.node_id || e.target === node.node_id));
              const conflicted = paper && edges.some((e) => e.relation === "CONTRADICTS" && (e.source === node.node_id || e.target === node.node_id));
              return (
                <g
                  key={node.node_id}
                  role="button"
                  tabIndex={0}
                  aria-pressed={isSelected}
                  aria-label={`${label(node)}, ${paper ? "paper" : "method"}${conflicted ? ", in a conflict" : ""}`}
                  onClick={() => select(node.node_id)}
                  onKeyDown={onKey(node.node_id)}
                  className={cn("cursor-pointer outline-none [&:focus-visible>circle]:stroke-ring [&:focus-visible>circle]:stroke-[4]", dim && "opacity-30")}
                >
                  {paper ? (
                    <circle
                      cx={point.x}
                      cy={point.y}
                      r={radius}
                      strokeWidth={isSelected ? 3 : 1.5}
                      className={cn(
                        conflicted ? "fill-status-contradicted-soft stroke-status-contradicted" : "fill-card stroke-foreground/60",
                      )}
                    />
                  ) : (
                    <circle
                      cx={point.x}
                      cy={point.y}
                      r={radius}
                      strokeWidth={isSelected ? 3 : 1.5}
                      className="fill-status-cached-soft stroke-status-cached"
                    />
                  )}
                  <text
                    // A method's label faces the centre: its edges come from the
                    // papers on the outer ring.
                    x={paper ? point.x + (right ? 1 : -1) * (radius + 6) : point.x}
                    y={
                      paper
                        ? point.y + 4
                        : Math.sin(point.angle) < 0
                          ? point.y + radius + 14
                          : point.y - radius - 6
                    }
                    textAnchor={paper ? (right ? "start" : "end") : "middle"}
                    // A halo in the canvas colour keeps edges from crossing the label.
                    strokeWidth={4}
                    strokeLinejoin="round"
                    className={cn(
                      "stroke-card [paint-order:stroke]",
                      paper ? "fill-foreground font-mono text-[12px]" : "fill-status-cached text-[11px]",
                      isSelected && "font-semibold",
                    )}
                  >
                    {label(node)}
                  </text>
                </g>
              );
            })}
          </svg>
          <aside aria-label="Selection" className="rounded-xl border bg-card p-4 text-sm">
            {selectedNode ? (
              <NodeDetails node={selectedNode} graph={graph} byId={byId} active={active} />
            ) : (
              <div className="flex flex-col gap-2 text-muted-foreground">
                <Network className="size-5" aria-hidden />
                <p>Select a paper or a method to see its relations.</p>
                <p className="text-xs">
                  Arrows point from the citing paper to the cited one, and from the later paper
                  to the earlier in a conflict. Dashed: conflicting results; dotted: an evaluated
                  method.
                </p>
              </div>
            )}
          </aside>
        </div>
      )}

      {edges.length > 0 && (
        <div className="overflow-x-auto rounded-xl border bg-card">
          <table className="w-full text-left text-sm">
            <caption className="px-4 pt-3 text-left text-xs font-medium tracking-wide text-muted-foreground uppercase">
              Relations shown
            </caption>
            <thead>
              <tr className="text-xs text-muted-foreground">
                <th scope="col" className="px-4 py-2 font-medium">Relation</th>
                <th scope="col" className="px-4 py-2 font-medium">Description</th>
              </tr>
            </thead>
            <tbody>
              {edges.map((edge) => (
                <tr
                  key={`${edge.source}|${edge.target}|${edge.relation}`}
                  className={cn("border-t", selected !== null && touches(edge) && "bg-accent/60")}
                >
                  <td className="px-4 py-2 font-mono text-xs whitespace-nowrap">
                    {edge.relation === "CONTRADICTS" ? (
                      <span className="inline-flex items-center gap-1 text-status-contradicted">
                        <TriangleAlert className="size-3" aria-hidden />
                        CONTRADICTS
                      </span>
                    ) : (
                      edge.relation
                    )}
                  </td>
                  <td className="px-4 py-2">{edgeSentence(edge, byId)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function NodeDetails({
  node,
  graph,
  byId,
  active,
}: {
  node: GraphNode;
  graph: ProjectGraph;
  byId: Map<string, GraphNode>;
  active: ReadonlySet<ExplorerRelation>;
}) {
  const related = graph.edges.filter(
    (edge) => shown(edge, active) && (edge.source === node.node_id || edge.target === node.node_id),
  );
  // Results: a paper's own, or a method's from every paper.
  const results = active.has("REPORTED_METRIC")
    ? graph.nodes.filter(
        (n) =>
          n.kind === "METRIC_RESULT" &&
          (node.kind === "PAPER"
            ? n.paper_id === node.paper_id
            : graph.edges.some(
                (e) =>
                  e.relation === "REPORTED_METRIC" && e.source === node.node_id && e.target === n.node_id,
              )),
      )
    : [];
  return (
    <div className="flex flex-col gap-3">
      <div>
        <p className="font-mono">{label(node)}</p>
        {node.title && <p className="mt-0.5 font-serif text-base leading-snug">{node.title}</p>}
        <p className="text-xs text-muted-foreground">
          {node.kind === "PAPER" ? `Paper${node.year ? `, ${node.year}` : ""}` : "Method"}
        </p>
      </div>
      {related.length > 0 && (
        <ul className="flex flex-col gap-1.5" aria-label="Relations of the selection">
          {related.map((edge) => (
            <li
              key={`${edge.source}|${edge.target}|${edge.relation}`}
              className={edge.relation === "CONTRADICTS" ? "text-status-contradicted" : undefined}
            >
              {edgeSentence(edge, byId)}
            </li>
          ))}
        </ul>
      )}
      {results.length > 0 && (
        <div>
          <p className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Reported results
          </p>
          <ul className="mt-1 flex flex-col gap-1" aria-label="Reported results">
            {results.map((result) => (
              <li key={result.node_id} className="flex items-baseline justify-between gap-2">
                <span className="min-w-0">
                  {node.kind === "PAPER" ? measurement(result) : `${result.cite_key}: ${measurement(result)}`}
                  {result.page_number ? `, p. ${result.page_number}` : ""}
                </span>
                <span className="font-mono tabular-nums">{resultValue(result)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {related.length === 0 && results.length === 0 && (
        <p className="text-muted-foreground">No relations of the kinds shown.</p>
      )}
    </div>
  );
}
