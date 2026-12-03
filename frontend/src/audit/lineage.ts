/* What the lineage mini-view shows of a claim's knowledge graph (TDD §9.3,
   W3-08): the cited paper, the evidence passage and the results reported in it,
   and the papers around it, a conflict first. Derived from `ClaimLineage`,
   whose nodes and edges are the typed graph as stored (§5.2). */

import type { ClaimLineage, GraphEdge, GraphNode } from "@/audit/graph";

export interface Conflict {
  edge: GraphEdge;
  /** The other paper. */
  other: GraphNode;
  /** The cited paper's number and the other paper's, as the papers write them. */
  value: string | null;
  otherValue: string | null;
  /** The two results that disagree, when the graph has them (with their pages). */
  result: GraphNode | null;
  otherResult: GraphNode | null;
}

export type Relation = "conflict" | "cites" | "cited-by";

export interface Neighbour {
  paper: GraphNode;
  relations: Relation[];
  conflicts: Conflict[];
}

export interface LineageModel {
  paper: GraphNode | null;
  chunk: GraphNode | null;
  /** The results reported in the evidence passage. */
  chunkResults: GraphNode[];
  conflicts: Conflict[];
  /** Other papers, those in a conflict first, then by cite key. */
  neighbours: Neighbour[];
  /** The node IDs of results that take part in a conflict. */
  conflicting: Set<string>;
}

function findResult(
  nodes: readonly GraphNode[],
  edge: GraphEdge,
  paperId: string | null,
  value: string | null,
): GraphNode | null {
  return (
    nodes.find(
      (node) =>
        node.kind === "METRIC_RESULT" &&
        node.paper_id === paperId &&
        node.method === edge.method &&
        node.dataset === edge.dataset &&
        node.value_text === value,
    ) ?? null
  );
}

export function lineageModel(lineage: ClaimLineage): LineageModel {
  const byId = new Map(lineage.nodes.map((node) => [node.node_id, node]));
  const paper = lineage.paper ? (byId.get(lineage.paper) ?? null) : null;
  const chunk = lineage.chunk ? (byId.get(lineage.chunk) ?? null) : null;
  const chunkResults = lineage.edges
    .filter((edge) => edge.relation === "EXTRACTED_FROM" && edge.target === lineage.chunk)
    .map((edge) => byId.get(edge.source))
    .filter((node): node is GraphNode => node?.kind === "METRIC_RESULT");

  const neighbours = new Map<string, Neighbour>();
  const neighbour = (node: GraphNode) => {
    let entry = neighbours.get(node.node_id);
    if (!entry) {
      entry = { paper: node, relations: [], conflicts: [] };
      neighbours.set(node.node_id, entry);
    }
    return entry;
  };
  const add = (entry: Neighbour, relation: Relation) => {
    if (!entry.relations.includes(relation)) entry.relations.push(relation);
  };

  const conflicts: Conflict[] = [];
  const conflicting = new Set<string>();
  if (paper) {
    for (const edge of lineage.edges) {
      const outgoing = edge.source === paper.node_id;
      if (!outgoing && edge.target !== paper.node_id) continue;
      const other = byId.get(outgoing ? edge.target : edge.source);
      if (other?.kind !== "PAPER") continue;
      if (edge.relation === "CITES") {
        add(neighbour(other), outgoing ? "cites" : "cited-by");
      } else if (edge.relation === "CONTRADICTS") {
        // The edge's `value` is its source paper's number.
        const value = outgoing ? edge.value : edge.other_value;
        const otherValue = outgoing ? edge.other_value : edge.value;
        const conflict: Conflict = {
          edge,
          other,
          value,
          otherValue,
          result: findResult(lineage.nodes, edge, paper.paper_id, value),
          otherResult: findResult(lineage.nodes, edge, other.paper_id, otherValue),
        };
        for (const result of [conflict.result, conflict.otherResult]) {
          if (result) conflicting.add(result.node_id);
        }
        conflicts.push(conflict);
        const entry = neighbour(other);
        add(entry, "conflict");
        entry.conflicts.push(conflict);
      }
    }
  }
  const order = (entry: Neighbour) => (entry.conflicts.length > 0 ? 0 : 1);
  return {
    paper,
    chunk,
    chunkResults,
    conflicts,
    neighbours: [...neighbours.values()].sort(
      (a, b) =>
        order(a) - order(b) || (a.paper.cite_key ?? "").localeCompare(b.paper.cite_key ?? ""),
    ),
    conflicting,
  };
}

/** "TabQuote on QuoteBench (test), exact-match accuracy" */
export function measurement(fields: {
  method: string | null;
  dataset: string | null;
  split: string | null;
  metric: string | null;
}): string {
  const split = fields.split ? ` (${fields.split})` : "";
  return `${fields.method ?? "?"} on ${fields.dataset ?? "?"}${split}, ${fields.metric ?? "?"}`;
}

/** A result's value with its unit: "71.3%", "89.5", "12 ms". */
export function resultValue(node: GraphNode): string {
  const unit = node.unit ?? "";
  return `${node.value_text ?? ""}${unit === "" || unit === "%" ? unit : ` ${unit}`}`;
}

const page = (node: GraphNode | null) => (node?.page_number ? `, p. ${node.page_number}` : "");

/** One sentence for a conflict, the text alternative of its edge. */
export function conflictSentence(conflict: Conflict, citeKey: string): string {
  const what = measurement(conflict.edge);
  return (
    `${conflict.other.cite_key ?? conflict.other.label} reports ${conflict.otherValue ?? "?"}` +
    `${page(conflict.otherResult)} where ${citeKey} reports ${conflict.value ?? "?"}` +
    `${page(conflict.result)}: ${what}.`
  );
}

/** How a neighbour relates to the cited paper, e.g. "cites novak2020". */
export function relationLabel(relation: Relation, citeKey: string): string {
  if (relation === "conflict") return "reports a different value";
  return relation === "cites" ? `cited by ${citeKey}` : `cites ${citeKey}`;
}
