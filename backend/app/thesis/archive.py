"""A whole LaTeX project uploaded as a `.zip` (TDD §7.1, W4-01).

A thesis is usually several files joined with `\\input`, and Overleaf's
"Download → Source" gives them as one zip. The API keeps the project's text
files, `.tex`, `.md` and `.bib`, with their folders, and leaves out everything
else (figures, classes, build output). The kept files become one upload version
(`app.thesis.uploads`), so `uploads/<version>/chapters/intro.tex` can be audited
like an uploaded chapter. latex-mcp audits one file at a time and does not follow
`\\input`, so the author chooses each chapter file.

The archive is untrusted, so nothing is extracted as the archive says:

- entry names are never used as paths: each component is reduced to letters,
  digits, `.`, `_` and `-`, and an entry with `..`, an absolute name, a symlink or
  a hidden component (`.git/`, `__MACOSX/`) is not kept;
- only the kept files are decompressed, each read up to latex-mcp's 5 MB limit
  plus one byte, and their total up to `MAX_TEXT_BYTES`, so a small archive that
  expands to gigabytes is stopped after a bounded read;
- the number of entries is bounded before any is read.

A kept file that cannot be audited (not UTF-8, empty, over 5 MB, encrypted) is
reported as skipped with its reason; other files are only counted. The
functions here block; call them in a worker thread.
"""

import re
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import IO, Final

from app.thesis.uploads import MAX_FILE_BYTES, NAME_MAX, UploadedFile, UploadRejected

KEPT_SUFFIXES: Final = (".tex", ".md", ".bib")
# The archive as sent; the request body limit (PAPER_MAX_MB) applies as well.
MAX_ARCHIVE_BYTES: Final = 50 * 1024 * 1024
# Entries in the archive's directory, including figures and folders.
MAX_ENTRIES: Final = 5000
MAX_KEPT_FILES: Final = 500
# The kept text files together, decompressed.
MAX_TEXT_BYTES: Final = 50 * 1024 * 1024
# A kept file's path inside the version; with `uploads/<version>/` it stays far
# below the API's 1,024-character path limit.
MAX_PATH_CHARS: Final = 400
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_SYMLINK: Final = 0o120000
_FILE_TYPE: Final = 0o170000


@dataclass(frozen=True)
class Skipped:
    """A text file of the archive that was not kept, and why."""

    path: str
    reason: str


@dataclass
class ProjectArchive:
    files: list[UploadedFile] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    # Entries that are not text files of the project (figures, classes, folders).
    ignored: int = 0


def _parts(name: str) -> list[str] | None:
    """The entry's path components, or None when it must not be kept as a path."""
    raw = name.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return parts


def _hidden(parts: list[str]) -> bool:
    return any(part.startswith(".") or part == "__MACOSX" for part in parts)


def _safe_parts(parts: list[str]) -> list[str] | None:
    safe = []
    for part in parts:
        cleaned = _UNSAFE.sub("-", part).strip("-_")
        if not cleaned or cleaned.startswith(".") or len(cleaned) > NAME_MAX:
            return None
        safe.append(cleaned)
    return safe


def _common_folder(paths: list[list[str]]) -> int:
    """1 when every kept file sits in the same top-level folder (a zip of the
    folder rather than of its contents), so that folder is dropped; else 0."""
    if not paths or any(len(parts) < 2 for parts in paths):
        return 0
    return 1 if len({parts[0] for parts in paths}) == 1 else 0


def read_project_archive(source: IO[bytes]) -> ProjectArchive:
    """The project's text files from a zip archive. Raises UploadRejected."""
    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError, ValueError):
        raise UploadRejected(
            "invalid_archive", "The file is not a readable .zip archive."
        ) from None
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ENTRIES:
            raise UploadRejected(
                "too_many_files", f"The archive has more than {MAX_ENTRIES} entries."
            )
        result = ProjectArchive()
        candidates: list[tuple[zipfile.ZipInfo, list[str]]] = []
        for info in entries:
            parts = _parts(info.filename)
            if info.is_dir():
                result.ignored += 1
                continue
            if parts is None:
                if info.filename.lower().endswith(KEPT_SUFFIXES):
                    result.skipped.append(Skipped(info.filename, "unsafe_path"))
                else:
                    result.ignored += 1
                continue
            if _hidden(parts) or not parts[-1].lower().endswith(KEPT_SUFFIXES):
                result.ignored += 1
                continue
            candidates.append((info, parts))

        strip = _common_folder([parts for _, parts in candidates])
        seen: set[str] = set()
        total = 0
        for info, parts in candidates:
            shown = "/".join(parts[strip:])
            safe = _safe_parts(parts[strip:])
            if safe is None or len("/".join(safe)) > MAX_PATH_CHARS:
                result.skipped.append(Skipped(shown, "unsafe_path"))
                continue
            path = "/".join(safe)
            if path.lower() in seen:
                result.skipped.append(Skipped(shown, "duplicate"))
                continue
            if (info.external_attr >> 16) & _FILE_TYPE == _SYMLINK:
                result.skipped.append(Skipped(shown, "symlink"))
                continue
            if info.flag_bits & 0x1:
                result.skipped.append(Skipped(shown, "encrypted"))
                continue
            if len(result.files) == MAX_KEPT_FILES:
                raise UploadRejected(
                    "too_many_files", f"The archive has more than {MAX_KEPT_FILES} text files."
                )
            try:
                with archive.open(info) as entry:
                    data = entry.read(MAX_FILE_BYTES + 1)
            except NotImplementedError:
                result.skipped.append(Skipped(shown, "unsupported_compression"))
                continue
            except (zipfile.BadZipFile, zlib.error, EOFError, OSError):
                raise UploadRejected(
                    "invalid_archive", f"The archive is damaged at {shown}."
                ) from None
            if len(data) > MAX_FILE_BYTES:
                result.skipped.append(Skipped(shown, "too_large"))
                continue
            total += len(data)
            if total > MAX_TEXT_BYTES:
                raise UploadRejected(
                    "archive_too_large",
                    f"The project's text files are larger than {MAX_TEXT_BYTES // 1024 // 1024}"
                    " MB together.",
                    413,
                )
            if not data.strip():
                result.skipped.append(Skipped(shown, "empty"))
                continue
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                result.skipped.append(Skipped(shown, "not_utf8"))
                continue
            seen.add(path.lower())
            result.files.append(UploadedFile(path, data))
    if not result.files:
        raise UploadRejected(
            "no_thesis_files", "The archive has no .tex, .md or .bib file that can be audited."
        )
    return result
