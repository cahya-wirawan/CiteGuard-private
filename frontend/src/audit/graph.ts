/* The knowledge-graph views (TDD §7.1, §9.3; W3-08):
   `GET /api/v1/audits/{run_id}/claims/{claim_id}/lineage` and
   `GET /api/v1/projects/{project_id}/graph`.

   These types mirror `citeguard_contracts.graph`; like `report.ts` they are
   checked by `contracts/tests/test_frontend_types.py`, so change both together.
   A node's `node_id` is `<kind>:<id>` and edges refer to it; the fields a node
   kind does not have are null. */

export type GraphNodeKind = "PAPER" | "CHUNK" | "METHOD" | "DATASET" | "METRIC_RESULT";

export type GraphEdgeRelation =
  | "CONTAINS"
  | "PROPOSES"
  | "EVALUATES"
  | "REPORTED_METRIC"
  | "ON_DATASET"
  | "EXTRACTED_FROM"
  | "CITES"
  | "CONTRADICTS";

export type ExplorerRelation = "CITES" | "CONTRADICTS" | "REPORTED_METRIC";

export interface GraphNode {
  node_id: string;
  kind: GraphNodeKind;
  label: string;
  paper_id: string | null;
  cite_key: string | null;
  title: string | null;
  year: number | null;
  doi: string | null;
  page_number: number | null;
  method: string | null;
  dataset: string | null;
  metric: string | null;
  value_text: string | null;
  unit: string | null;
  split: string | null;
}

export interface GraphEdge {
  source: string;
  target: string;
  relation: GraphEdgeRelation;
  method: string | null;
  dataset: string | null;
  metric: string | null;
  split: string | null;
  value: string | null;
  other_value: string | null;
}

export interface ClaimLineage {
  claim_id: string;
  cite_key: string;
  paper: string | null;
  chunk: string | null;
  graph_conflict_detected: boolean;
  nodes: GraphNode[];
  edges: GraphEdge[];
  truncated: boolean;
}

export interface ProjectGraph {
  project_id: string;
  relations: ExplorerRelation[];
  nodes: GraphNode[];
  edges: GraphEdge[];
  truncated: boolean;
}
