"""Finding the cited papers of a chapter (TDD §7.1, W4-01).

Instead of uploading every cited paper by hand, the author asks for the list of
papers the chapter cites, reviews where each one's PDF could come from, and
approves the ones to add. This module answers the first two steps, without a
model and without writing anything:

- `cited_entries` asks latex-mcp, the one parser of the thesis, for the
  chapter's sentences and collects their cite keys in order of first citation;
  each key is resolved in the `.bib` when one is given.
- `look_up` asks academic-search-mcp about one entry and says how sure the match
  is: an exact arXiv ID or DOI, or only an identical title (OpenAlex search). For
  an arXiv paper the PDF is arXiv's own; otherwise it is the open-access copy
  OpenAlex or Semantic Scholar know of, if any.

Both talk to the MCP servers directly with their service tokens, as the
extraction cache does (`app.audit.extraction_cache`). Only identifiers and the
cited papers' titles leave the stack, never the chapter's text.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

import httpx2
from citeguard_contracts import (
    PROJECT_HEADER,
    BibEntry,
    CandidateCitation,
    ExternalPaperRecord,
    RawSegment,
)
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ValidationError

PARSE_TOOL: Final = "parse_latex_section"
BIB_TOOL: Final = "resolve_bibtex_key"
LOOKUP_TOOL: Final = "lookup_paper_by_identifier"
SEARCH_TOOL: Final = "search_candidate_citations"
# academic-search-mcp's message when a lookup finds nothing (`server.py`).
NOT_FOUND_PREFIX: Final = "no paper found"
MAX_ERROR: Final = 300
ARXIV_PDF: Final = "https://arxiv.org/pdf/{}"

ClientFactory = Callable[[dict[str, str]], httpx2.AsyncClient]
Match = Literal["arxiv", "doi", "title"]
PdfSource = Literal["arxiv", "open_access"]


class DiscoveryError(Exception):
    """A tool refused the request (`unreadable`) or a server could not be reached."""

    def __init__(self, message: str, *, unreachable: bool = False) -> None:
        super().__init__(message)
        self.unreachable = unreachable


def _default_client(headers: dict[str, str]) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30.0, read=120.0))


@dataclass(frozen=True)
class McpServer:
    """One MCP server and its service token. `client_factory` is for tests that
    serve the server in-process."""

    url: str
    token: str
    client_factory: ClientFactory | None = None

    async def call(
        self, calls: Sequence[tuple[str, dict[str, Any]]], headers: Mapping[str, str] = {}
    ) -> list[CallToolResult]:
        """Runs the tool calls in order in one session; a tool error is returned,
        not raised. Raises DiscoveryError(unreachable=True) when the server cannot
        be reached."""
        factory = self.client_factory or _default_client
        client = factory({"Authorization": f"Bearer {self.token}", **headers})
        results: list[CallToolResult] = []
        try:
            async with (
                client,
                streamable_http_client(self.url, http_client=client) as streams,
                ClientSession(streams[0], streams[1]) as session,
            ):
                await session.initialize()
                for name, arguments in calls:
                    results.append(await session.call_tool(name, arguments))
        except Exception as error:  # the transport wraps failures in task groups
            raise DiscoveryError(f"{self.url} is not reachable", unreachable=True) from error
        return results


def error_text(result: CallToolResult) -> str:
    text = " ".join(part.text for part in result.content if isinstance(part, TextContent))
    return " ".join(text.split())[:MAX_ERROR] or "no details"


def structured(result: CallToolResult) -> Any:
    """The tool's value: its structured content, unwrapped from FastMCP's `{"result": …}`."""
    content = result.structured_content
    if not isinstance(content, dict):
        return None
    return content["result"] if set(content) == {"result"} else content


class CitedEntry(BaseModel):
    """One key the chapter cites, with what its `.bib` entry says."""

    cite_key: str
    in_bib: bool
    title: str | None = None
    authors: list[str] = []
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None


async def cited_entries(
    latex: McpServer, project_id: str, file_path: str, bib_path: str | None
) -> list[CitedEntry]:
    """The chapter's cite keys in order of first citation, resolved in the `.bib`."""
    headers = {PROJECT_HEADER: project_id}
    parsed = (
        await latex.call(
            [(PARSE_TOOL, {"project_id": project_id, "file_path": file_path})], headers
        )
    )[0]
    if parsed.is_error:
        raise DiscoveryError(error_text(parsed))
    try:
        segments = [RawSegment.model_validate(item) for item in structured(parsed) or []]
    except (ValidationError, TypeError) as error:
        raise DiscoveryError(f"{PARSE_TOOL} returned malformed sentences") from error
    keys = list(dict.fromkeys(key for segment in segments for key in segment.cite_keys))
    if bib_path is None or not keys:
        return [CitedEntry(cite_key=key, in_bib=False) for key in keys]
    calls = [
        (BIB_TOOL, {"project_id": project_id, "bib_path": bib_path, "cite_key": key})
        for key in keys
    ]
    resolved = await latex.call(calls, headers)
    entries = []
    for key, result in zip(keys, resolved, strict=True):
        entry = None
        if not result.is_error:
            try:
                entry = BibEntry.model_validate(structured(result))
            except ValidationError:
                entry = None
        elif "no entry" not in error_text(result):
            # The .bib itself is unreadable (missing, not UTF-8): every key would fail.
            raise DiscoveryError(error_text(result))
        if entry is None:
            entries.append(CitedEntry(cite_key=key, in_bib=False))
        else:
            entries.append(
                CitedEntry(
                    cite_key=key,
                    in_bib=True,
                    title=entry.title,
                    authors=entry.authors,
                    year=entry.year,
                    doi=entry.doi,
                    arxiv_id=entry.arxiv_id,
                )  # fmt: skip
            )
    return entries


class LookupRequest(BaseModel):
    doi: str | None = None
    arxiv_id: str | None = None
    title: str | None = None


class LookupResult(BaseModel):
    """What was found for one entry. `match` says how: an exact identifier, or an
    identical title only, which deserves a second look."""

    found: bool
    match: Match | None = None
    title: str | None = None
    authors: list[str] = []
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    pdf_url: str | None = None
    pdf_source: PdfSource | None = None


def title_key(title: str) -> str:
    """A title compared without case, spaces or punctuation."""
    return re.sub(r"[\W_]+", "", title.casefold())


def _result(record: ExternalPaperRecord, match: Match) -> LookupResult:
    arxiv_id = record.arxiv_id
    if arxiv_id:
        pdf_url, source = ARXIV_PDF.format(arxiv_id), "arxiv"
    elif record.open_access_pdf_url and record.open_access_pdf_url.startswith("https://"):
        pdf_url, source = record.open_access_pdf_url, "open_access"
    else:
        pdf_url, source = None, None
    return LookupResult(
        found=True, match=match, title=record.title, authors=record.authors, year=record.year,
        doi=record.doi, arxiv_id=arxiv_id, pdf_url=pdf_url,
        pdf_source=source,  # type: ignore[arg-type]
    )  # fmt: skip


async def _lookup(academic: McpServer, identifier: str) -> ExternalPaperRecord | None:
    result = (await academic.call([(LOOKUP_TOOL, {"identifier": identifier})]))[0]
    if result.is_error:
        message = error_text(result)
        if message.startswith(NOT_FOUND_PREFIX):
            return None
        raise DiscoveryError(message)
    return ExternalPaperRecord.model_validate(structured(result))


async def look_up(academic: McpServer, request: LookupRequest) -> LookupResult:
    """One entry: by arXiv ID, else DOI, else an identical title."""
    if request.arxiv_id:
        record = await _lookup(academic, request.arxiv_id)
        if record is None:
            return LookupResult(found=False)
        if record.arxiv_id is None:
            record = record.model_copy(update={"arxiv_id": request.arxiv_id})
        return _result(record, "arxiv")
    if request.doi:
        record = await _lookup(academic, request.doi)
        return _result(record, "doi") if record else LookupResult(found=False)
    if request.title and len(request.title.strip()) >= 10:
        search = (await academic.call([(SEARCH_TOOL, {"claim_text": request.title, "limit": 3})]))[
            0
        ]
        if search.is_error:
            raise DiscoveryError(error_text(search))
        wanted = title_key(request.title)
        for item in structured(search) or []:
            candidate = CandidateCitation.model_validate(item)
            if title_key(candidate.title) != wanted:
                continue
            identifier = candidate.arxiv_id or candidate.doi
            record = await _lookup(academic, identifier) if identifier else None
            if record is None:
                return LookupResult(
                    found=True, match="title", title=candidate.title, authors=candidate.authors,
                    year=candidate.year, doi=candidate.doi, arxiv_id=candidate.arxiv_id,
                )  # fmt: skip
            return _result(record, "title")
    return LookupResult(found=False)
