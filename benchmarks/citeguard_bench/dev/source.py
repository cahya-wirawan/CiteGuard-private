"""Downloading and unpacking the chapter's arXiv source.

arXiv serves a paper's source at `https://arxiv.org/e-print/<id>`: a gzipped tar
archive, a single gzipped `.tex` file, or a PDF when the authors uploaded no
source. The download is pinned by the `sha256` in source.toml like the corpus
PDFs, kept under `build/` (git ignores it, because most arXiv papers may not be
redistributed) and unpacked with tarfile's `data` filter, which keeps absolute
paths inside the directory and refuses `..`, links leaving it and device files. The archive is
untrusted: it is only read as text, never executed or compiled.
"""

import gzip
import io
import shutil
import tarfile
from pathlib import Path

import httpx

from citeguard_bench.dev.records import BUILD, ChapterSource, DevError, write_source_hash
from citeguard_bench.fetch import arxiv_client, sha256_of

# Limits for an unpacked source: thesis-sized papers with figures stay far below.
MAX_BYTES = 200 * 1024 * 1024
MAX_MEMBERS = 5000
SINGLE_FILE = "main.tex"


def source_dir(directory: Path, source: ChapterSource) -> Path:
    return directory / BUILD / "source" / source.slug


def prepare_source(
    directory: Path,
    source: ChapterSource,
    client: httpx.Client | None = None,
    record_hash: bool = False,
) -> Path:
    """Downloads the e-print unless a copy with the right hash is present, unpacks
    it afresh and returns the directory it was unpacked into."""
    if source.sha256 is None and not record_hash:
        raise DevError("source.toml has no sha256; run `dev chapter --record-hash` once")
    archive = directory / BUILD / f"{source.slug}.eprint"
    data = archive.read_bytes() if archive.exists() else b""
    if not data or sha256_of(data) != source.sha256:
        data = download(source, client)
        digest = sha256_of(data)
        if source.sha256 is None:
            write_source_hash(directory, digest)
        elif digest != source.sha256:
            raise DevError(
                f"{source.arxiv_id}: e-print sha256 mismatch (expected {source.sha256[:12]}…, "
                f"got {digest[:12]}…); the source on arXiv changed, nothing was kept"
            )
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(data)
    target = source_dir(directory, source)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    unpack(data, target)
    return target


def download(source: ChapterSource, client: httpx.Client | None = None) -> bytes:
    own_client = client is None
    client = client or arxiv_client()
    try:
        response = client.get(source.eprint_url)
    except httpx.HTTPError as error:
        raise DevError(f"{source.arxiv_id}: download failed ({error})") from error
    finally:
        if own_client:
            client.close()
    if response.status_code != 200:
        raise DevError(f"{source.eprint_url} answered {response.status_code}")
    if response.content.startswith(b"%PDF"):
        raise DevError(f"{source.arxiv_id}: arXiv has only a PDF, no LaTeX source")
    return response.content


def unpack(data: bytes, target: Path) -> None:
    raw = data
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
                raw = handle.read(MAX_BYTES + 1)
        except (OSError, EOFError) as error:
            raise DevError(f"the e-print is not valid gzip ({error})") from error
        if len(raw) > MAX_BYTES:
            raise DevError(f"the e-print unpacks to more than {MAX_BYTES} bytes")
    try:
        archive = tarfile.open(fileobj=io.BytesIO(raw), mode="r:")
    except tarfile.ReadError:
        (target / SINGLE_FILE).write_bytes(raw)
        return
    with archive:
        members = archive.getmembers()
        if len(members) > MAX_MEMBERS:
            raise DevError(f"the e-print has more than {MAX_MEMBERS} files")
        if sum(m.size for m in members) > MAX_BYTES:
            raise DevError(f"the e-print unpacks to more than {MAX_BYTES} bytes")
        try:
            archive.extractall(target, filter="data")
        except tarfile.FilterError as error:
            raise DevError(f"the e-print has an unsafe member ({error})") from error
