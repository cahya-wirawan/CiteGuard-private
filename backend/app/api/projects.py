"""Thesis projects (TDD §7.1). A project belongs to the user who created it, and
only that user sees it: every route below /projects/{project_id} depends on
`require_project_owner`.

Each project gets its own LightRAG workspace name. LightRAG creates the
workspace's tables, rows and Neo4j label lazily on the first insert (W2-03),
so creating a project only reserves the name.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.api.deps import SessionDep
from app.auth.deps import CurrentUser, OwnedProject
from app.db.base import generate_uuidv7
from app.db.models import Project
from app.db.repositories import ProjectRepository

router = APIRouter(prefix="/projects", tags=["projects"])

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title | None = None


class ProjectOut(BaseModel):
    id: uuid.UUID
    title: str
    created_at: datetime

    @classmethod
    def of(cls, project: Project) -> "ProjectOut":
        return cls(id=project.id, title=project.title, created_at=project.created_at)


class ProjectList(BaseModel):
    items: list[ProjectOut] = Field(description="Oldest first")


def workspace_name(project_id: uuid.UUID) -> str:
    """`p` and the 32 hex digits of the project ID. LightRAG's safe workspace names
    are lowercase letters and digits, starting with a letter, at most 41
    characters, which a UUID with hyphens is not."""
    return f"p{project_id.hex}"


@router.post("", status_code=201)
async def create_project(
    body: ProjectCreate, user: CurrentUser, db: SessionDep, request: Request, response: Response
) -> ProjectOut:
    project_id = generate_uuidv7()
    project = await ProjectRepository(db).add(
        Project(
            id=project_id,
            owner_id=user.id,
            title=body.title,
            lightrag_workspace=workspace_name(project_id),
        )
    )
    await db.commit()
    response.headers["Location"] = request.url_for("get_project", project_id=project.id).path
    return ProjectOut.of(project)


@router.get("")
async def list_projects(user: CurrentUser, db: SessionDep) -> ProjectList:
    projects = await ProjectRepository(db).list_for_owner(user.id)
    return ProjectList(items=[ProjectOut.of(p) for p in projects])


@router.get("/{project_id}")
async def get_project(project: OwnedProject) -> ProjectOut:
    return ProjectOut.of(project)


@router.patch("/{project_id}")
async def update_project(body: ProjectUpdate, project: OwnedProject, db: SessionDep) -> ProjectOut:
    if body.title is not None:
        project.title = body.title
    await db.commit()
    return ProjectOut.of(project)
