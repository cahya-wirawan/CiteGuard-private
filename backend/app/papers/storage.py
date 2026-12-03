"""The paper storage: uploaded reference PDFs on a volume shared with the ingest
worker (`paper_storage`, mounted at /data/papers), as `<project_id>/<paper_id>.pdf`.

An upload is first staged under `.staging/` on the same volume, while its size,
magic bytes and SHA-256 are checked, and moved into place with an atomic rename
only once its `papers` row exists. The ingest worker therefore never sees a
partly written PDF. The functions here block; call them in a worker thread.
"""

import hashlib
import os
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

PDF_MAGIC = b"%PDF-"
CHUNK_BYTES = 1024 * 1024


class NotAPdf(Exception):
    """The upload is empty or does not start with the PDF header `%PDF-`."""


class PdfTooLarge(Exception):
    """The upload is larger than the configured limit."""


@dataclass(frozen=True)
class StagedPdf:
    path: Path
    sha256: str
    size: int


def relative_path(project_id: uuid.UUID, paper_id: uuid.UUID) -> str:
    """The path in `IngestPaperRequested.pdf_path`, relative to the storage root."""
    return f"{project_id}/{paper_id}.pdf"


class PaperStorage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def stage(self, source: BinaryIO, max_bytes: int) -> StagedPdf:
        """Copy an upload into the staging directory, checking it on the way."""
        staging = self.root / ".staging"
        staging.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        descriptor, name = tempfile.mkstemp(dir=staging, suffix=".pdf")
        path = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as target:
                while chunk := source.read(CHUNK_BYTES):
                    if size == 0 and not chunk.startswith(PDF_MAGIC):
                        raise NotAPdf
                    size += len(chunk)
                    if size > max_bytes:
                        raise PdfTooLarge
                    digest.update(chunk)
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            if size == 0:
                raise NotAPdf
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return StagedPdf(path, digest.hexdigest(), size)

    def publish(self, staged: StagedPdf, project_id: uuid.UUID, paper_id: uuid.UUID) -> Path:
        """Move a staged PDF to its final path."""
        target = self.root / relative_path(project_id, paper_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        staged.path.replace(target)
        return target

    @staticmethod
    def discard(*paths: Path) -> None:
        for path in paths:
            path.unlink(missing_ok=True)
