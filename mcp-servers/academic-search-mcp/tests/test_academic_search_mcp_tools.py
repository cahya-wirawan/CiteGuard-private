"""academic-search-mcp against recorded API responses (cassettes.py): identifier
validation, lookups with their fallbacks, search, rate limiting, the cache and
upstream failures. No test touches the network."""

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest
from academic_search_mcp import identifiers
from academic_search_mcp.cassette import ReplayTransport
from academic_search_mcp.server import build_server, http_client, search_query
from academic_search_mcp.sources import Sources
from academic_search_mcp.throttle import CachedResponse, ResponseCache, TokenBucket
from fastmcp import Client
from fastmcp.exceptions import ToolError

CASSETTES = Path(__file__).parent / "cassettes"

CLAIM = (
    "Self-attention models outperform recurrent networks on machine translation "
    "\\citep{vaswani2017}."
)

ClientFactory = Callable[..., Any]


@pytest.fixture
async def replay() -> AsyncIterator[ClientFactory]:
    """replay("cassette", ...) -> (client, transport): a connected client whose HTTP
    requests are answered from the named cassettes."""
    async with AsyncExitStack() as stack:

        async def open_client(*cassettes: str, **keys: str) -> tuple[Client[Any], ReplayTransport]:
            transport = ReplayTransport(CASSETTES, *cassettes)
            sources = Sources(http_client(transport), ResponseCache(), **keys)
            client = await stack.enter_async_context(Client(build_server("token", sources)))
            return client, transport

        yield open_client


async def lookup(client: Client[Any], identifier: str) -> dict[str, Any]:
    result = await client.call_tool("lookup_paper_by_identifier", {"identifier": identifier})
    assert result.structured_content is not None
    return result.structured_content


# --- identifier validation ---------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "kind", "value"),
    [
        ("10.1038/nature14539", "doi", "10.1038/nature14539"),
        ("https://doi.org/10.1038/NATURE14539", "doi", "10.1038/nature14539"),
        ("doi:10.18653/v1/N18-3011", "doi", "10.18653/v1/n18-3011"),
        ("1706.03762", "arxiv", "1706.03762"),
        ("arXiv:1706.03762v7", "arxiv", "1706.03762"),
        ("https://arxiv.org/abs/2105.01234v2", "arxiv", "2105.01234"),
        ("https://arxiv.org/pdf/1706.03762.pdf", "arxiv", "1706.03762"),
        ("hep-th/9901001", "arxiv", "hep-th/9901001"),
        ("W2919115771", "openalex", "W2919115771"),
        ("https://openalex.org/W2919115771", "openalex", "W2919115771"),
        ("204e3073870fae3d05bcbc2f6a8e263d9b72e776", "semantic_scholar",
         "204e3073870fae3d05bcbc2f6a8e263d9b72e776"),
        ("CorpusId:13756489", "semantic_scholar", "CorpusId:13756489"),
    ],
)  # fmt: skip
def test_identifiers_are_normalised(raw: str, kind: str, value: str) -> None:
    parsed = identifiers.parse(raw)
    assert (parsed.kind, parsed.value) == (kind, value)


@pytest.mark.parametrize(
    "raw",
    [
        "Attention Is All You Need",
        "Vaswani et al. 2017",
        "transformers",
        "",
        "   ",
        "10.1038",
        "doi:nature14539",
        "1706.037",
        "arXiv:attention",
        "W12",
        "https://example.org/paper.pdf",
        "10.1038/nature14539; DROP TABLE papers",
        "x" * 201,
    ],
)
async def test_free_text_is_rejected(replay: ClientFactory, raw: str) -> None:
    client, transport = await replay()
    with pytest.raises(ToolError, match="search_candidate_citations"):
        await lookup(client, raw)
    assert transport.requests == []  # rejected before any request


# --- lookups -----------------------------------------------------------------


async def test_doi_from_openalex(replay: ClientFactory) -> None:
    client, _ = await replay("doi_openalex")
    record = await lookup(client, "10.1038/nature14539")
    assert record["source"] == "openalex"
    assert (record["title"], record["year"], record["doi"]) == (
        "Deep learning",
        2015,
        "10.1038/nature14539",
    )
    assert record["authors"][:3] == ["Yann LeCun", "Yoshua Bengio", "Geoffrey E. Hinton"]
    assert record["citation_count"] > 100_000


async def test_arxiv_id_through_openalex(replay: ClientFactory) -> None:
    client, transport = await replay("arxiv_openalex")
    record = await lookup(client, "arXiv:1706.03762v7")
    assert (record["source"], record["arxiv_id"], record["identifier"]) == (
        "openalex",
        "1706.03762",
        "1706.03762",
    )
    assert record["title"] == "Attention Is All You Need"
    # The abstract is rebuilt from OpenAlex's inverted index.
    assert record["abstract"].startswith("The dominant sequence transduction models")
    assert "doi:10.48550/arxiv.1706.03762" in str(transport.requests[0].url)


async def test_openalex_id(replay: ClientFactory) -> None:
    client, _ = await replay("openalex_id")
    assert (await lookup(client, "https://openalex.org/W2919115771"))[
        "doi"
    ] == "10.1038/nature14539"


async def test_semantic_scholar_id(replay: ClientFactory) -> None:
    client, _ = await replay("semantic_scholar_id")
    record = await lookup(client, "204e3073870fae3d05bcbc2f6a8e263d9b72e776")
    assert record["source"] == "semantic_scholar"
    assert record["arxiv_id"] == "1706.03762"
    assert record["open_access_pdf_url"] == "https://arxiv.org/pdf/1706.03762"


async def test_doi_falls_back_to_semantic_scholar(replay: ClientFactory) -> None:
    client, transport = await replay("doi_fallback_semantic_scholar")
    record = await lookup(client, "https://doi.org/10.18653/v1/N18-3011")
    assert record["source"] == "semantic_scholar"
    assert record["title"] == "Construction of the Literature Graph in Semantic Scholar"
    assert [r.url.host for r in transport.requests] == [
        "api.openalex.org",
        "api.semanticscholar.org",
    ]


async def test_arxiv_id_falls_back_to_the_arxiv_api(replay: ClientFactory) -> None:
    client, _ = await replay("arxiv_fallback_arxiv_api")
    record = await lookup(client, "1706.03762")
    assert (record["source"], record["arxiv_id"], record["year"]) == ("arxiv", "1706.03762", 2017)
    assert record["authors"][0] == "Ashish Vaswani"
    assert record["open_access_pdf_url"] == "https://arxiv.org/pdf/1706.03762v7"
    assert record["citation_count"] is None


async def test_unknown_doi_is_not_found_anywhere(replay: ClientFactory) -> None:
    client, transport = await replay("not_found")
    with pytest.raises(ToolError, match="no paper found for doi 10.9999/citeguard.missing"):
        await lookup(client, "10.9999/citeguard.missing")
    assert len(transport.requests) == 2


async def test_repeated_lookups_are_cached(replay: ClientFactory) -> None:
    client, transport = await replay("doi_openalex", "not_found")
    for _ in range(3):
        await lookup(client, "10.1038/nature14539")
        with pytest.raises(ToolError):
            await lookup(client, "10.9999/citeguard.missing")
    assert len(transport.requests) == 3  # one OpenAlex hit, plus the two "not found" answers


# --- search ------------------------------------------------------------------


async def test_search_returns_ranked_candidates(replay: ClientFactory) -> None:
    client, transport = await replay("search")
    result = await client.call_tool(
        "search_candidate_citations", {"claim_text": CLAIM, "year_min": 2015, "limit": 5}
    )
    assert result.structured_content is not None
    candidates = result.structured_content["result"]
    assert len(candidates) == 5
    relevance = [c["relevance"] for c in candidates]
    assert relevance[0] == 1.0 and relevance == sorted(relevance, reverse=True)
    assert all(c["source"] == "openalex" and c["cite_key"] is None for c in candidates)
    assert all(c["year"] >= 2015 for c in candidates)
    assert any(c["arxiv_id"] for c in candidates)
    params = transport.requests[0].url.params
    assert params["filter"] == "from_publication_date:2015-01-01"
    assert params["search"] == (
        "Self-attention models outperform recurrent networks on machine translation ."
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"claim_text": "short"}, "at least 10"),
        ({"claim_text": "x" * 2001}, "at most 2000"),
        ({"claim_text": CLAIM, "limit": 0}, "greater than or equal to 1"),
        ({"claim_text": CLAIM, "limit": 21}, "less than or equal to 20"),
        ({"claim_text": CLAIM, "year_min": 1800}, "greater than or equal to 1900"),
        ({"claim_text": "\\cite{a} \\textbf{} $x$ ~"}, "too little text"),
    ],
)
async def test_search_validates_its_input(
    replay: ClientFactory, arguments: dict[str, Any], message: str
) -> None:
    client, transport = await replay()
    with pytest.raises(ToolError, match=message):
        await client.call_tool("search_candidate_citations", arguments)
    assert transport.requests == []


def test_search_query_removes_latex_and_boolean_operators() -> None:
    assert search_query("BERT AND GPT \\citet*[p.~4]{devlin2019} reach \\textbf{90}\\%") == (
        "BERT and GPT reach 90 %"
    )


# --- upstream failures and keys ----------------------------------------------


class Answer(httpx.AsyncBaseTransport):
    def __init__(self, status: int | None = None, error: Exception | None = None) -> None:
        self.status, self.error = status, error
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return httpx.Response(self.status or 200, json={}, request=request)


@pytest.mark.parametrize(
    ("transport", "message"),
    [
        (Answer(429), "OpenAlex is rate limiting requests"),
        (Answer(403), "refused the request"),
        (Answer(503), "OpenAlex answered 503"),
        (Answer(error=httpx.ReadTimeout("slow")), "did not answer in time"),
        (Answer(error=httpx.ConnectError("down")), "unreachable"),
    ],
)
async def test_upstream_failures_become_tool_errors(transport: Answer, message: str) -> None:
    sources = Sources(http_client(transport), ResponseCache())
    async with Client(build_server("token", sources)) as client:
        with pytest.raises(ToolError, match=message):
            await lookup(client, "10.1038/nature14539")
        # A failure is not cached: the next call asks again.
        with pytest.raises(ToolError):
            await lookup(client, "10.1038/nature14539")
    assert len(transport.requests) == 2


async def test_api_keys_go_in_headers_not_urls(replay: ClientFactory) -> None:
    client, transport = await replay(
        "doi_fallback_semantic_scholar", openalex_key="oa-secret", semantic_scholar_key="s2-secret"
    )
    await lookup(client, "10.18653/v1/N18-3011")
    openalex, semantic_scholar = transport.requests
    assert openalex.headers["authorization"] == "Bearer oa-secret"
    assert semantic_scholar.headers["x-api-key"] == "s2-secret"
    for request in transport.requests:
        assert "secret" not in str(request.url)
        assert request.headers["user-agent"].startswith("CiteGuard/")


# --- rate limiting and cache -------------------------------------------------


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 6))
        self.now += seconds


async def test_token_bucket_spaces_requests() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=1 / 3, burst=1, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        await bucket.acquire()
    assert clock.slept == [3.0, 3.0]  # arXiv: one request every three seconds
    clock.now += 10
    await bucket.acquire()  # a token has refilled meanwhile
    assert clock.slept == [3.0, 3.0]


async def test_token_bucket_allows_a_burst() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=8, burst=5, clock=clock, sleep=clock.sleep)
    for _ in range(6):
        await bucket.acquire()
    assert clock.slept == [0.125]


def test_cache_expires_and_evicts() -> None:
    clock = FakeClock()
    cache = ResponseCache(max_entries=2, ttl=100, not_found_ttl=10, clock=clock)
    cache.put("found", CachedResponse(200, {"a": 1}))
    cache.put("missing", CachedResponse(404, None))
    clock.now = 11
    assert cache.get("missing") is None  # "not found" expires sooner
    assert cache.get("found") is not None
    cache.put("b", CachedResponse(200, {}))
    cache.put("c", CachedResponse(200, {}))
    assert cache.get("found") is None  # least recently used, evicted
    clock.now = 200
    assert cache.get("c") is None


async def test_tools_are_listed(replay: ClientFactory) -> None:
    client, _ = await replay()
    tools = {tool.name: tool for tool in await client.list_tools()}
    assert set(tools) == {"lookup_paper_by_identifier", "search_candidate_citations"}
    for tool in tools.values():
        assert tool.annotations is not None and tool.annotations.read_only_hint is True
