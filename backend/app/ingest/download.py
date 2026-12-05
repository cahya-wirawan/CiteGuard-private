"""Downloading a reference PDF the author approved (W4-01, TDD §5.0).

The address comes from the author's request, so the download must not become a
way into the stack or the host's network (server-side request forgery):

- only `https` on the default port, without credentials in the URL;
- before each request the host's addresses are resolved, and the download is
  refused unless every one is a public address: no loopback, private,
  link-local (cloud metadata), shared, multicast or reserved range;
- after connecting, the peer's address is checked again, so a name that
  resolves differently the second time (DNS rebinding) is caught before the
  body is read;
- redirects are followed by hand, at most three, each checked the same way;
- environment proxies are ignored, the body is capped at `PAPER_MAX_MB`, and it
  must start with `%PDF-`.

The PDF is written under `.staging/` and renamed into place once complete.
`.bib` `url` fields are never followed: the URL is the one the author approved
in the review table, from academic-search-mcp's lookup.
"""

import asyncio
import hashlib
import ipaddress
import os
import socket
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Final

import httpx

from app.papers.storage import PDF_MAGIC

MAX_REDIRECTS: Final = 3
# The whole download, connection to last byte.
DEADLINE_SECONDS: Final = 300.0
USER_AGENT: Final = "CiteGuard/1 (reference PDF download)"
REDIRECTS: Final = frozenset({301, 302, 303, 307, 308})
# Answers worth a retry by redelivery; any other error status is final.
TRANSIENT_STATUSES: Final = frozenset({408, 425, 429, 500, 502, 503, 504})

Resolver = Callable[[str], Awaitable[list[str]]]


class DownloadFailed(Exception):
    """The PDF could not be downloaded. `permanent` failures (a refused address,
    not a PDF, too large, 404) are not retried; the message is a sentence for
    the author."""

    def __init__(self, message: str, *, permanent: bool) -> None:
        super().__init__(message)
        self.permanent = permanent


def _refused(message: str) -> DownloadFailed:
    return DownloadFailed(message, permanent=True)


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def checked_url(url: httpx.URL) -> httpx.URL:
    if url.scheme != "https":
        raise _refused("Only https addresses are downloaded.")
    if url.userinfo:
        raise _refused("The address must not contain a user name or password.")
    if url.port not in (None, 443):
        raise _refused("Only the default https port is allowed.")
    if not url.host:
        raise _refused("The address has no host.")
    return url


async def _check_host(host: str, resolver: Resolver) -> None:
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = await resolver(host)
        except OSError:
            raise DownloadFailed(f"{host} could not be resolved.", permanent=False) from None
    if not addresses or not all(is_public(address) for address in addresses):
        raise _refused(f"{host} is not a public address.")


def _peer_is_public(response: httpx.Response) -> bool:
    """False when the connection went to a non-public address. Transports
    without a network stream (tests) have nothing to check."""
    stream = response.extensions.get("network_stream")
    if stream is None:
        return True
    peer = stream.get_extra_info("server_addr")
    return peer is None or is_public(str(peer[0]))


class PdfDownloader:
    def __init__(
        self,
        max_bytes: int,
        *,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.max_bytes = max_bytes
        self.resolver = resolver
        self.transport = transport

    async def __call__(self, url: str, target: Path) -> str:
        """Downloads `url` to `target` and returns the PDF's SHA-256."""
        try:
            async with asyncio.timeout(DEADLINE_SECONDS):
                return await self._download(url, target)
        except TimeoutError:
            raise DownloadFailed("The download took too long.", permanent=False) from None
        except httpx.TransportError:
            raise DownloadFailed("The server could not be reached.", permanent=False) from None

    async def _download(self, url: str, target: Path) -> str:
        try:
            current = checked_url(httpx.URL(url))
        except httpx.InvalidURL:
            raise _refused("The address is not a valid URL.") from None
        async with httpx.AsyncClient(
            transport=self.transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={"User-Agent": USER_AGENT, "Accept": "application/pdf"},
        ) as client:
            for _ in range(MAX_REDIRECTS + 1):
                await _check_host(current.host, self.resolver)
                async with client.stream("GET", current) as response:
                    if not _peer_is_public(response):
                        raise _refused(f"{current.host} is not a public address.")
                    if response.status_code in REDIRECTS and "location" in response.headers:
                        current = checked_url(current.join(response.headers["location"]))
                        continue
                    if response.status_code != 200:
                        raise DownloadFailed(
                            f"The server answered {response.status_code}.",
                            permanent=response.status_code not in TRANSIENT_STATUSES,
                        )
                    return await self._save(response, target)
        raise _refused(f"More than {MAX_REDIRECTS} redirects.")

    async def _save(self, response: httpx.Response, target: Path) -> str:
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > self.max_bytes:
            raise _refused(f"The PDF is larger than {self.max_bytes // (1024 * 1024)} MB.")
        staging = target.parent.parent / ".staging"
        await asyncio.to_thread(staging.mkdir, parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=staging, suffix=".pdf")
        path = Path(name)
        digest = hashlib.sha256()
        size = 0
        head = b""
        try:
            with os.fdopen(descriptor, "wb") as file:
                async for chunk in response.aiter_bytes():
                    if len(head) < len(PDF_MAGIC):
                        head += chunk[: len(PDF_MAGIC) - len(head)]
                        if not PDF_MAGIC.startswith(head):
                            raise _refused("The address does not serve a PDF.")
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise _refused(
                            f"The PDF is larger than {self.max_bytes // (1024 * 1024)} MB."
                        )
                    digest.update(chunk)
                    file.write(chunk)
                file.flush()
                os.fsync(file.fileno())
            if head != PDF_MAGIC:
                raise _refused("The address does not serve a PDF.")
            await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(path.replace, target)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return digest.hexdigest()
