"""Downloading an approved reference PDF (W4-01): only public https addresses,
redirects checked hop by hop, the peer checked after connecting, a size cap and
the PDF header. The network is a mock transport; nothing leaves the test."""

import hashlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.ingest.download import DownloadFailed, PdfDownloader, is_public

PDF = b"%PDF-1.7\n" + b"x" * 1000 + b"\n%%EOF\n"
PUBLIC = "93.184.215.14"


def resolver(table: dict[str, list[str]]) -> Callable[[str], Any]:
    async def resolve(host: str) -> list[str]:
        if host not in table:
            raise OSError("no such host")
        return table[host]

    return resolve


class Peer:
    """A network stream whose peer is `address`."""

    def __init__(self, address: str) -> None:
        self.address = address

    def get_extra_info(self, name: str) -> Any:
        return (self.address, 443) if name == "server_addr" else None


def downloader(
    handler: Callable[[httpx.Request], httpx.Response],
    hosts: dict[str, list[str]] | None = None,
    max_bytes: int = 1024 * 1024,
) -> PdfDownloader:
    return PdfDownloader(
        max_bytes,
        resolver=resolver(hosts if hosts is not None else {"papers.example": [PUBLIC]}),
        transport=httpx.MockTransport(handler),
    )


def pdf(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=PDF)


def leftovers(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


@pytest.fixture
def target(tmp_path: Path) -> Path:
    return tmp_path / "downloads" / "project" / "paper.pdf"


async def test_a_pdf_is_downloaded_hashed_and_moved_into_place(target: Path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return pdf(request)

    digest = await downloader(handler)("https://papers.example/a.pdf", target)
    assert digest == hashlib.sha256(PDF).hexdigest()
    assert target.read_bytes() == PDF
    assert leftovers(target.parents[1]) == [target]
    assert seen[0].headers["user-agent"].startswith("CiteGuard/")
    assert "@" not in seen[0].headers["user-agent"]


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://papers.example/a.pdf", "Only https"),
        ("https://user:secret@papers.example/a.pdf", "user name or password"),
        ("https://papers.example:8443/a.pdf", "default https port"),
        ("file:///etc/passwd", "Only https"),
        ("https://127.0.0.1/a.pdf", "not a public address"),
        ("https://[::1]/a.pdf", "not a public address"),
        ("https://169.254.169.254/latest/meta-data", "not a public address"),
        ("https://internal.example/a.pdf", "not a public address"),
        ("https://mixed.example/a.pdf", "not a public address"),
        ("https://mapped.example/a.pdf", "not a public address"),
        ("https://shared.example/a.pdf", "not a public address"),
    ],
)
async def test_addresses_outside_the_public_internet_are_refused(
    target: Path, url: str, message: str
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return pdf(request)

    hosts = {
        "papers.example": [PUBLIC],
        "internal.example": ["10.0.0.5"],
        "mixed.example": [PUBLIC, "192.168.1.1"],
        "mapped.example": ["::ffff:127.0.0.1"],
        "shared.example": ["100.64.0.1"],
    }
    with pytest.raises(DownloadFailed, match=message) as refused:
        await downloader(handler, hosts)(url, target)
    assert refused.value.permanent
    assert requests == []  # refused before any request
    assert not target.exists()


async def test_the_peer_is_checked_after_connecting(target: Path) -> None:
    """A name that resolved to a public address but connected to a private one."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=PDF, extensions={"network_stream": Peer("10.1.2.3")})

    with pytest.raises(DownloadFailed, match="not a public address"):
        await downloader(handler)("https://papers.example/a.pdf", target)
    assert not target.exists()


async def test_redirects_are_followed_and_checked_hop_by_hop(target: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/start":
            return httpx.Response(302, headers={"location": "/next"})
        if path == "/next":
            return httpx.Response(301, headers={"location": "https://cdn.example/a.pdf"})
        if path == "/internal":
            return httpx.Response(302, headers={"location": "https://internal.example/x"})
        if path == "/plain":
            return httpx.Response(302, headers={"location": "http://cdn.example/a.pdf"})
        if path == "/loop":
            return httpx.Response(302, headers={"location": "/loop"})
        return pdf(request)

    hosts = {"papers.example": [PUBLIC], "cdn.example": [PUBLIC], "internal.example": ["10.0.0.1"]}
    download = downloader(handler, hosts)
    assert await download("https://papers.example/start", target) == hashlib.sha256(PDF).hexdigest()
    for path, message in [
        ("/internal", "not a public address"),
        ("/plain", "Only https"),
        ("/loop", "More than 3 redirects"),
    ]:
        with pytest.raises(DownloadFailed, match=message) as refused:
            await download(f"https://papers.example{path}", target.with_name("other.pdf"))
        assert refused.value.permanent


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def test_only_a_pdf_within_the_limit_is_kept(target: Path) -> None:
    bodies = {
        "/html": httpx.Response(200, content=b"<html>login</html>"),
        "/tiny": httpx.Response(200, content=b"%PD"),
        "/declared": httpx.Response(200, headers={"content-length": str(10**9)}, content=b""),
        "/long": httpx.Response(200, content=PDF + b"0" * 2048),
        "/split": httpx.Response(200, content=chunks(b"%P", b"DF-1.7 rest")),
    }
    download = downloader(lambda request: bodies[request.url.path], max_bytes=len(PDF) + 100)
    for path, message in [
        ("/html", "does not serve a PDF"),
        ("/tiny", "does not serve a PDF"),
        ("/declared", "larger than"),
        ("/long", "larger than"),
    ]:
        with pytest.raises(DownloadFailed, match=message) as refused:
            await download(f"https://papers.example{path}", target)
        assert refused.value.permanent
        assert leftovers(target.parents[1]) == []
    # A header split over two chunks is still a PDF.
    assert await download("https://papers.example/split", target)


@pytest.mark.parametrize(
    ("status", "permanent"), [(404, True), (403, True), (410, True), (429, False), (503, False)]
)
async def test_error_answers_say_whether_a_retry_helps(
    target: Path, status: int, permanent: bool
) -> None:
    download = downloader(lambda request: httpx.Response(status))
    with pytest.raises(DownloadFailed, match=f"answered {status}") as failed:
        await download("https://papers.example/a.pdf", target)
    assert failed.value.permanent is permanent


async def test_network_failures_are_retried(target: Path) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(DownloadFailed, match="could not be reached") as failed:
        await downloader(unreachable)("https://papers.example/a.pdf", target)
    assert not failed.value.permanent
    with pytest.raises(DownloadFailed, match="could not be resolved") as unresolved:
        await downloader(pdf)("https://unknown.example/a.pdf", target)
    assert not unresolved.value.permanent


def test_public_addresses() -> None:
    assert is_public(PUBLIC) and is_public("2606:4700::1111")
    for address in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.0.1", "169.254.169.254",
                    "100.64.0.1", "0.0.0.0", "224.0.0.1", "::1", "fe80::1%eth0", "fc00::1",
                    "::ffff:10.0.0.1"):  # fmt: skip
        assert not is_public(address), address
