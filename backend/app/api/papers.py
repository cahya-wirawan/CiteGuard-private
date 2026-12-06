"""Reference papers of a project (TDD §7.1).

`GET /projects/{project_id}/papers` lists them with their ingestion state, which
the corpus view polls while a paper is `PENDING` (W3-07).

`POST /projects/{project_id}/papers` takes a multipart form: the PDF as `file`
and the paper's BibTeX metadata as fields (`cite_key`, and optionally `title`,
`year`, `doi`). The thesis's `.bib` file itself stays in the thesis repository,
where latex-mcp resolves keys; the upload only ties a PDF to one of its keys.

The route checks the upload (content type, `%PDF-` header, size), creates the
`papers` row as `PENDING`, moves the PDF into the paper storage and publishes
`ingest.paper.requested` before committing. If publishing fails, nothing is kept
and the client gets 503. If the commit fails after publishing, the ingest worker
finds no row for the message and drops it.

`POST /projects/{project_id}/papers/import` adds papers the author approved from a
chapter's bibliography (W4-01) without a PDF: each row is `PENDING` with its
`source_url`, and the ingest worker downloads the PDF (`app.ingest.download`)
before ingesting it. The batch is all or nothing, published the same way.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, cast
from urllib.parse import urlsplit

from citeguard_contracts import IngestPaperRequested
from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from app.api.deps import PublisherDep, SessionDep, SettingsDep
from app.api.errors import ApiError
from app.auth.deps import OwnedProject
from app.db.base import generate_uuidv7
from app.db.models import GraphStatus, IngestStatus, Paper
from app.db.repositories import PaperRepository
from app.messaging.broker import BrokerUnavailable
from app.papers.storage import NotAPdf, PaperStorage, PdfTooLarge, StagedPdf, relative_path

router = APIRouter(prefix="/projects", tags=["papers"])

# The characters a BibTeX key may contain, as latex-mcp parses them.
CITE_KEY_PATTERN = r"^[A-Za-z0-9_\-:.+/]+$"
PDF_MEDIA_TYPE = "application/pdf"
# Room for the form fields and the multipart framing around the PDF.
FORM_OVERHEAD_BYTES = 64 * 1024


def get_storage(settings: SettingsDep) -> PaperStorage:
    return PaperStorage(settings.paper_storage_dir)


class PaperOut(BaseModel):
    id: uuid.UUID
    cite_key: str
    title: str | None
    pub_year: int | None
    doi: str | None
    # None until the ingest worker has downloaded a paper approved from the
    # chapter's bibliography (W4-01).
    doc_sha256: str | None
    # Where such a paper is downloaded from; None for an uploaded PDF.
    source_url: str | None
    ingest_status: IngestStatus
    # The PDF's pages, once INDEXED.
    page_count: int | None
    chunk_count: int
    # Why the paper could not be ingested, once FAILED.
    ingest_error: str | None
    # The knowledge graph, built after the paper is INDEXED (searchable).
    graph_status: GraphStatus
    # Why the graph could not be built, once its status is FAILED.
    graph_error: str | None
    created_at: datetime

    @classmethod
    def of(cls, paper: Paper, chunk_count: int = 0) -> "PaperOut":
        return cls(
            id=paper.id,
            cite_key=paper.cite_key,
            title=paper.title,
            pub_year=paper.pub_year,
            doi=paper.doi,
            doc_sha256=paper.doc_sha256,
            source_url=paper.source_url,
            ingest_status=cast(IngestStatus, paper.ingest_status),
            page_count=paper.page_count,
            chunk_count=chunk_count,
            ingest_error=paper.ingest_error,
            graph_status=cast(GraphStatus, paper.graph_status),
            graph_error=paper.graph_error,
            created_at=paper.created_at,
        )


class PaperList(BaseModel):
    items: list[PaperOut]


def _blank_to_none(value: str | None) -> str | None:
    """Browsers send empty text inputs as empty strings."""
    return value.strip() or None if value is not None else None


@router.get("/{project_id}/papers")
async def list_papers(project: OwnedProject, db: SessionDep) -> PaperList:
    """The project's papers by cite key, with their ingestion state."""
    rows = await PaperRepository(db).list_with_chunk_counts(project.id)
    return PaperList(items=[PaperOut.of(paper, count) for paper, count in rows])


@router.post(
    "/{project_id}/papers",
    status_code=201,
    responses={
        409: {"description": "The project already has a paper with this cite key"},
        413: {"description": "The PDF is larger than PAPER_MAX_MB"},
        415: {"description": "The file is not sent as application/pdf"},
        503: {"description": "RabbitMQ is unavailable; nothing was stored"},
    },
)
async def upload_paper(
    project: OwnedProject,
    db: SessionDep,
    settings: SettingsDep,
    publisher: PublisherDep,
    storage: Annotated[PaperStorage, Depends(get_storage)],
    file: Annotated[UploadFile, File(description="The paper as a PDF")],
    cite_key: Annotated[str, Form(pattern=CITE_KEY_PATTERN, max_length=200)],
    title: Annotated[str | None, Form(max_length=1000)] = None,
    year: Annotated[int | None, Form(ge=1000, le=9999)] = None,
    doi: Annotated[str | None, Form(max_length=255)] = None,
) -> PaperOut:
    if file.content_type != PDF_MEDIA_TYPE:
        raise ApiError(415, "unsupported_media_type", "The file must be sent as application/pdf.")
    try:
        staged = await asyncio.to_thread(storage.stage, file.file, settings.paper_max_bytes)
    except NotAPdf:
        raise ApiError(422, "not_a_pdf", "The file is not a PDF.") from None
    except PdfTooLarge:
        raise ApiError(
            413, "pdf_too_large", f"The PDF exceeds {settings.paper_max_mb} MB."
        ) from None
    stored: Path | None = None
    try:
        paper = await _create_row(db, project.id, cite_key, staged, title, year, doi)
        stored = await asyncio.to_thread(storage.publish, staged, project.id, paper.id)
        command = IngestPaperRequested(
            paper_id=paper.id,
            project_id=project.id,
            lightrag_workspace=project.lightrag_workspace,
            cite_key=paper.cite_key,
            pdf_path=relative_path(project.id, paper.id),
            doc_sha256=staged.sha256,
            requested_at=datetime.now(UTC),
        )
        try:
            await publisher.publish(command, message_id=str(paper.id))
        except BrokerUnavailable:
            raise ApiError(
                503, "broker_unavailable", "The paper could not be queued; try again later."
            ) from None
        await db.commit()
    except BaseException:
        await asyncio.to_thread(storage.discard, staged.path, *([stored] if stored else []))
        raise
    return PaperOut.of(paper)


async def _create_row(
    db: SessionDep,
    project_id: uuid.UUID,
    cite_key: str,
    staged: StagedPdf,
    title: str | None,
    year: int | None,
    doi: str | None,
) -> Paper:
    papers = PaperRepository(db)
    duplicate = ApiError(
        409, "duplicate_cite_key", f"The project already has a paper with cite key {cite_key!r}."
    )
    if await papers.get_by_cite_key(project_id, cite_key) is not None:
        raise duplicate
    try:
        return await papers.add(
            Paper(
                id=generate_uuidv7(),
                project_id=project_id,
                cite_key=cite_key,
                doc_sha256=staged.sha256,
                title=_blank_to_none(title),
                pub_year=year,
                doi=_blank_to_none(doi),
                ingest_status="PENDING",
                graph_status="PENDING",
            )
        )
    except IntegrityError:
        # Another upload with the same key won the race.
        raise duplicate from None


MAX_IMPORT: int = 200


def _download_url(value: str) -> str:
    value = value.strip()
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("must be an https address without credentials")
    return value


class PaperImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cite_key: Annotated[str, Field(pattern=CITE_KEY_PATTERN, max_length=200)]
    pdf_url: Annotated[str, Field(max_length=2000), AfterValidator(_download_url)]
    title: Annotated[str | None, Field(default=None, max_length=1000)]
    year: Annotated[int | None, Field(default=None, ge=1000, le=9999)]
    doi: Annotated[str | None, Field(default=None, max_length=255)]


class PaperImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    papers: Annotated[list[PaperImport], Field(min_length=1, max_length=MAX_IMPORT)]


@router.post(
    "/{project_id}/papers/import",
    status_code=201,
    responses={
        409: {"description": "The project already has a paper with one of the cite keys"},
        422: {"description": "A cite key appears twice, or an address is not https"},
        503: {"description": "RabbitMQ is unavailable; nothing was stored"},
    },
)
async def import_papers(
    project: OwnedProject, db: SessionDep, publisher: PublisherDep, body: PaperImportRequest
) -> PaperList:
    """Adds papers whose PDF the ingest worker downloads from `pdf_url`, the
    address the author approved after looking each one up (`/papers/lookup`)."""
    keys = [item.cite_key for item in body.papers]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise ApiError(422, "duplicate_cite_key", f"Cite key {repeated[0]!r} appears twice.")
    papers = PaperRepository(db)
    for key in keys:
        if await papers.get_by_cite_key(project.id, key) is not None:
            raise ApiError(
                409, "duplicate_cite_key", f"The project already has a paper with cite key {key!r}."
            )
    rows = [
        Paper(
            id=generate_uuidv7(),
            project_id=project.id,
            cite_key=item.cite_key,
            doc_sha256=None,
            source_url=item.pdf_url,
            title=_blank_to_none(item.title),
            pub_year=item.year,
            doi=_blank_to_none(item.doi),
            ingest_status="PENDING",
            graph_status="PENDING",
        )
        for item in body.papers
    ]
    try:
        await papers.add_all(rows)
    except IntegrityError:
        await db.rollback()
        raise ApiError(
            409, "duplicate_cite_key", "Another request added one of these cite keys first."
        ) from None
    requested_at = datetime.now(UTC)
    try:
        for paper in rows:
            await publisher.publish(
                IngestPaperRequested(
                    paper_id=paper.id,
                    project_id=project.id,
                    lightrag_workspace=project.lightrag_workspace,
                    cite_key=paper.cite_key,
                    pdf_path=relative_path(project.id, paper.id),
                    source_url=paper.source_url,
                    requested_at=requested_at,
                ),
                message_id=str(paper.id),
            )
    except BrokerUnavailable:
        # The messages already published find no row and are dropped.
        await db.rollback()
        raise ApiError(
            503, "broker_unavailable", "The papers could not be queued; try again later."
        ) from None
    await db.commit()
    return PaperList(items=[PaperOut.of(paper) for paper in rows])
