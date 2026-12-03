"""Return types of the MCP tools (TDD §4), one section per server.

Text fields that come from papers or external APIs (`ChunkHit.text`,
`PageText.text`, `GraphContext.context`, abstracts) are untrusted: they reach
the judge only through `evidence_sanitizer` (TDD §10.1).
"""

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Sha256 = Annotated[str, Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")]

# The request header that binds an MCP connection to one project. The audit
# worker sends the run's project in it; a server that sees it refuses a tool
# call whose `project_id` argument (written by an agent) names another project.
PROJECT_HEADER = "X-CiteGuard-Project-Id"


class _Result(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- latex-mcp ---------------------------------------------------------------


class RawSegment(_Result):
    """A sentence or paragraph of the thesis with comments and styling macros removed."""

    text: str
    line_start: int = Field(..., ge=1)
    line_end: int = Field(..., ge=1)
    cite_keys: list[str] = Field(
        default_factory=list, description="Keys of \\cite, \\citep and \\citet, in order"
    )
    section: str | None = None


class BibEntry(_Result):
    cite_key: str
    entry_type: str = Field(..., description="article, inproceedings, misc, …")
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    pdf_sha256: str | None = Field(default=None, description="Of the local PDF, if one exists")


class SourceLines(_Result):
    """Lines of a thesis file exactly as written, for `revision_patcher` to edit."""

    file_path: str
    line_start: int = Field(..., ge=1)
    line_end: int = Field(..., ge=1)
    text: str = Field(..., description="The lines verbatim, joined with \\n, no final line break")


class UnifiedDiff(_Result):
    """A patch for one file. latex-mcp never writes it to disk."""

    file_path: str
    line_start: int = Field(..., ge=1)
    line_end: int = Field(..., ge=1)
    diff: str = Field(..., description="Unified diff, applies with `git apply`")


# --- corpus-rag-mcp ----------------------------------------------------------


class ChunkHit(_Result):
    chunk_id: uuid.UUID
    cite_key: str
    doc_sha256: Sha256
    page_number: int = Field(..., ge=1)
    text: str
    score: float = Field(..., description="Reciprocal Rank Fusion score; higher is better")


class GraphEntity(_Result):
    name: str
    type: str = Field(..., description="Paper, Method, Dataset, MetricResult, … (TDD §5.2)")
    description: str | None = None


class GraphRelation(_Result):
    source: str
    target: str
    type: str = Field(..., description="CITES, CONTRADICTS, REPORTED_METRIC, … (TDD §5.2)")
    description: str | None = None


class GraphContext(_Result):
    mode: Literal["local", "global", "hybrid"]
    context: str = Field(..., description="LightRAG's retrieved context as text")
    entities: list[GraphEntity] = Field(default_factory=list)
    relations: list[GraphRelation] = Field(default_factory=list)


class PageText(_Result):
    doc_sha256: Sha256
    page_number: int = Field(..., ge=1)
    text: str


class IndexStatus(_Result):
    """`papers.ingest_status` as the agent sees it: PENDING is PROCESSING, and a
    failed ingestion or a missing row are both MISSING (no local evidence)."""

    cite_key: str
    status: Literal["INDEXED", "PROCESSING", "MISSING"]
    doc_sha256: str | None = None


# --- academic-search-mcp -----------------------------------------------------

Source = Literal["openalex", "semantic_scholar", "arxiv"]


class ExternalPaperRecord(_Result):
    identifier: str = Field(..., description="The DOI, arXiv ID or OpenAlex ID looked up")
    source: Source
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    abstract: str | None = None
    open_access_pdf_url: str | None = None
    citation_count: int | None = Field(default=None, ge=0)


class CandidateCitation(_Result):
    """A paper `revision_patcher` may propose instead of, or in addition to, the cited one."""

    source: Source
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    cite_key: str | None = Field(
        default=None, description="Set when the paper is already in the thesis bibliography"
    )
    relevance: float = Field(..., ge=0.0, le=1.0)
