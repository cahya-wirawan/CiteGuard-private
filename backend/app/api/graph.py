"""The knowledge-graph views (TDD §5.2, §7.1, §9.3; W3-08).

`GET /audits/{run_id}/claims/{claim_id}/lineage` answers the graph around one
audited claim (`citeguard_contracts.ClaimLineage`): its cited paper, the
evidence chunk and its results, and the papers it cites, is cited by or
contradicts. Ownership is checked through the run's project like the report, so
another user's run and a missing one answer `404 audit_not_found`; a claim not in
that run answers `404 claim_not_found`.

`GET /projects/{project_id}/graph?relation=CITES&relation=…` answers the project's
papers and the relations asked for (`citeguard_contracts.ProjectGraph`), for the
explorer; without `relation`, all three.

The graph is read from Neo4j on each request, so it shows the project's corpus as
it is now: a paper ingested after the audit is in it. When Neo4j cannot be
reached the answer is `503 graph_unavailable`; the report and the rest of the
workbench do not depend on it.
"""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from citeguard_contracts import ClaimLineage, ExplorerRelation, ProjectGraph
from fastapi import APIRouter, Query, Request
from neo4j.exceptions import DriverError, Neo4jError
from sqlalchemy import select

from app.api.deps import SessionDep
from app.api.errors import ApiError
from app.auth.deps import CurrentUser, OwnedProject
from app.db.models import ClaimAudit, Project
from app.db.repositories import AuditRunRepository
from app.graph.views import GraphViews

router = APIRouter(tags=["graph"])
logger = logging.getLogger(__name__)

ALL_RELATIONS: list[ExplorerRelation] = ["CITES", "CONTRADICTS", "REPORTED_METRIC"]
UNAVAILABLE = 503, "graph_unavailable", "The knowledge graph is not reachable; try again later."


@asynccontextmanager
async def reading_graph() -> AsyncIterator[None]:
    """A Neo4j failure becomes a 503; its message goes to the log only."""
    try:
        yield
    except (DriverError, Neo4jError, OSError) as error:
        logger.warning("knowledge graph unavailable: %s", type(error).__name__)
        raise ApiError(*UNAVAILABLE) from None


def graph_views(request: Request) -> GraphViews:
    views: GraphViews | None = getattr(request.app.state, "graph", None)
    if views is None:
        raise ApiError(*UNAVAILABLE)
    return views


@router.get(
    "/audits/{run_id}/claims/{claim_id}/lineage",
    responses={
        404: {"description": "No such run or claim, or a run of another user's project"},
        503: {"description": "Neo4j is not reachable"},
    },
)
async def get_claim_lineage(
    run_id: uuid.UUID, claim_id: uuid.UUID, user: CurrentUser, db: SessionDep, request: Request
) -> ClaimLineage:
    run = await AuditRunRepository(db).get_for_owner(run_id, user.id)
    if run is None:
        raise ApiError(404, "audit_not_found", "No such audit.")
    claim = await db.scalar(
        select(ClaimAudit).where(ClaimAudit.id == claim_id, ClaimAudit.audit_run_id == run.id)
    )
    if claim is None:
        raise ApiError(404, "claim_not_found", "No such claim in this audit.")
    workspace = await db.scalar(
        select(Project.lightrag_workspace).where(Project.id == run.project_id)
    )
    assert workspace is not None  # the run's project exists: it was just joined
    evidence: dict[str, Any] = claim.verdict_payload.get("evidence_ref") or {}
    chunk_id = evidence.get("chunk_id")
    graph_conflict = bool(claim.verdict_payload.get("graph_conflict_detected", False))
    cite_key = claim.cite_key
    # The database is not needed while Neo4j answers.
    await db.close()
    views = graph_views(request)
    async with reading_graph():
        lineage = await views.claim_lineage(workspace, cite_key, chunk_id)
    return ClaimLineage(
        claim_id=claim_id,
        cite_key=cite_key,
        paper=lineage.paper,
        chunk=lineage.chunk,
        graph_conflict_detected=graph_conflict,
        nodes=lineage.nodes,
        edges=lineage.edges,
        truncated=lineage.truncated,
    )


@router.get(
    "/projects/{project_id}/graph",
    responses={503: {"description": "Neo4j is not reachable"}},
)
async def get_project_graph(
    project: OwnedProject,
    db: SessionDep,
    request: Request,
    relation: Annotated[
        list[ExplorerRelation] | None,
        Query(description="Relations to include (repeatable); all three when omitted"),
    ] = None,
) -> ProjectGraph:
    relations = [r for r in ALL_RELATIONS if r in (relation or ALL_RELATIONS)]
    workspace, project_id = project.lightrag_workspace, project.id
    await db.close()
    views = graph_views(request)
    async with reading_graph():
        graph = await views.project_graph(workspace, relations)
    return ProjectGraph(
        project_id=project_id,
        relations=relations,
        nodes=graph.nodes,
        edges=graph.edges,
        truncated=graph.truncated,
    )
