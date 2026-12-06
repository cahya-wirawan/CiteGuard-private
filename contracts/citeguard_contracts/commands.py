"""Command messages, published on the `citeguard.commands` exchange (TDD §7.2).

Each command names its routing key; the queue bound to it is declared by the
backend (`app.messaging.topology`). The body is the model's JSON:

    body = IngestPaperRequested(...).model_dump_json().encode()
    command = IngestPaperRequested.model_validate_json(body)
"""

import uuid
from typing import ClassVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from citeguard_contracts.ablation import AblationProfile


class IngestPaperRequested(BaseModel):
    """A reference PDF was uploaded and waits to be parsed, chunked, embedded and
    added to the project's knowledge graph by the ingest worker (W2-02, W2-03).

    The worker reads the PDF from the shared paper storage (`/data/papers` in
    Compose) at `pdf_path`, checks it against `doc_sha256`, and sets the paper's
    `ingest_status`. The upload publishes before its transaction commits, so the
    worker waits up to 10 s for the `papers` row; if none appears (the upload's
    transaction failed after publishing), it drops the message.

    A paper the author approved from a chapter's bibliography (W4-01) has no PDF
    yet: the message carries `source_url` instead of `doc_sha256`, and the worker
    downloads the PDF into its own download storage at `pdf_path`, hashes it and
    records the hash on the row before ingesting it. Exactly one of the two is set.
    """

    ROUTING_KEY: ClassVar[str] = "ingest.paper.requested"

    model_config = ConfigDict(extra="forbid", frozen=True)

    paper_id: uuid.UUID
    project_id: uuid.UUID
    lightrag_workspace: str = Field(..., description="The project's LightRAG workspace")
    cite_key: str
    pdf_path: str = Field(
        ...,
        pattern=r"^[0-9a-f-]{36}/[0-9a-f-]{36}\.pdf$",
        description="Relative to the paper storage root: <project_id>/<paper_id>.pdf",
    )
    doc_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_url: str | None = Field(default=None, max_length=2000, pattern=r"^https://")
    requested_at: AwareDatetime

    @model_validator(mode="after")
    def _one_source(self) -> "IngestPaperRequested":
        if (self.doc_sha256 is None) == (self.source_url is None):
            raise ValueError("give either doc_sha256 (an upload) or source_url (a download)")
        return self


class BuildPaperGraphRequested(BaseModel):
    """A paper's chunks are stored and its knowledge graph waits to be built:
    LightRAG's insert, the result extraction and the typed Neo4j nodes (TDD §5.0,
    step 6). The ingest worker publishes it after the chunks, before it marks the
    paper `INDEXED`, so a paper is searchable while its graph is built, and
    consumes it itself. It sets the paper's `graph_status`.
    """

    ROUTING_KEY: ClassVar[str] = "graph.paper.requested"

    model_config = ConfigDict(extra="forbid", frozen=True)

    paper_id: uuid.UUID
    project_id: uuid.UUID
    lightrag_workspace: str = Field(..., description="The project's LightRAG workspace")
    cite_key: str
    requested_at: AwareDatetime


class AuditChapterRequested(BaseModel):
    """An audit run was created (`audit_runs` row, `QUEUED`) and waits for the
    audit worker (W2-11): extract the claims of one chapter, audit each claim,
    and report progress on `citeguard.events` under `audit.{run_id}.progress`.

    `file_path` is relative to the project directory, where latex-mcp reads it
    (`/data/projects/<project_id>/` in Compose). Like the ingest worker, the
    audit worker waits up to 10 s for the run's row, so the API may publish
    before its transaction commits; a message whose row never appears is
    dropped. A run that is no longer `QUEUED` is not started again.
    """

    ROUTING_KEY: ClassVar[str] = "audit.chapter.requested"

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_run_id: uuid.UUID
    project_id: uuid.UUID
    file_path: str = Field(
        ..., min_length=1, description="The chapter, relative to the project (chapters/x.tex)"
    )
    section_heading: str | None = Field(
        default=None, description="Audit only this section of the chapter"
    )
    bib_path: str | None = Field(default=None, description="The project's .bib file, if any")
    ablation_profile: AblationProfile = AblationProfile.FULL
    requested_at: AwareDatetime
