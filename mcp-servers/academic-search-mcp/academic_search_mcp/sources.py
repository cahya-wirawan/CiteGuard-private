"""The three scholarly APIs (TDD §4.3) and how their records map to the contracts.

- OpenAlex is the primary source: a DOI, an arXiv ID (as its arXiv DOI) and an
  OpenAlex ID are looked up there, and searches run there. Since February 2026
  OpenAlex ignores `mailto` and meters keyless use: single lookups stay free, but a
  search costs 10 credits of a $0.10 daily budget, about 100 searches a day. A free
  OPENALEX_API_KEY raises that tenfold; it is sent as a header, never in a URL.
- Semantic Scholar answers Semantic Scholar IDs, and DOIs that OpenAlex lacks.
- The arXiv API answers arXiv IDs that OpenAlex lacks, typically new preprints.

Every request goes through `Upstream`, which applies the rate limit and the cache
and turns HTTP failures into `UpstreamError` with a message for the agent.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
from citeguard_contracts import CandidateCitation, ExternalPaperRecord
from defusedxml import ElementTree

from academic_search_mcp.throttle import CachedResponse, ResponseCache, TokenBucket

OPENALEX = "https://api.openalex.org"
SEMANTIC_SCHOLAR = "https://api.semanticscholar.org/graph/v1"
ARXIV = "https://export.arxiv.org/api/query"
OPENALEX_SELECT = (
    "id,doi,display_name,publication_year,authorships,abstract_inverted_index,"
    "best_oa_location,locations,cited_by_count"
)
S2_FIELDS = "title,authors,year,externalIds,abstract,openAccessPdf,citationCount"
ATOM = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


class UpstreamError(Exception):
    """A request failed in a way the agent should hear about."""


@dataclass
class Upstream:
    name: str
    bucket: TokenBucket
    headers: dict[str, str] = field(default_factory=dict)


class Sources:
    def __init__(
        self,
        http: httpx.AsyncClient,
        cache: ResponseCache,
        openalex_key: str | None = None,
        semantic_scholar_key: str | None = None,
    ) -> None:
        self.http, self.cache = http, cache
        self.openalex = Upstream(
            "OpenAlex",
            # Documented limits: 10 requests per second without a key, 30 with one.
            TokenBucket(rate=25 if openalex_key else 8, burst=5),
            {"Authorization": f"Bearer {openalex_key}"} if openalex_key else {},
        )
        self.semantic_scholar = Upstream(
            "Semantic Scholar",
            # Keyless calls share one pool; a key allows 1 request per second.
            TokenBucket(rate=1, burst=1),
            {"x-api-key": semantic_scholar_key} if semantic_scholar_key else {},
        )
        # arXiv asks for no more than one request every three seconds.
        self.arxiv = Upstream("arXiv", TokenBucket(rate=1 / 3, burst=1))

    async def get(self, upstream: Upstream, url: str, params: dict[str, str]) -> CachedResponse:
        """200 or 404 with the parsed body (JSON, or text for XML). Raises UpstreamError."""
        key = f"{url}?{urlencode(sorted(params.items()))}"
        if (cached := self.cache.get(key)) is not None:
            return cached
        await upstream.bucket.acquire()
        try:
            response = await self.http.get(url, params=params, headers=upstream.headers)
        except httpx.TimeoutException:
            raise UpstreamError(
                f"{upstream.name} did not answer in time; try again later"
            ) from None
        except httpx.HTTPError:
            raise UpstreamError(f"{upstream.name} is unreachable; try again later") from None
        if response.status_code == 429:
            raise UpstreamError(f"{upstream.name} is rate limiting requests; try again later")
        if response.status_code in (401, 403):
            raise UpstreamError(f"{upstream.name} refused the request (check its API key)")
        if response.status_code not in (200, 404):
            raise UpstreamError(f"{upstream.name} answered {response.status_code}")
        if "json" in response.headers.get("content-type", ""):
            body: Any = json.loads(response.text) if response.text else None
        else:
            body = response.text
        result = CachedResponse(response.status_code, body)
        self.cache.put(key, result)
        return result

    # --- lookups ------------------------------------------------------------

    async def openalex_work(self, path: str, identifier: str) -> ExternalPaperRecord | None:
        response = await self.get(
            self.openalex, f"{OPENALEX}/works/{path}", {"select": OPENALEX_SELECT}
        )
        if response.status == 404 or not isinstance(response.body, dict):
            return None
        return openalex_record(response.body, identifier)

    async def semantic_scholar_paper(
        self, paper_id: str, identifier: str
    ) -> ExternalPaperRecord | None:
        response = await self.get(
            self.semantic_scholar, f"{SEMANTIC_SCHOLAR}/paper/{paper_id}", {"fields": S2_FIELDS}
        )
        if response.status == 404 or not isinstance(response.body, dict):
            return None
        return semantic_scholar_record(response.body, identifier)

    async def arxiv_paper(self, arxiv_id: str) -> ExternalPaperRecord | None:
        response = await self.get(self.arxiv, ARXIV, {"id_list": arxiv_id, "max_results": "1"})
        if response.status == 404 or not isinstance(response.body, str):
            return None
        return arxiv_record(response.body, arxiv_id)

    # --- search -------------------------------------------------------------

    async def search(self, query: str, year_min: int | None, limit: int) -> list[CandidateCitation]:
        params = {"search": query, "per_page": str(limit)}
        if year_min is not None:
            params["filter"] = f"from_publication_date:{year_min}-01-01"
        response = await self.get(self.openalex, f"{OPENALEX}/works", params)
        results = response.body.get("results", []) if isinstance(response.body, dict) else []
        scored = [r for r in results if r.get("display_name") or r.get("title")]
        top = max((float(r.get("relevance_score") or 0) for r in scored), default=0.0)
        return [
            CandidateCitation(
                source="openalex",
                title=_title(work),
                authors=_openalex_authors(work),
                year=work.get("publication_year"),
                doi=_strip_doi(work.get("doi")),
                arxiv_id=_openalex_arxiv(work),
                relevance=round(float(work.get("relevance_score") or 0) / top, 4) if top else 0.0,
            )
            for work in scored
        ]


# --- mapping ---------------------------------------------------------------


def _strip_doi(value: str | None) -> str | None:
    if not value:
        return None
    return re.sub(r"^https?://(dx\.)?doi\.org/", "", value.strip(), flags=re.I).lower() or None


def _title(work: dict[str, Any]) -> str:
    return " ".join(str(work.get("display_name") or work.get("title") or "").split())


def _openalex_authors(work: dict[str, Any]) -> list[str]:
    return [
        a["author"]["display_name"]
        for a in work.get("authorships") or []
        if (a.get("author") or {}).get("display_name")
    ]


def _arxiv_from(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(
        r"(?:arxiv\.org/(?:abs|pdf)/|10\.48550/arxiv\.)(\d{4}\.\d{4,5}|[a-z\-]+/\d{7})",
        text,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


def _openalex_arxiv(work: dict[str, Any]) -> str | None:
    for candidate in [work.get("doi")] + [
        value
        for location in work.get("locations") or []
        for value in (location.get("landing_page_url"), location.get("pdf_url"))
    ]:
        if found := _arxiv_from(candidate):
            return found
    return None


def _abstract(inverted: dict[str, list[int]] | None) -> str | None:
    """OpenAlex stores abstracts as word -> positions."""
    if not inverted:
        return None
    words: dict[int, str] = {}
    for word, positions in inverted.items():
        for position in positions:
            words[position] = word
    return " ".join(words[i] for i in sorted(words)) or None


def openalex_record(work: dict[str, Any], identifier: str) -> ExternalPaperRecord:
    best = work.get("best_oa_location") or {}
    return ExternalPaperRecord(
        identifier=identifier,
        source="openalex",
        title=_title(work),
        authors=_openalex_authors(work),
        year=work.get("publication_year"),
        doi=_strip_doi(work.get("doi")),
        arxiv_id=_openalex_arxiv(work),
        abstract=_abstract(work.get("abstract_inverted_index")),
        open_access_pdf_url=best.get("pdf_url") or None,
        citation_count=work.get("cited_by_count"),
    )


def semantic_scholar_record(paper: dict[str, Any], identifier: str) -> ExternalPaperRecord:
    ids = paper.get("externalIds") or {}
    pdf = paper.get("openAccessPdf") or {}
    return ExternalPaperRecord(
        identifier=identifier,
        source="semantic_scholar",
        title=" ".join(str(paper.get("title") or "").split()),
        authors=[a["name"] for a in paper.get("authors") or [] if a.get("name")],
        year=paper.get("year"),
        doi=_strip_doi(ids.get("DOI")),
        arxiv_id=ids.get("ArXiv"),
        abstract=paper.get("abstract") or None,
        open_access_pdf_url=pdf.get("url") or None,
        citation_count=paper.get("citationCount"),
    )


def arxiv_record(feed: str, arxiv_id: str) -> ExternalPaperRecord | None:
    root = ElementTree.fromstring(feed)
    entry = root.find("atom:entry", ATOM)
    if entry is None:
        return None
    entry_id = entry.findtext("atom:id", "", ATOM)
    title = " ".join(entry.findtext("atom:title", "", ATOM).split())
    if "api/errors" in entry_id or not title:
        return None
    pdf = next(
        (
            link.get("href")
            for link in entry.findall("atom:link", ATOM)
            if link.get("title") == "pdf" or link.get("type") == "application/pdf"
        ),
        None,
    )
    published = entry.findtext("atom:published", "", ATOM)
    return ExternalPaperRecord(
        identifier=arxiv_id,
        source="arxiv",
        title=title,
        authors=[
            " ".join(a.findtext("atom:name", "", ATOM).split())
            for a in entry.findall("atom:author", ATOM)
        ],
        year=int(published[:4]) if published[:4].isdigit() else None,
        doi=_strip_doi(entry.findtext("arxiv:doi", None, ATOM)),
        arxiv_id=arxiv_id,
        abstract=" ".join(entry.findtext("atom:summary", "", ATOM).split()) or None,
        open_access_pdf_url=pdf,
        citation_count=None,
    )
