"""Reading the typed knowledge graph for the frontend (TDD §5.2, §9.3; W3-08).

The API only reads the graph the ingest worker writes (`store.py`). Every query
runs as a read transaction (`RoutingControl.READ`), which Neo4j refuses to write
in, and filters on the project's `workspace`, like every query of the store.

* `claim_lineage`: the neighbourhood of one audited claim. Its cited paper (by
  cite key), the evidence chunk (by the verdict's `chunk_id`), the results
  reported in that chunk with their method and dataset, the papers it cites and
  is cited by, and its `CONTRADICTS` edges with, for each, the two results that
  disagree (the edge stores the method, dataset, metric, split and both values,
  which find them again).
* `project_graph`: the project's papers and the relations the explorer asks for:
  `CITES`, `CONTRADICTS`, and `REPORTED_METRIC` (methods, their results and
  datasets, and which paper proposes or evaluates which method).

Both have hard limits, so a large corpus gives a truncated answer, never a slow
one; `truncated` says when something was left out.
"""

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, LiteralString, cast

from citeguard_contracts import (
    ExplorerRelation,
    GraphEdge,
    GraphEdgeRelation,
    GraphNode,
    GraphNodeKind,
)
from neo4j import AsyncDriver, RoutingControl

from app.graph.metrics import name_key

# Lineage: what one claim's neighbourhood may hold.
LINEAGE_RESULTS = 20
LINEAGE_PAPERS = 20
LINEAGE_CONFLICTS = 20
# Explorer: what one project answer may hold.
EXPLORER_PAPERS = 150
EXPLORER_EDGES = 600
EXPLORER_RESULTS = 300

# Properties that are null are never stored, so the optional ones are read from
# the property map: `p.doi` would make Neo4j warn while no paper has a DOI.
_PAPER: LiteralString = "properties(p)"
_RESULT_COLUMNS: LiteralString = (
    "r.result_id AS result_id, r.paper_id AS paper_id, r.name AS metric, "
    "r.value_text AS value_text, properties(r)['unit'] AS unit, "
    "properties(r)['split'] AS split, m.key AS method_key, m.name AS method, "
    "d.key AS dataset_key, d.name AS dataset, properties(d)['version'] AS dataset_version, "
    "c.chunk_id AS chunk_id, c.page_number AS page_number, owner.cite_key AS cite_key, roles"
)
# The results matched by the MATCH before it as `r`, with what a node needs.
_RESULT_RETURN: LiteralString = (
    "MATCH (m:Method {workspace: $workspace})-[:REPORTED_METRIC]->(r) "
    "MATCH (r)-[:ON_DATASET]->(d:Dataset {workspace: $workspace}) "
    "MATCH (r)-[:EXTRACTED_FROM]->(c:Chunk {workspace: $workspace}) "
    "MATCH (owner:Paper {workspace: $workspace, paper_id: r.paper_id}) "
    "OPTIONAL MATCH (owner)-[role:PROPOSES|EVALUATES]->(m) "
    "WITH r, m, d, c, owner, collect(DISTINCT type(role)) AS roles "
    "RETURN " + _RESULT_COLUMNS + " ORDER BY r.paper_id, r.result_id"
)


def paper_node_id(paper_id: str | uuid.UUID) -> str:
    return f"paper:{paper_id}"


def _node(kind: GraphNodeKind, node_id: str, label: str, **fields: Any) -> GraphNode:
    values: dict[str, Any] = dict.fromkeys(
        (
            "paper_id",
            "cite_key",
            "title",
            "year",
            "doi",
            "page_number",
            "method",
            "dataset",
            "metric",
            "value_text",
            "unit",
            "split",
        )
    )
    values.update(fields)
    return GraphNode(node_id=node_id, kind=kind, label=label, **values)


def _edge(
    source: str, target: str, relation: GraphEdgeRelation, props: Mapping[str, Any] | None = None
) -> GraphEdge:
    values = {
        key: (props or {}).get(key)
        for key in ("method", "dataset", "metric", "split", "value", "other_value")
    }
    return GraphEdge(source=source, target=target, relation=relation, **values)


def _paper(row: Mapping[str, Any]) -> GraphNode:
    return _node(
        "PAPER",
        paper_node_id(row["paper_id"]),
        row["cite_key"],
        paper_id=row["paper_id"],
        cite_key=row["cite_key"],
        title=row.get("title"),
        year=row.get("year"),
        doi=row.get("doi"),
    )


def _chunk(chunk_id: str, page: int, paper_id: str, cite_key: str | None) -> GraphNode:
    return _node(
        "CHUNK",
        f"chunk:{chunk_id}",
        f"p. {page}",
        paper_id=paper_id,
        cite_key=cite_key,
        page_number=page,
    )


@dataclass
class _Builder:
    """Nodes and edges, each kept once, in the order first added."""

    nodes: dict[str, GraphNode] = field(default_factory=dict)
    edges: dict[tuple[str, str, str], GraphEdge] = field(default_factory=dict)

    def node(self, node: GraphNode) -> str:
        self.nodes.setdefault(node.node_id, node)
        return node.node_id

    def edge(self, edge: GraphEdge) -> None:
        self.edges.setdefault((edge.source, edge.target, edge.relation), edge)

    def result(self, row: Mapping[str, Any]) -> str:
        """A result with its method, dataset and chunk, and the edges joining them."""
        paper = paper_node_id(row["paper_id"])
        unit = row["unit"] or ""
        result = self.node(
            _node(
                "METRIC_RESULT",
                f"result:{row['result_id']}",
                f"{row['value_text']}{unit if unit in ('%', '') else ' ' + unit}",
                paper_id=row["paper_id"],
                cite_key=row["cite_key"],
                page_number=row["page_number"],
                method=row["method"],
                dataset=row["dataset"],
                metric=row["metric"],
                value_text=row["value_text"],
                unit=row["unit"],
                split=row["split"],
            )
        )
        method = self.node(
            _node("METHOD", f"method:{row['method_key']}", row["method"], method=row["method"])
        )
        dataset_label = " ".join(v for v in (row["dataset"], row["dataset_version"]) if v)
        dataset = self.node(
            _node("DATASET", f"dataset:{row['dataset_key']}", dataset_label, dataset=row["dataset"])
        )
        chunk = self.node(
            _chunk(row["chunk_id"], row["page_number"], row["paper_id"], row["cite_key"])
        )
        self.edge(_edge(method, result, "REPORTED_METRIC"))
        self.edge(_edge(result, dataset, "ON_DATASET"))
        self.edge(_edge(result, chunk, "EXTRACTED_FROM"))
        if paper in self.nodes:
            self.edge(_edge(paper, chunk, "CONTAINS"))
            for role in sorted(row["roles"]):
                self.edge(_edge(paper, method, cast(GraphEdgeRelation, role)))
        return result

    def lists(self) -> tuple[list[GraphNode], list[GraphEdge]]:
        # An edge whose end was left out by a limit is left out too.
        edges = [
            e for e in self.edges.values() if e.source in self.nodes and e.target in self.nodes
        ]
        return list(self.nodes.values()), edges


@dataclass(frozen=True)
class Lineage:
    paper: str | None
    chunk: str | None
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool


@dataclass(frozen=True)
class Subgraph:
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool


class GraphViews:
    def __init__(self, driver: AsyncDriver, database: str | None = None) -> None:
        self.driver = driver
        self.database = database

    async def _read(self, query: LiteralString, **params: Any) -> list[dict[str, Any]]:
        records, _, _ = await self.driver.execute_query(
            query, params, routing_=RoutingControl.READ, database_=self.database
        )
        return [record.data() for record in records]

    async def claim_lineage(self, workspace: str, cite_key: str, chunk_id: str | None) -> Lineage:
        papers = await self._read(
            "MATCH (p:Paper {workspace: $workspace, cite_key: $cite_key}) "
            "RETURN " + _PAPER + " AS paper ORDER BY p.paper_id LIMIT 1",
            workspace=workspace,
            cite_key=cite_key,
        )
        if not papers:
            return Lineage(None, None, [], [], False)
        graph = _Builder()
        cited = papers[0]["paper"]
        paper = graph.node(_paper(cited))
        paper_id: str = cited["paper_id"]
        truncated = False

        chunk: str | None = None
        if chunk_id is not None:
            chunks = await self._read(
                "MATCH (:Paper {workspace: $workspace, paper_id: $paper_id})-[:CONTAINS]->"
                "(c:Chunk {workspace: $workspace, chunk_id: $chunk_id}) "
                "RETURN c.page_number AS page_number",
                workspace=workspace,
                paper_id=paper_id,
                chunk_id=chunk_id,
            )
            if chunks:
                chunk = graph.node(
                    _chunk(chunk_id, chunks[0]["page_number"], paper_id, cited["cite_key"])
                )
                graph.edge(_edge(paper, chunk, "CONTAINS"))
                results = await self._read(
                    "MATCH (r:MetricResult {workspace: $workspace})-[:EXTRACTED_FROM]->"
                    "(:Chunk {workspace: $workspace, chunk_id: $chunk_id}) "
                    "WITH r ORDER BY r.result_id LIMIT $limit " + _RESULT_RETURN,
                    workspace=workspace,
                    chunk_id=chunk_id,
                    limit=LINEAGE_RESULTS + 1,
                )
                truncated |= len(results) > LINEAGE_RESULTS
                for row in results[:LINEAGE_RESULTS]:
                    graph.result(row)

        citations = await self._read(
            "MATCH (p:Paper {workspace: $workspace, paper_id: $paper_id})"
            "-[e:CITES]-(q:Paper {workspace: $workspace}) "
            "RETURN startNode(e) = p AS outgoing, properties(q) AS other "
            "ORDER BY q.cite_key LIMIT $limit",
            workspace=workspace,
            paper_id=paper_id,
            limit=LINEAGE_PAPERS + 1,
        )
        truncated |= len(citations) > LINEAGE_PAPERS
        for row in citations[:LINEAGE_PAPERS]:
            other = graph.node(_paper(row["other"]))
            source, target = (paper, other) if row["outgoing"] else (other, paper)
            graph.edge(_edge(source, target, "CITES"))

        conflicts = await self._read(
            "MATCH (p:Paper {workspace: $workspace, paper_id: $paper_id})"
            "-[e:CONTRADICTS]-(q:Paper {workspace: $workspace}) "
            "RETURN startNode(e) = p AS outgoing, properties(e) AS props, "
            "properties(q) AS other "
            "ORDER BY q.cite_key, e.method, e.dataset, e.metric LIMIT $limit",
            workspace=workspace,
            paper_id=paper_id,
            limit=LINEAGE_CONFLICTS + 1,
        )
        truncated |= len(conflicts) > LINEAGE_CONFLICTS
        for row in conflicts[:LINEAGE_CONFLICTS]:
            graph.node(_paper(row["other"]))
            props: dict[str, Any] = row["props"]
            source_id, target_id = (
                (paper_id, row["other"]["paper_id"])
                if row["outgoing"]
                else (row["other"]["paper_id"], paper_id)
            )
            source, target = paper_node_id(source_id), paper_node_id(target_id)
            graph.edge(_edge(source, target, "CONTRADICTS", props))
            # The two results that disagree: the source paper's `value` and the
            # target paper's `other_value`.
            for owner, value in ((source_id, props["value"]), (target_id, props["other_value"])):
                for result in await self._conflicting_results(workspace, owner, props, value):
                    graph.result(result)
        nodes, edges = graph.lists()
        return Lineage(paper, chunk, nodes, edges, truncated)

    async def _conflicting_results(
        self, workspace: str, paper_id: str, props: Mapping[str, Any], value: str
    ) -> list[dict[str, Any]]:
        return await self._read(
            "MATCH (:Method {workspace: $workspace, name: $method})-[:REPORTED_METRIC]->"
            "(r:MetricResult {workspace: $workspace, paper_id: $paper_id, name_key: $metric, "
            "split_key: $split, value_text: $value})"
            "-[:ON_DATASET]->(:Dataset {workspace: $workspace, name: $dataset}) "
            "WITH r ORDER BY r.result_id LIMIT 2 " + _RESULT_RETURN,
            workspace=workspace,
            paper_id=paper_id,
            method=props["method"],
            dataset=props["dataset"],
            metric=name_key(props["metric"]),
            split=name_key(props.get("split") or ""),
            value=value,
        )

    async def project_graph(
        self, workspace: str, relations: Iterable[ExplorerRelation]
    ) -> Subgraph:
        wanted = set(relations)
        graph = _Builder()
        papers = await self._read(
            "MATCH (p:Paper {workspace: $workspace}) "
            "RETURN " + _PAPER + " AS paper ORDER BY p.cite_key LIMIT $limit",
            workspace=workspace,
            limit=EXPLORER_PAPERS + 1,
        )
        truncated = len(papers) > EXPLORER_PAPERS
        for row in papers[:EXPLORER_PAPERS]:
            graph.node(_paper(row["paper"]))
        edge_rows: list[dict[str, Any]] = []
        if "CITES" in wanted:
            edge_rows += await self._paper_edges(workspace, "CITES")
        if "CONTRADICTS" in wanted:
            edge_rows += await self._paper_edges(workspace, "CONTRADICTS")
        truncated |= len(edge_rows) > EXPLORER_EDGES
        for row in edge_rows[:EXPLORER_EDGES]:
            graph.edge(
                _edge(
                    paper_node_id(row["source"]),
                    paper_node_id(row["target"]),
                    row["relation"],
                    row["props"],
                )
            )
        if "REPORTED_METRIC" in wanted:
            results = await self._read(
                "MATCH (r:MetricResult {workspace: $workspace}) "
                "WITH r ORDER BY r.paper_id, r.result_id LIMIT $limit " + _RESULT_RETURN,
                workspace=workspace,
                limit=EXPLORER_RESULTS + 1,
            )
            truncated |= len(results) > EXPLORER_RESULTS
            for row in results[:EXPLORER_RESULTS]:
                if paper_node_id(row["paper_id"]) in graph.nodes:
                    graph.result(row)
        nodes, edges = graph.lists()
        return Subgraph(nodes, edges, truncated)

    async def _paper_edges(
        self, workspace: str, relation: GraphEdgeRelation
    ) -> list[dict[str, Any]]:
        query: LiteralString = (
            "MATCH (a:Paper {workspace: $workspace})-[e:CITES]->(b:Paper {workspace: $workspace}) "
            if relation == "CITES"
            else "MATCH (a:Paper {workspace: $workspace})-[e:CONTRADICTS]->"
            "(b:Paper {workspace: $workspace}) "
        )
        return await self._read(
            query + "RETURN a.paper_id AS source, b.paper_id AS target, type(e) AS relation, "
            "properties(e) AS props ORDER BY a.cite_key, b.cite_key LIMIT $limit",
            workspace=workspace,
            limit=EXPLORER_EDGES + 1,
        )
