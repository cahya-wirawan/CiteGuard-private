"""The cited papers of a chapter, for the corpus (TDD §7.1, W4-01).

`POST /projects/{id}/papers/discover` lists the keys a chapter cites, with what
its `.bib` says about each and whether the corpus already has a paper for it.
`POST /projects/{id}/papers/lookup` looks one of them up and says where its PDF
could come from. The frontend calls the second once per entry, a few at a time,
so a long bibliography fills in row by row instead of waiting on one request.
Neither writes anything: the author approves what to add afterwards.

The routes call latex-mcp and academic-search-mcp directly (`app.papers.discovery`);
without their URLs and tokens they answer `503 discovery_unavailable`.
"""

import re
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.api.deps import SessionDep, SettingsDep
from app.api.errors import ApiError
from app.api.paths import BIB_SUFFIXES, MAX_PATH_LENGTH, project_relative
from app.auth.deps import OwnedProject
from app.db.models import Paper
from app.papers.discovery import (
    CitedEntry,
    DiscoveryError,
    LookupRequest,
    LookupResult,
    McpServer,
    cited_entries,
    look_up,
)

router = APIRouter(prefix="/projects", tags=["papers"])

DOI_PATTERN = r"^10\.\d{4,9}/\S+$"
ARXIV_PATTERN = r"^(\d{4}\.\d{4,5}|[a-z\-]+(\.[A-Z]{2})?/\d{7})(v\d+)?$"


@dataclass(frozen=True)
class DiscoveryServers:
    latex: McpServer | None
    academic: McpServer | None


def get_discovery_servers(settings: SettingsDep) -> DiscoveryServers:
    def server(url: str | None, token: object) -> McpServer | None:
        secret = getattr(token, "get_secret_value", None)
        return McpServer(url, secret()) if url and secret else None

    return DiscoveryServers(
        latex=server(settings.latex_mcp_url, settings.latex_mcp_token),
        academic=server(settings.academic_mcp_url, settings.academic_mcp_token),
    )


ServersDep = Annotated[DiscoveryServers, Depends(get_discovery_servers)]


def _unavailable(what: str) -> ApiError:
    return ApiError(503, "discovery_unavailable", f"{what} is not available on this server.")


def _chapter(value: str) -> str:
    return project_relative(value, (".tex",))


def _bib(value: str | None) -> str | None:
    return project_relative(value, BIB_SUFFIXES) if value is not None and value.strip() else None


class DiscoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: Annotated[str, Field(max_length=MAX_PATH_LENGTH), AfterValidator(_chapter)]
    bib_path: Annotated[
        str | None, Field(default=None, max_length=MAX_PATH_LENGTH), AfterValidator(_bib)
    ]


class DiscoveredEntry(CitedEntry):
    # The corpus already has a paper with this cite key.
    in_corpus: bool


class DiscoveredPapers(BaseModel):
    entries: list[DiscoveredEntry]


@router.post(
    "/{project_id}/papers/discover",
    responses={
        422: {"description": "latex-mcp cannot read the chapter or the .bib"},
        503: {"description": "latex-mcp is not configured or not reachable"},
    },
)
async def discover_cited_papers(
    project: OwnedProject, db: SessionDep, servers: ServersDep, body: DiscoverRequest
) -> DiscoveredPapers:
    """The keys the chapter cites, in order of first citation."""
    if servers.latex is None:
        raise _unavailable("Reading the chapter")
    try:
        entries = await cited_entries(servers.latex, str(project.id), body.file_path, body.bib_path)
    except DiscoveryError as error:
        if error.unreachable:
            raise _unavailable("Reading the chapter") from None
        raise ApiError(422, "chapter_unreadable", str(error)) from None
    present = set(await db.scalars(select(Paper.cite_key).where(Paper.project_id == project.id)))
    return DiscoveredPapers(
        entries=[
            DiscoveredEntry(**entry.model_dump(), in_corpus=entry.cite_key in present)
            for entry in entries
        ]
    )


def _arxiv(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = re.sub(r"^arxiv:", "", value.strip(), flags=re.IGNORECASE)
    if not re.fullmatch(ARXIV_PATTERN, value):
        raise ValueError("not an arXiv ID")
    return value


def _doi(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    if not re.fullmatch(DOI_PATTERN, value):
        raise ValueError("not a DOI")
    return value


class LookupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doi: Annotated[str | None, Field(default=None, max_length=300), AfterValidator(_doi)]
    arxiv_id: Annotated[str | None, Field(default=None, max_length=40), AfterValidator(_arxiv)]
    title: Annotated[str | None, Field(default=None, max_length=1000)]

    @model_validator(mode="after")
    def needs_an_identifier_or_title(self) -> "LookupBody":
        if not (self.doi or self.arxiv_id or (self.title and self.title.strip())):
            raise ValueError("give a DOI, an arXiv ID or a title")
        return self


@router.post(
    "/{project_id}/papers/lookup",
    responses={
        502: {"description": "The scholarly APIs failed"},
        503: {"description": "academic-search-mcp is not configured or not reachable"},
    },
)
async def look_up_paper(
    project: OwnedProject, servers: ServersDep, body: LookupBody
) -> LookupResult:
    """One paper, by arXiv ID, else DOI, else an identical title (OpenAlex search,
    which uses the daily search budget). `found: false` when nothing matches."""
    if servers.academic is None:
        raise _unavailable("Looking papers up")
    try:
        return await look_up(
            servers.academic, LookupRequest(doi=body.doi, arxiv_id=body.arxiv_id, title=body.title)
        )
    except DiscoveryError as error:
        if error.unreachable:
            raise _unavailable("Looking papers up") from None
        raise ApiError(502, "lookup_failed", str(error)) from None
