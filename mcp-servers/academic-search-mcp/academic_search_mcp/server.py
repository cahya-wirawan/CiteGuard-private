"""The academic-search-mcp server: external scholarly metadata (TDD §4.3).

`lookup_paper_by_identifier` resolves one exact identifier; free text is
rejected. `search_candidate_citations` (for `revision_patcher` only) searches
OpenAlex for papers that could support a claim.
"""

import os
import re
from typing import Annotated

import httpx
from citeguard_contracts import CandidateCitation, ExternalPaperRecord
from citeguard_mcp import create_server, load_token, serve
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from academic_search_mcp import __version__, identifiers
from academic_search_mcp.sources import Sources, UpstreamError
from academic_search_mcp.throttle import ResponseCache

NAME = "academic-search-mcp"
PORT = 8003
TIMEOUT = httpx.Timeout(10.0, connect=5.0)

INSTRUCTIONS = (
    "Looks up scholarly papers in OpenAlex, Semantic Scholar and arXiv by exact "
    "identifier, and searches for papers that could support a claim."
)


def http_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=TIMEOUT,
        transport=transport,
        follow_redirects=True,
        headers={"User-Agent": f"CiteGuard/{__version__} (academic-search-mcp)"},
    )


def search_query(claim_text: str) -> str:
    """The claim as a plain search query: citations and LaTeX commands removed, and
    OpenAlex's boolean operators lower-cased so they are searched as words."""
    text = re.sub(r"\\cite\w*\*?(\[[^\]]*\])*\{[^}]*\}", " ", claim_text)
    text = re.sub(r"\\[A-Za-z]+\*?", " ", text)
    text = re.sub(r"[{}$\\~]", " ", text)
    text = re.sub(r"\b(AND|OR|NOT)\b", lambda m: m.group(0).lower(), text)
    return " ".join(text.split())


def build_server(
    token: str,
    sources: Sources | None = None,
    openalex_key: str | None = None,
    semantic_scholar_key: str | None = None,
) -> FastMCP:
    server = create_server(NAME, __version__, token, INSTRUCTIONS)
    if sources is None:
        sources = Sources(http_client(), ResponseCache(), openalex_key, semantic_scholar_key)

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
    async def lookup_paper_by_identifier(identifier: str) -> ExternalPaperRecord:
        """Fetch a paper's metadata, abstract, open-access PDF URL and citation count
        by exact identifier: a DOI (10.…), an arXiv ID (2105.01234), an OpenAlex work
        ID (W…) or a Semantic Scholar paper ID. Titles and free text are refused."""
        try:
            parsed = identifiers.parse(identifier)
        except identifiers.IdentifierError as error:
            raise ToolError(str(error)) from None
        try:
            record = None
            if parsed.kind == "doi":
                record = await sources.openalex_work(f"doi:{parsed.value}", parsed.value)
                record = record or await sources.semantic_scholar_paper(
                    f"DOI:{parsed.value}", parsed.value
                )
            elif parsed.kind == "arxiv":
                record = await sources.openalex_work(
                    f"doi:10.48550/arxiv.{parsed.value}", parsed.value
                )
                if record is not None and record.arxiv_id is None:
                    record = record.model_copy(update={"arxiv_id": parsed.value})
                record = record or await sources.arxiv_paper(parsed.value)
            elif parsed.kind == "openalex":
                record = await sources.openalex_work(parsed.value, parsed.value)
            else:
                record = await sources.semantic_scholar_paper(parsed.value, parsed.value)
        except UpstreamError as error:
            raise ToolError(str(error)) from None
        if record is None:
            raise ToolError(f"no paper found for {parsed.kind} {parsed.value}")
        return record

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
    async def search_candidate_citations(
        claim_text: Annotated[str, Field(min_length=10, max_length=2000)],
        year_min: Annotated[int | None, Field(ge=1900, le=2100)] = None,
        limit: Annotated[int, Field(ge=1, le=20)] = 5,
    ) -> list[CandidateCitation]:
        """Find papers that could support or replace the citation of a claim, most
        relevant first. relevance is the OpenAlex score relative to the best hit (1.0)."""
        query = search_query(claim_text)
        if len(query) < 10:
            raise ToolError("the claim has too little text to search for")
        try:
            return await sources.search(query, year_min, limit)
        except UpstreamError as error:
            raise ToolError(str(error)) from None

    return server


def main() -> None:
    serve(
        build_server(
            load_token(),
            openalex_key=os.environ.get("OPENALEX_API_KEY") or None,
            semantic_scholar_key=os.environ.get("SEMANTIC_SCHOLAR_API_KEY") or None,
        ),
        PORT,
    )
