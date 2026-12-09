"""A project's thesis files (TDD §7.1, W3-03, W4-01).

The thesis comes from two places, which latex-mcp reads for the audit:

- the project directory `<PROJECTS_ROOT>/<project_id>/`, a checkout that Compose
  mounts read-only into the API as well;
- the files uploaded through `POST /projects/{id}/files` (a chapter and its
  `.bib`) or `POST /projects/{id}/files/archive` (a whole LaTeX project as a
  zip, `app.thesis.archive`), stored by `app.thesis.uploads` under
  `<THESIS_UPLOADS_ROOT>/<project_id>/`, whose paths start with `uploads/`
  (`citeguard_contracts.thesis`).

The API never parses a chapter (latex-mcp stays the one parser the audit trusts);
it lists the files an audit can start from, returns a chapter's text, byte for
byte, for the workbench's thesis viewer, whose claim lines are lines of that
text, and stores uploads without changing a byte.

A path is accepted under the rules latex-mcp applies to its tool arguments
(`latex_mcp.paths`): relative, no `..`, a `.tex`, `.md` or `.bib` file, and once
every symlink is followed still inside the directory it is looked up in. Without
either root the routes answer `503 projects_unavailable`; without
`THESIS_UPLOADS_ROOT` an upload answers `503 uploads_unavailable`.
"""

import asyncio
import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import Annotated, Final

from citeguard_contracts.thesis import UPLOADS_DIR
from fastapi import APIRouter, File, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import or_, select

from app.api.deps import SessionDep, SettingsDep
from app.api.errors import ApiError
from app.api.paths import BIB_SUFFIXES, CHAPTER_SUFFIXES, MAX_PATH_LENGTH, project_relative
from app.auth.deps import OwnedProject
from app.db.models import AuditRun
from app.settings import Settings
from app.thesis.archive import MAX_ARCHIVE_BYTES, read_project_archive
from app.thesis.uploads import ThesisUploads, UploadedFile, UploadRejected, checked, safe_name

router = APIRouter(tags=["files"])

# latex-mcp's limit (`latex_mcp.paths.MAX_FILE_BYTES`): a larger file cannot be audited.
MAX_FILE_BYTES: Final = 5 * 1024 * 1024
MAX_LISTED: Final = 1000
SUFFIXES: Final = CHAPTER_SUFFIXES + BIB_SUFFIXES


class ProjectFile(BaseModel):
    path: str
    size: int


class ProjectFiles(BaseModel):
    items: list[ProjectFile]
    truncated: bool


class FileSource(BaseModel):
    path: str
    content: str
    sha256: str


class UploadedFiles(BaseModel):
    chapter: ProjectFile
    bibliography: ProjectFile | None


class SkippedFile(BaseModel):
    """A text file of an uploaded project that was not kept. `reason` is one of
    `not_utf8`, `empty`, `too_large`, `duplicate`, `unsafe_path`, `symlink`,
    `encrypted` and `unsupported_compression`."""

    path: str
    reason: str


class UploadedProject(BaseModel):
    """The kept files of an uploaded project, in listing order; the text files
    that were not kept; and how many other entries (figures, classes, folders)
    the archive had."""

    items: list[ProjectFile]
    skipped: list[SkippedFile]
    ignored: int


UNAVAILABLE: Final = "The API is not configured to read thesis files."


def is_uploaded(relative: str) -> bool:
    return PurePosixPath(relative).parts[:1] == (UPLOADS_DIR,)


def project_dir(settings: Settings, project_id: str) -> Path:
    if settings.projects_root is None:
        raise ApiError(503, "projects_unavailable", UNAVAILABLE)
    return settings.projects_root / project_id


def file_directory(settings: Settings, project_id: str, relative: str) -> Path | None:
    """The directory `relative` is looked up in, as latex-mcp does: the uploads
    directory for a path under `uploads/` when uploads are configured, else the
    project directory. None when that root is not configured."""
    if settings.thesis_uploads_root is not None and is_uploaded(relative):
        return settings.thesis_uploads_root / project_id
    if settings.projects_root is None:
        return None
    return settings.projects_root / project_id


def _listing(
    directory: Path | None, limit: int, *, skip: frozenset[str] = frozenset(), newest: bool = False
) -> ProjectFiles:
    """The listable files under `directory`, at most `limit`. `skip` names
    top-level directories left out; `newest` lists directories in reverse order,
    so the latest upload comes first."""
    root = directory.resolve() if directory is not None and directory.is_dir() else None
    items: list[ProjectFile] = []
    if root is None:
        return ProjectFiles(items=[], truncated=False)
    for current, dirs, files in os.walk(root):
        # Hidden directories (.git, .venv) hold no chapters, and walking them is slow.
        top = Path(current) == root
        # Only the top level is reversed: the versions, newest first, each
        # listed in its own order.
        dirs[:] = sorted(
            (d for d in dirs if not d.startswith(".") and not (top and d in skip)),
            reverse=newest and top,
        )
        for name in sorted(files):
            if name.startswith(".") or PurePosixPath(name).suffix.lower() not in SUFFIXES:
                continue
            path = Path(current) / name
            try:
                resolved = path.resolve(strict=True)
            except (FileNotFoundError, RuntimeError):
                continue
            if not resolved.is_relative_to(root) or not resolved.is_file():
                continue
            if len(items) == limit:
                return ProjectFiles(items=items, truncated=True)
            relative = path.relative_to(root).as_posix()
            items.append(ProjectFile(path=relative, size=resolved.stat().st_size))
    return ProjectFiles(items=items, truncated=False)


@router.get(
    "/projects/{project_id}/files",
    responses={503: {"description": "Neither PROJECTS_ROOT nor THESIS_UPLOADS_ROOT is configured"}},
)
async def list_project_files(project: OwnedProject, settings: SettingsDep) -> ProjectFiles:
    """The project's `.tex`, `.md` and `.bib` files, by path: the uploaded ones
    first, newest upload first, then the project directory's; empty while
    neither exists."""
    if settings.projects_root is None and settings.thesis_uploads_root is None:
        raise ApiError(503, "projects_unavailable", UNAVAILABLE)
    project_id = str(project.id)

    def listing() -> ProjectFiles:
        uploads_root = settings.thesis_uploads_root
        uploaded = _listing(
            uploads_root / project_id / UPLOADS_DIR if uploads_root else None, MAX_LISTED,
            newest=True,
        )  # fmt: skip
        for item in uploaded.items:
            item.path = f"{UPLOADS_DIR}/{item.path}"
        if uploaded.truncated or settings.projects_root is None:
            return uploaded
        checkout = _listing(
            settings.projects_root / project_id,
            MAX_LISTED - len(uploaded.items),
            # latex-mcp looks `uploads/…` up in the uploads root, so a checkout's
            # own uploads/ directory cannot be audited and is not listed.
            skip=frozenset({UPLOADS_DIR}) if uploads_root else frozenset(),
        )
        return ProjectFiles(items=uploaded.items + checkout.items, truncated=checkout.truncated)

    return await asyncio.to_thread(listing)


def _upload_error(error: UploadRejected) -> ApiError:
    return ApiError(error.status, error.code, str(error))


async def _read_upload(file: UploadFile, default: str, suffix: str, what: str) -> UploadedFile:
    try:
        name = safe_name(file.filename, default, suffix)
        data = await file.read(MAX_FILE_BYTES + 1)
        return checked(name, data, what)
    except UploadRejected as error:
        raise _upload_error(error) from None


@router.post(
    "/projects/{project_id}/files",
    status_code=201,
    responses={
        409: {"description": "The project has as many uploads as it may keep"},
        413: {"description": "A file is larger than latex-mcp reads (5 MB)"},
        503: {"description": "THESIS_UPLOADS_ROOT is not configured"},
    },
)
async def upload_thesis_files(
    project: OwnedProject,
    settings: SettingsDep,
    chapter: Annotated[UploadFile, File(description="The chapter, a UTF-8 .tex file")],
    bibliography: Annotated[
        UploadFile | None, File(description="Its bibliography, a UTF-8 .bib file")
    ] = None,
) -> UploadedFiles:
    """Stores a chapter, and optionally its `.bib`, as a new upload. Pasted text
    is sent the same way, as files. The paths returned are the ones to audit."""
    if settings.thesis_uploads_root is None:
        raise ApiError(503, "uploads_unavailable", "This server does not accept thesis uploads.")
    files = [await _read_upload(chapter, "chapter.tex", ".tex", "chapter")]
    if bibliography is not None:
        files.append(await _read_upload(bibliography, "references.bib", ".bib", "bibliography"))
    uploads = ThesisUploads(settings.thesis_uploads_root)
    try:
        paths = await asyncio.to_thread(uploads.store, project.id, files)
    except UploadRejected as error:
        raise _upload_error(error) from None
    stored = [
        ProjectFile(path=path, size=len(file.data)) for path, file in zip(paths, files, strict=True)
    ]
    return UploadedFiles(chapter=stored[0], bibliography=stored[1] if len(stored) > 1 else None)


@router.post(
    "/projects/{project_id}/files/archive",
    status_code=201,
    responses={
        409: {"description": "The project has as many uploads as it may keep"},
        413: {"description": "The archive, or its text files together, exceed 50 MB"},
        503: {"description": "THESIS_UPLOADS_ROOT is not configured"},
    },
)
async def upload_thesis_project(
    project: OwnedProject,
    settings: SettingsDep,
    archive: Annotated[UploadFile, File(description="The LaTeX project, a .zip archive")],
) -> UploadedProject:
    """Stores a whole LaTeX project, sent as a zip (Overleaf's Download → Source),
    as one new upload: its `.tex`, `.md` and `.bib` files with their folders.
    Everything else is left out, and a text file that cannot be audited is listed
    under `skipped`."""
    if settings.thesis_uploads_root is None:
        raise ApiError(503, "uploads_unavailable", "This server does not accept thesis uploads.")
    if not (archive.filename or "").lower().endswith(".zip"):
        raise ApiError(422, "invalid_file_type", "The project must be sent as a .zip archive.")
    if archive.size is not None and archive.size > MAX_ARCHIVE_BYTES:
        raise ApiError(
            413,
            "archive_too_large",
            f"The archive is larger than {MAX_ARCHIVE_BYTES // 1024 // 1024} MB.",
        )
    uploads = ThesisUploads(settings.thesis_uploads_root)

    def store() -> UploadedProject:
        contents = read_project_archive(archive.file)
        paths = uploads.store(project.id, contents.files)
        sized = sorted(
            zip(paths, contents.files, strict=True), key=lambda pair: _listing_order(pair[0])
        )
        return UploadedProject(
            items=[ProjectFile(path=path, size=len(file.data)) for path, file in sized],
            skipped=[SkippedFile(path=s.path, reason=s.reason) for s in contents.skipped],
            ignored=contents.ignored,
        )

    try:
        return await asyncio.to_thread(store)
    except UploadRejected as error:
        raise _upload_error(error) from None


def _listing_order(path: str) -> tuple[tuple[int, str], ...]:
    """Sorts paths as the listing walks a directory: a folder's own files first,
    by name, then its subfolders, by name."""
    parts = PurePosixPath(path).parts
    return tuple((0 if index == len(parts) - 1 else 1, part) for index, part in enumerate(parts))


def resolve_file(directory: Path, relative: str) -> Path:
    """The file inside `directory`. Raises ApiError."""
    not_found = ApiError(404, "file_not_found", f"No such file in the project: {relative}")
    try:
        root = directory.resolve(strict=True)
        resolved = (root / relative).resolve(strict=True)
    except (FileNotFoundError, RuntimeError):
        raise not_found from None
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise not_found
    return resolved


def _read(directory: Path, relative: str) -> FileSource:
    path = resolve_file(directory, relative)
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ApiError(413, "file_too_large", f"{relative} is larger than 5 MB.")
    data = path.read_bytes()
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ApiError(422, "not_utf8", f"{relative} is not UTF-8 text.") from None
    return FileSource(path=relative, content=content, sha256=hashlib.sha256(data).hexdigest())


def _source_path(value: str) -> str:
    try:
        return project_relative(value, SUFFIXES)
    except ValueError as error:
        raise ApiError(422, "invalid_path", str(error)) from None


@router.delete(
    "/projects/{project_id}/files",
    status_code=204,
    responses={
        404: {"description": "No such uploaded file in the project"},
        409: {"description": "A queued or running audit reads the file"},
        422: {"description": "The path is not an uploaded file's (uploads/…)"},
        503: {"description": "THESIS_UPLOADS_ROOT is not configured"},
    },
)
async def delete_thesis_file(
    project: OwnedProject,
    settings: SettingsDep,
    db: SessionDep,
    path: Annotated[str, Query(max_length=MAX_PATH_LENGTH, description="e.g. uploads/…/x.tex")],
) -> Response:
    """Deletes one uploaded file. Files in the project directory are never
    touched. Audits made on the file keep their results; their workbench then
    shows the claims without the chapter's text."""
    if settings.thesis_uploads_root is None:
        raise ApiError(503, "uploads_unavailable", "This server does not accept thesis uploads.")
    relative = _source_path(path)
    if not is_uploaded(relative):
        raise ApiError(422, "not_uploaded", "Only uploaded files can be deleted.")
    in_use = await db.scalar(
        select(AuditRun.id).where(
            AuditRun.project_id == project.id,
            AuditRun.status.in_(("QUEUED", "RUNNING")),
            or_(AuditRun.file_path == relative, AuditRun.bib_path == relative),
        ).limit(1)
    )  # fmt: skip
    if in_use is not None:
        raise ApiError(409, "file_in_use", f"An audit that is queued or running reads {relative}.")
    uploads = ThesisUploads(settings.thesis_uploads_root)
    if not await asyncio.to_thread(uploads.delete, project.id, relative):
        raise ApiError(404, "file_not_found", f"No such file in the project: {relative}")
    return Response(status_code=204)


@router.get(
    "/projects/{project_id}/files/source",
    responses={
        404: {"description": "No such file in the project"},
        413: {"description": "The file is larger than latex-mcp reads"},
        503: {"description": "The root the path belongs to is not configured"},
    },
)
async def get_file_source(
    project: OwnedProject,
    settings: SettingsDep,
    path: Annotated[str, Query(max_length=MAX_PATH_LENGTH, description="e.g. chapters/x.tex")],
) -> FileSource:
    """The file's text exactly as stored (line endings untouched), with its SHA-256."""
    relative = _source_path(path)
    directory = file_directory(settings, str(project.id), relative)
    if directory is None:
        raise ApiError(503, "projects_unavailable", UNAVAILABLE)
    return await asyncio.to_thread(_read, directory, relative)


async def chapter_exists(settings: Settings, project_id: str, relative: str) -> bool | None:
    """Whether the chapter is in the project (its directory or its uploads); None
    when the API cannot tell (the root the path belongs to is not configured)."""
    directory = file_directory(settings, project_id, relative)
    if directory is None:
        return None

    def check() -> bool:
        try:
            resolve_file(directory, relative)
        except ApiError:
            return False
        return True

    return await asyncio.to_thread(check)
