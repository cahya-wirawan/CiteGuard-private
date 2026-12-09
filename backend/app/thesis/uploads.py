"""Thesis files uploaded through the API (TDD §7.1, W4-01).

An author who cannot put the thesis into the project directory on the server
uploads the chapter, and optionally its `.bib`, or pastes their text. Each
upload is stored as a new version that is never changed afterwards:

    <THESIS_UPLOADS_ROOT>/<project_id>/uploads/<YYYYMMDD-HHMMSS>/<name>

The project-relative path (`uploads/20261205-183012/related-work.tex`) is the one
latex-mcp and the API's file routes use (`citeguard_contracts.thesis`). A project
uploaded as a zip (`app.thesis.archive`) keeps its folders inside the version
(`uploads/20261205-183012/chapters/intro.tex`). A new
version instead of an overwrite keeps an earlier audit's workbench showing the
text its verdicts were made on. Files are written under a hidden temporary name
and renamed into place, so a listing never shows a partly written file. An
uploaded file can be deleted (`delete`); a version left empty goes with its last
file. The functions here block; call them in a worker thread.
"""

import os
import re
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Final

from citeguard_contracts.thesis import UPLOADS_DIR

# latex-mcp's limit (`latex_mcp.paths.MAX_FILE_BYTES`): a larger file cannot be audited.
MAX_FILE_BYTES: Final = 5 * 1024 * 1024
# Versions kept per project; past it, an upload is refused rather than filling the disk.
MAX_VERSIONS: Final = 200
NAME_MAX: Final = 100
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


class UploadRejected(ValueError):
    """The upload breaks a rule. `code` and the message go into the problem document."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class UploadedFile:
    """One file of an upload: its safe name and its bytes, checked. The name may
    hold folders (`chapters/intro.tex`), each component already made safe."""

    name: str
    data: bytes

    def __post_init__(self) -> None:
        parts = self.name.split("/")
        if any(not part or part.startswith(".") or _UNSAFE.search(part) for part in parts):
            raise ValueError(f"unsafe upload name {self.name!r}")


def safe_name(filename: str | None, default: str, suffix: str) -> str:
    """A file name made only of letters, digits, `.`, `_` and `-`, ending in
    `suffix`; the browser's name is a hint, never a path."""
    base = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = _UNSAFE.sub("-", base).strip(".-_")
    if not stem:
        return default
    if not stem.lower().endswith(suffix):
        raise UploadRejected("invalid_file_type", f"{base!r} is not a {suffix} file.")
    stem = stem[: -len(suffix)].strip(".-_") or PurePosixPath(default).stem
    return stem[: NAME_MAX - len(suffix)] + suffix


def checked(name: str, data: bytes, what: str) -> UploadedFile:
    if len(data) > MAX_FILE_BYTES:
        raise UploadRejected(
            "file_too_large", f"The {what} is larger than {MAX_FILE_BYTES // 1024 // 1024} MB.", 413
        )
    if not data.strip():
        raise UploadRejected("empty_file", f"The {what} is empty.")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise UploadRejected("not_utf8", f"The {what} is not UTF-8 text.") from None
    return UploadedFile(name, data)


class ThesisUploads:
    def __init__(self, root: Path) -> None:
        self.root = root

    def project_dir(self, project_id: uuid.UUID) -> Path:
        """`<root>/<project_id>`: the directory upload paths are relative to."""
        return self.root / str(project_id)

    def store(
        self, project_id: uuid.UUID, files: list[UploadedFile], now: datetime | None = None
    ) -> list[str]:
        """Writes the files as one new version; returns their project-relative paths."""
        uploads = self.project_dir(project_id) / UPLOADS_DIR
        uploads.mkdir(parents=True, exist_ok=True)
        if sum(1 for entry in uploads.iterdir() if entry.is_dir()) >= MAX_VERSIONS:
            raise UploadRejected(
                "too_many_uploads", f"The project already has {MAX_VERSIONS} uploads.", 409
            )
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%d-%H%M%S")
        version = self._new_version(uploads, stamp)
        paths = []
        for file in files:
            folder = (version / file.name).parent
            folder.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(dir=folder, prefix=".upload-")
            with os.fdopen(descriptor, "wb") as target:
                target.write(file.data)
            os.replace(temporary, version / file.name)
            paths.append(f"{UPLOADS_DIR}/{version.name}/{file.name}")
        return paths

    def delete(self, project_id: uuid.UUID, relative: str) -> bool:
        """Deletes one uploaded file, by its project-relative path under `uploads/`,
        and the folders it leaves empty, up to its version directory. False when
        there is no such file."""
        directory = self.project_dir(project_id)
        uploads = directory / UPLOADS_DIR
        try:
            base = uploads.resolve(strict=True)
            path = (directory / relative).resolve(strict=True)
        except (FileNotFoundError, RuntimeError):
            return False
        if not path.is_relative_to(base) or path == base or not path.is_file():
            return False
        path.unlink()
        folder = path.parent
        while folder != base and folder.is_relative_to(base) and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent
        return True

    @staticmethod
    def _new_version(uploads: Path, stamp: str) -> Path:
        for attempt in range(1, 100):
            version = uploads / (stamp if attempt == 1 else f"{stamp}-{attempt}")
            try:
                version.mkdir()
            except FileExistsError:
                continue
            return version
        raise UploadRejected("too_many_uploads", "Too many uploads at once; try again.", 409)
