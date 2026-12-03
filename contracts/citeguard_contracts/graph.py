"""The knowledge-graph views (TDD §5.2, §7.1, §9.3; W3-08).

`ClaimLineage` is what `GET /api/v1/audits/{run_id}/claims/{claim_id}/lineage`
answers: the part of the project's typed Neo4j graph around one audited claim,
that is its cited paper, the chunk the evidence came from, the results reported
in that chunk, and the papers the cited paper cites, is cited by, or disagrees
with (`CONTRADICTS`, with the conflicting results). `ProjectGraph` is what
`GET /api/v1/projects/{project_id}/graph` answers: the project's papers and the
relations asked for, for the explorer.

Both are plain node and edge lists. A node's `node_id` is `<kind>:<id>` (the
paper's or chunk's UUID, a result's ID, a method's or dataset's matching key), so
it is unique within one answer and edges refer to it. The fields a node kind
does not have are null.
"""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

GraphNodeKind = Literal["PAPER", "CHUNK", "METHOD", "DATASET", "METRIC_RESULT"]
GraphEdgeRelation = Literal[
    "CONTAINS",
    "PROPOSES",
    "EVALUATES",
    "REPORTED_METRIC",
    "ON_DATASET",
    "EXTRACTED_FROM",
    "CITES",
    "CONTRADICTS",
]
# The relations the explorer can filter on (TDD §9.3).
ExplorerRelation = Literal["CITES", "CONTRADICTS", "REPORTED_METRIC"]


class _Graph(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GraphNode(_Graph):
    node_id: str = Field(..., description="`<kind>:<id>`, unique in the answer")
    kind: GraphNodeKind
    label: str = Field(..., description="A short name to show: cite key, page, value, name")
    paper_id: uuid.UUID | None = Field(
        ..., description="The paper; for a chunk or a result, the paper it belongs to"
    )
    cite_key: str | None = Field(..., description="The paper's, or its owner paper's, cite key")
    title: str | None
    year: int | None
    doi: str | None
    page_number: int | None = Field(
        ..., description="A chunk's page, or the page of the chunk a result came from"
    )
    method: str | None = Field(..., description="A result's method, or a method's name")
    dataset: str | None = Field(..., description="A result's dataset, or a dataset's name")
    metric: str | None
    value_text: str | None = Field(..., description="The result as the paper writes it")
    unit: str | None
    split: str | None


class GraphEdge(_Graph):
    source: str = Field(..., description="node_id")
    target: str = Field(..., description="node_id")
    relation: GraphEdgeRelation
    # The properties of a CONTRADICTS edge, which points from the later paper to
    # the earlier: `value` is the source paper's number, `other_value` the target's.
    method: str | None
    dataset: str | None
    metric: str | None
    split: str | None
    value: str | None
    other_value: str | None


class ClaimLineage(_Graph):
    claim_id: uuid.UUID
    cite_key: str
    paper: str | None = Field(
        ..., description="node_id of the cited paper; None when it is not in the graph"
    )
    chunk: str | None = Field(
        ..., description="node_id of the evidence chunk; None without evidence or not in the graph"
    )
    graph_conflict_detected: bool = Field(..., description="The claim's flag in the report")
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = Field(..., description="Some neighbours were left out by the limits")


class ProjectGraph(_Graph):
    project_id: uuid.UUID
    relations: list[ExplorerRelation] = Field(..., description="The relations included")
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = Field(..., description="Nodes or edges were left out by the limits")
