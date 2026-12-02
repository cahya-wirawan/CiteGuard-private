"""Re-record the cassettes from the live APIs (not a test; needs network access):

    uv run python mcp-servers/academic-search-mcp/tests/record_cassettes.py

Each scenario calls the server's tools as the tests do, so the recorded requests are
exactly the ones the tests replay. No API key is used or stored. Review the diff of
the cassettes before committing: upstream data (citation counts, scores) changes.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from academic_search_mcp.cassette import request_key
from academic_search_mcp.server import build_server, http_client
from academic_search_mcp.sources import Sources
from academic_search_mcp.throttle import ResponseCache
from fastmcp import Client
from fastmcp.exceptions import ToolError

CASSETTES = Path(__file__).parent / "cassettes"

NOT_FOUND = '{"error": "404 Not Found"}'

# name: (tool calls, synthetic 404s by request key with the reason)
SCENARIOS: dict[str, tuple[list[tuple[str, dict[str, Any]]], dict[str, str]]] = {
    "doi_openalex": ([("lookup_paper_by_identifier", {"identifier": "10.1038/nature14539"})], {}),
    "arxiv_openalex": ([("lookup_paper_by_identifier", {"identifier": "arXiv:1706.03762v7"})], {}),
    "openalex_id": ([("lookup_paper_by_identifier", {"identifier": "W2919115771"})], {}),
    "semantic_scholar_id": (
        [
            (
                "lookup_paper_by_identifier",
                {"identifier": "204e3073870fae3d05bcbc2f6a8e263d9b72e776"},
            )
        ],
        {},
    ),
    "doi_fallback_semantic_scholar": (
        [("lookup_paper_by_identifier", {"identifier": "https://doi.org/10.18653/v1/N18-3011"})],
        {
            "GET https://api.openalex.org/works/doi:10.18653/v1/n18-3011?select=": (
                "The 404 stands for a DOI it lacks, to exercise the Semantic Scholar fallback"
            )
        },
    ),
    "arxiv_fallback_arxiv_api": (
        [("lookup_paper_by_identifier", {"identifier": "1706.03762"})],
        {
            "GET https://api.openalex.org/works/doi:10.48550/arxiv.1706.03762?select=": (
                "OpenAlex has this preprint; the 404 stands for a new preprint it lacks, to "
                "exercise the arXiv API fallback"
            )
        },
    ),
    "not_found": (
        [("lookup_paper_by_identifier", {"identifier": "10.9999/citeguard.missing"})],
        {},
    ),
    "search": (
        [
            (
                "search_candidate_citations",
                {
                    "claim_text": "Self-attention models outperform recurrent networks on "
                    "machine translation \\citep{vaswani2017}.",
                    "year_min": 2015,
                    "limit": 5,
                },
            )
        ],
        {},
    ),
}


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, synthetic: dict[str, str]) -> None:
        self.live = httpx.AsyncHTTPTransport()
        self.synthetic = synthetic
        self.exchanges: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        key = request_key(request)
        note = next((n for prefix, n in self.synthetic.items() if key.startswith(prefix)), None)
        if note is not None:
            response = httpx.Response(
                404, headers={"content-type": "application/json"}, content=NOT_FOUND.encode()
            )
        else:
            # Keyless Semantic Scholar calls share one busy pool: retry a 429 while
            # recording (the server itself reports it to the agent instead).
            for attempt in range(10):
                response = await self.live.handle_async_request(request)
                await response.aread()
                if response.status_code != 429:
                    break
                await asyncio.sleep(10 * (attempt + 1))
        exchange: dict[str, Any] = {
            "request": key,
            "status": response.status_code,
            "content_type": response.headers.get("content-type", ""),
            "body": response.content.decode(),
        }
        if note is not None:
            exchange |= {"synthetic": True, "note": note}
        self.exchanges.append(exchange)
        # The body is already decompressed, so it goes back without its encoding header.
        return httpx.Response(
            response.status_code,
            headers={"content-type": exchange["content_type"]},
            content=response.content,
            request=request,
        )


async def record(
    name: str, calls: list[tuple[str, dict[str, Any]]], synthetic: dict[str, str]
) -> None:
    transport = RecordingTransport(synthetic)
    sources = Sources(http_client(transport), ResponseCache())
    async with Client(build_server("recording", sources)) as client:
        for tool, arguments in calls:
            try:
                await client.call_tool(tool, arguments)
            except ToolError as error:
                print(f"  {name}: {tool} -> {error}")
    CASSETTES.mkdir(exist_ok=True)
    (CASSETTES / f"{name}.json").write_text(
        json.dumps(transport.exchanges, indent=2, ensure_ascii=False) + "\n"
    )
    print(f"{name}: {[(e['status'], e['request'][:90]) for e in transport.exchanges]}")


async def main() -> None:
    for name, (calls, synthetic) in SCENARIOS.items():
        await record(name, calls, synthetic)


if __name__ == "__main__":
    asyncio.run(main())
