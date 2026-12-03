"""Command messages, published on the `citeguard.commands` exchange (TDD §7.2).

Each command names its routing key; the queue bound to it is declared by the
backend (`app.messaging.topology`). The body is the model's JSON:

    body = IngestPaperRequested(...).model_dump_json().encode()
    command = IngestPaperRequested.model_validate_json(body)
"""

import uuid
from typing import ClassVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class IngestPaperRequested(BaseModel):
    """A reference PDF was uploaded and waits to be parsed, chunked, embedded and
    added to the project's knowledge graph by the ingest worker (W2-02, W2-03).

    The worker reads the PDF from the shared paper storage (`/data/papers` in
    Compose) at `pdf_path`, checks it against `doc_sha256`, and sets the paper's
    `ingest_status`. The upload publishes before its transaction commits, so the
    worker waits up to 10 s for the `papers` row; if none appears (the upload's
    transaction failed after publishing), it drops the message.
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
    doc_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    requested_at: AwareDatetime
