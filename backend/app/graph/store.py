"""The typed bibliographic and empirical graph in Neo4j (TDD §5.2).

Every node carries the project's `workspace` (its `lightrag_workspace`), every
uniqueness constraint includes it, and every query filters on it: two projects that
upload the same paper get two disjoint subgraphs. The nodes have no workspace label,
so LightRAG, which finds its own entities by that label, never sees them.

    (:Paper {workspace, paper_id, project_id, doc_sha256, cite_key, title, year, doi})
    (:Chunk {workspace, chunk_id, paper_id, page_number, chunk_index})
    (:Method {workspace, key, name, family})
    (:Dataset {workspace, key, name, version})
    (:MetricResult {workspace, result_id, paper_id, name, name_key, value, value_text,
                    unit, split, split_key})

    (Paper)-[:CONTAINS]->(Chunk)
    (Paper)-[:PROPOSES|EVALUATES]->(Method)-[:REPORTED_METRIC]->(MetricResult)
    (MetricResult)-[:ON_DATASET]->(Dataset)
    (MetricResult)-[:EXTRACTED_FROM]->(Chunk)
    (Paper)-[:CITES]->(Paper)
    (Paper)-[:CONTRADICTS {method, dataset, metric, split, value, other_value}]->(Paper)

`Method` and `Dataset` nodes are shared by the papers of one project (matched on
`name_key`), which is what lets a query compare two papers' numbers.
"""

import hashlib
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, LiteralString

from neo4j import AsyncDriver, AsyncManagedTransaction

from app.graph.metrics import MetricFact, name_key

CONSTRAINTS: tuple[LiteralString, ...] = (
    "CREATE CONSTRAINT paper_key IF NOT EXISTS "
    "FOR (n:Paper) REQUIRE (n.workspace, n.paper_id) IS UNIQUE",
    "CREATE CONSTRAINT chunk_key IF NOT EXISTS "
    "FOR (n:Chunk) REQUIRE (n.workspace, n.chunk_id) IS UNIQUE",
    "CREATE CONSTRAINT method_key IF NOT EXISTS "
    "FOR (n:Method) REQUIRE (n.workspace, n.key) IS UNIQUE",
    "CREATE CONSTRAINT dataset_key IF NOT EXISTS "
    "FOR (n:Dataset) REQUIRE (n.workspace, n.key) IS UNIQUE",
    "CREATE CONSTRAINT metric_result_key IF NOT EXISTS "
    "FOR (n:MetricResult) REQUIRE (n.workspace, n.result_id) IS UNIQUE",
)


@dataclass(frozen=True)
class PaperNode:
    paper_id: uuid.UUID
    project_id: uuid.UUID
    doc_sha256: str
    cite_key: str
    title: str | None
    year: int | None
    doi: str | None


@dataclass(frozen=True)
class ChunkNode:
    chunk_id: uuid.UUID
    page_number: int
    chunk_index: int


def dataset_key(name: str, version: str | None) -> str:
    return f"{name_key(name)}|{name_key(version or '')}"


def _result_rows(
    paper_id: str, chunk_ids: dict[int, str], facts: Iterable[MetricFact]
) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for fact in facts:
        chunk_id = chunk_ids.get(fact.chunk_index)
        if chunk_id is None:
            continue
        row: dict[str, Any] = {
            "chunk_id": chunk_id,
            "role": fact.role,
            "method": fact.method,
            "method_key": name_key(fact.method),
            "dataset": fact.dataset,
            "dataset_version": fact.dataset_version,
            "dataset_key": dataset_key(fact.dataset, fact.dataset_version),
            "name": fact.metric,
            "name_key": name_key(fact.metric),
            "value": fact.value,
            "value_text": fact.value_text,
            "unit": fact.unit,
            "split": fact.split,
            "split_key": name_key(fact.split or ""),
        }
        identity = "|".join(
            str(row[key])
            for key in ("chunk_id", "method_key", "dataset_key", "name_key", "split_key")
        )
        row["result_id"] = hashlib.sha256(
            f"{paper_id}|{identity}|{fact.value_text}".encode()
        ).hexdigest()
        # The same record extracted twice from one chunk is one result.
        rows[row["result_id"]] = row
    return list(rows.values())


def disagree(value: str, other: str) -> bool:
    """Two reported values differ beyond the rounding of the less precise one."""
    places = min(_decimals(value), _decimals(other))
    quantum = Decimal(1).scaleb(-places)
    return Decimal(value).quantize(quantum, ROUND_HALF_UP) != Decimal(other).quantize(
        quantum, ROUND_HALF_UP
    )


def _decimals(value: str) -> int:
    return len(value.partition(".")[2])


async def _write_paper(
    tx: AsyncManagedTransaction,
    workspace: str,
    paper: dict[str, Any],
    chunks: list[dict[str, Any]],
    results: list[dict[str, Any]],
) -> None:
    params = {"workspace": workspace, "paper_id": paper["paper_id"]}
    await tx.run(
        "MERGE (p:Paper {workspace: $workspace, paper_id: $paper_id}) "
        "SET p.project_id = $project_id, p.doc_sha256 = $doc_sha256, "
        "p.cite_key = $cite_key, p.title = $title, p.year = $year, p.doi = $doi",
        workspace=workspace,
        **paper,
    )
    # A retry replaces what an earlier attempt wrote.
    await tx.run(
        "MATCH (n:Chunk|MetricResult {workspace: $workspace, paper_id: $paper_id}) DETACH DELETE n",
        params,
    )
    await tx.run(
        "MATCH (:Paper {workspace: $workspace, paper_id: $paper_id})-[e:PROPOSES|EVALUATES]->() "
        "DELETE e",
        params,
    )
    await tx.run(
        "MATCH (p:Paper {workspace: $workspace, paper_id: $paper_id}) "
        "UNWIND $chunks AS c "
        "CREATE (p)-[:CONTAINS]->(:Chunk {workspace: $workspace, chunk_id: c.chunk_id, "
        "paper_id: $paper_id, page_number: c.page_number, chunk_index: c.chunk_index})",
        params,
        chunks=chunks,
    )
    await tx.run(
        "UNWIND $results AS r "
        "MATCH (c:Chunk {workspace: $workspace, chunk_id: r.chunk_id}) "
        "MERGE (m:Method {workspace: $workspace, key: r.method_key}) "
        "  ON CREATE SET m.name = r.method, m.family = null "
        "MERGE (d:Dataset {workspace: $workspace, key: r.dataset_key}) "
        "  ON CREATE SET d.name = r.dataset, d.version = r.dataset_version "
        "CREATE (m)-[:REPORTED_METRIC]->(x:MetricResult {workspace: $workspace, "
        "  result_id: r.result_id, paper_id: $paper_id, name: r.name, name_key: r.name_key, "
        "  value: r.value, value_text: r.value_text, unit: r.unit, split: r.split, "
        "  split_key: r.split_key})-[:ON_DATASET]->(d) "
        "CREATE (x)-[:EXTRACTED_FROM]->(c)",
        params,
        results=results,
    )
    for role, query in (
        (
            "proposes",
            "MATCH (p:Paper {workspace: $workspace, paper_id: $paper_id}) "
            "UNWIND $keys AS key MATCH (m:Method {workspace: $workspace, key: key}) "
            "MERGE (p)-[:PROPOSES]->(m)",
        ),
        (
            "evaluates",
            "MATCH (p:Paper {workspace: $workspace, paper_id: $paper_id}) "
            "UNWIND $keys AS key MATCH (m:Method {workspace: $workspace, key: key}) "
            "MERGE (p)-[:EVALUATES]->(m)",
        ),
    ):
        keys = sorted({r["method_key"] for r in results if r["role"] == role})
        await tx.run(query, params, keys=keys)
    # Methods and datasets that no result of any paper refers to any more.
    await tx.run(
        "MATCH (n:Method|Dataset {workspace: $workspace}) "
        "WHERE NOT (n)<-[:ON_DATASET]-() AND NOT (n)-[:REPORTED_METRIC]->() "
        "DETACH DELETE n",
        workspace=workspace,
    )


async def _set_citations(
    tx: AsyncManagedTransaction,
    workspace: str,
    paper_id: str,
    cites: list[str],
    cited_by: list[str],
) -> None:
    params = {"workspace": workspace, "paper_id": paper_id}
    await tx.run(
        "MATCH (:Paper {workspace: $workspace, paper_id: $paper_id})-[c:CITES]->() DELETE c",
        params,
    )
    await tx.run(
        "MATCH (p:Paper {workspace: $workspace, paper_id: $paper_id}) "
        "UNWIND $ids AS id MATCH (q:Paper {workspace: $workspace, paper_id: id}) "
        "MERGE (p)-[:CITES]->(q)",
        params,
        ids=cites,
    )
    await tx.run(
        "MATCH (p:Paper {workspace: $workspace, paper_id: $paper_id}) "
        "UNWIND $ids AS id MATCH (q:Paper {workspace: $workspace, paper_id: id}) "
        "MERGE (q)-[:CITES]->(p)",
        params,
        ids=cited_by,
    )


async def _refresh_contradictions(tx: AsyncManagedTransaction, workspace: str) -> int:
    result = await tx.run(
        "MATCH (m:Method {workspace: $workspace})-[:REPORTED_METRIC]->(r:MetricResult)"
        "-[:ON_DATASET]->(d:Dataset) "
        "RETURN m.key AS method_key, m.name AS method, d.key AS dataset_key, "
        "d.name AS dataset, r.name_key AS name_key, r.name AS metric, "
        "r.split_key AS split_key, r.split AS split, r.value_text AS value_text, "
        "r.paper_id AS paper_id "
        "ORDER BY r.paper_id, r.result_id",
        workspace=workspace,
    )
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    async for record in result:
        row = record.data()
        group = (row["method_key"], row["dataset_key"], row["name_key"], row["split_key"])
        groups.setdefault(group, []).append(row)
    edges: dict[tuple[str, str, tuple[str, ...]], dict[str, Any]] = {}
    for key, rows in groups.items():
        for row in rows:
            for other in rows:
                # From the later paper (UUID v7 ids sort by creation) to the earlier.
                if row["paper_id"] <= other["paper_id"]:
                    continue
                edge = (row["paper_id"], other["paper_id"], key)
                if edge in edges or not disagree(row["value_text"], other["value_text"]):
                    continue
                edges[edge] = {
                    "source": row["paper_id"],
                    "target": other["paper_id"],
                    "method": row["method"],
                    "dataset": row["dataset"],
                    "metric": row["metric"],
                    "split": row["split"],
                    "value": row["value_text"],
                    "other_value": other["value_text"],
                }
    await tx.run(
        "MATCH (:Paper {workspace: $workspace})-[c:CONTRADICTS]->() DELETE c",
        workspace=workspace,
    )
    await tx.run(
        "UNWIND $edges AS e "
        "MATCH (a:Paper {workspace: $workspace, paper_id: e.source}), "
        "      (b:Paper {workspace: $workspace, paper_id: e.target}) "
        "CREATE (a)-[:CONTRADICTS {method: e.method, dataset: e.dataset, metric: e.metric, "
        "split: e.split, value: e.value, other_value: e.other_value}]->(b)",
        workspace=workspace,
        edges=list(edges.values()),
    )
    return len(edges)


class GraphStore:
    def __init__(self, driver: AsyncDriver, database: str | None = None) -> None:
        self.driver = driver
        self.database = database

    async def ensure_schema(self) -> None:
        for statement in CONSTRAINTS:
            await self.driver.execute_query(statement, database_=self.database)

    async def write_paper(
        self,
        workspace: str,
        paper: PaperNode,
        chunks: Sequence[ChunkNode],
        facts: Sequence[MetricFact],
    ) -> int:
        """Replace the paper's node, chunks and results; returns the number of results."""
        paper_id = str(paper.paper_id)
        chunk_rows = [
            {
                "chunk_id": str(chunk.chunk_id),
                "page_number": chunk.page_number,
                "chunk_index": chunk.chunk_index,
            }
            for chunk in chunks
        ]
        results = _result_rows(
            paper_id, {chunk.chunk_index: str(chunk.chunk_id) for chunk in chunks}, facts
        )
        node = {
            "paper_id": paper_id,
            "project_id": str(paper.project_id),
            "doc_sha256": paper.doc_sha256,
            "cite_key": paper.cite_key,
            "title": paper.title,
            "year": paper.year,
            "doi": paper.doi,
        }
        async with self.driver.session(database=self.database) as session:
            await session.execute_write(_write_paper, workspace, node, chunk_rows, results)
        return len(results)

    async def set_citations(
        self, workspace: str, paper_id: uuid.UUID, cites: Sequence[str], cited_by: Sequence[str]
    ) -> None:
        """Replace the paper's outgoing CITES and add the incoming ones."""
        async with self.driver.session(database=self.database) as session:
            await session.execute_write(
                _set_citations, workspace, str(paper_id), list(cites), list(cited_by)
            )

    async def refresh_contradictions(self, workspace: str) -> int:
        """Recompute the project's CONTRADICTS edges; returns how many there are."""
        async with self.driver.session(database=self.database) as session:
            count: int = await session.execute_write(_refresh_contradictions, workspace)
        return count
