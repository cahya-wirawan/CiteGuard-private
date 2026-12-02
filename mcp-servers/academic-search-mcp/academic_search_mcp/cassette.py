"""Recorded API responses ("cassettes") and a transport that replays them.

A cassette is a JSON list of exchanges: method, URL with sorted query, status,
content type and body. Request headers are never stored, so no API key ends up in
a cassette. An exchange marked `synthetic` was written by hand to stand for an
upstream "not found" that no real paper produces on demand; its `note` says why.

The cassettes live in the tests (`tests/cassettes/`); this module is in the package
so that the tests and the recorder (`tests/record_cassettes.py`, which needs network
access) share it.
"""

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx


def request_key(request: httpx.Request) -> str:
    query = urlencode(sorted(request.url.params.multi_items()))
    return f"{request.method} {request.url.copy_with(query=None)}?{query}"


def load(directory: Path, name: str) -> list[dict[str, Any]]:
    exchanges: list[dict[str, Any]] = json.loads((directory / f"{name}.json").read_text())
    return exchanges


class ReplayTransport(httpx.AsyncBaseTransport):
    """Answers from a cassette and fails loudly on any request it does not hold."""

    def __init__(self, directory: Path, *names: str) -> None:
        self.exchanges = {e["request"]: e for name in names for e in load(directory, name)}
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = request_key(request)
        if key not in self.exchanges:
            raise AssertionError(f"no recorded response for {key}")
        exchange = self.exchanges[key]
        return httpx.Response(
            exchange["status"],
            headers={"content-type": exchange["content_type"]},
            content=exchange["body"].encode(),
            request=request,
        )
