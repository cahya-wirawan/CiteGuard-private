"""Downloading the corpus PDFs (EVALUATION.md, "Corpus").

PDFs are not committed. Each one is downloaded from arXiv by its versioned ID into
`benchmarks/data/pdfs/` (ignored by git) and checked against the `sha256` in
`papers.csv`; a mismatch is an error and the file is not kept. A paper whose hash
is still empty is only downloaded and hashed when `record_hashes` is set, which
writes the hash into `papers.csv` for the annotator to commit.

arXiv asks automated clients for no more than one request every three seconds.
"""

import csv
import hashlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from citeguard_bench import __version__
from citeguard_bench.dataset import PAPER_COLUMNS, PAPERS
from citeguard_bench.schema import PaperRecord

PDF_DIR = "pdfs"
DELAY = 3.0


@dataclass
class FetchResult:
    downloaded: list[str] = field(default_factory=list)
    present: list[str] = field(default_factory=list)
    recorded: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_hashes(directory: Path, hashes: dict[str, str]) -> None:
    """Fills in empty `sha256` cells in papers.csv, keeping every other cell as is."""
    path = directory / PAPERS
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        if not (row["sha256"] or "").strip() and row["cite_key"] in hashes:
            row["sha256"] = hashes[row["cite_key"]]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=PAPER_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def arxiv_client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(60.0, connect=10.0),
        follow_redirects=True,
        headers={"User-Agent": f"CiteGuard-benchmark/{__version__}"},
    )


def fetch(
    directory: Path,
    papers: Sequence[PaperRecord],
    client: httpx.Client | None = None,
    record_hashes: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> FetchResult:
    result = FetchResult()
    target = directory / PDF_DIR
    target.mkdir(exist_ok=True)
    own_client = client is None
    client = client or arxiv_client()
    hashes: dict[str, str] = {}
    first = True
    try:
        for paper in papers:
            path = target / paper.pdf_name
            if paper.sha256 is None and not record_hashes:
                result.errors.append(
                    f"{paper.cite_key}: no sha256 in {PAPERS}; run with --record-hashes"
                )
                continue
            if path.exists() and paper.sha256 == sha256_of(path.read_bytes()):
                result.present.append(paper.cite_key)
                continue
            if not first:
                sleep(DELAY)
            first = False
            try:
                response = client.get(paper.pdf_url)
            except httpx.HTTPError as error:
                result.errors.append(f"{paper.cite_key}: download failed ({error})")
                continue
            if response.status_code != 200 or not response.content.startswith(b"%PDF"):
                result.errors.append(
                    f"{paper.cite_key}: {paper.pdf_url} answered {response.status_code} "
                    "without a PDF"
                )
                continue
            digest = sha256_of(response.content)
            if paper.sha256 is None:
                hashes[paper.cite_key] = digest
                result.recorded.append(paper.cite_key)
            elif digest != paper.sha256:
                result.errors.append(
                    f"{paper.cite_key}: sha256 mismatch (expected {paper.sha256[:12]}…, "
                    f"got {digest[:12]}…); the PDF on arXiv changed, the file was not kept"
                )
                continue
            path.write_bytes(response.content)
            result.downloaded.append(paper.cite_key)
    finally:
        if own_client:
            client.close()
    if hashes:
        write_hashes(directory, hashes)
    return result
