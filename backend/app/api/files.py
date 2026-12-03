"""A project's thesis files, read-only (TDD §7.1, W3-03).

The thesis lives in the project directory `<PROJECTS_ROOT>/<project_id>/`, which
latex-mcp reads for the audit and Compose mounts read-only into the API as well.
The API never parses a chapter (latex-mcp stays the one parser the audit trusts);
it only lists the files an audit can start from and returns a chapter's text,
byte for byte, for the workbench's thesis viewer, whose claim lines are lines of
that text.

A path is accepted under the rules latex-mcp applies to its tool arguments
(`latex_mcp.paths`): relative, no `..`, a `.tex`, `.md` or `.bib` file, and once
every symlink is followed still inside the project directory. Without
`PROJECTS_ROOT` both routes answer `503 projects_unavailable`.
"""

import asyncio
import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import Annotated, Final

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.api.deps import SettingsDep
from app.api.errors import ApiError
from app.api.paths import BIB_SUFFIXES, CHAPTER_SUFFIXES, MAX_PATH_LENGTH, project_relative
from app.auth.deps import OwnedProject
from app.settings import Settings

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


def project_dir(settings: Settings, project_id: str) -> Path:
    if settings.projects_root is None:
        raise ApiError(
            503, "projects_unavailable", "The API is not configured to read thesis files."
        )
    return settings.projects_root / project_id


def _listing(directory: Path) -> ProjectFiles:
    root = directory.resolve() if directory.is_dir() else None
    items: list[ProjectFile] = []
    if root is None:
        return ProjectFiles(items=[], truncated=False)
    for current, dirs, files in os.walk(root):
        # Hidden directories (.git, .venv) hold no chapters, and walking them is slow.
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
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
            if len(items) == MAX_LISTED:
                return ProjectFiles(items=items, truncated=True)
            relative = path.relative_to(root).as_posix()
            items.append(ProjectFile(path=relative, size=resolved.stat().st_size))
    return ProjectFiles(items=items, truncated=False)


@router.get(
    "/projects/{project_id}/files",
    responses={503: {"description": "PROJECTS_ROOT is not configured"}},
)
async def list_project_files(project: OwnedProject, settings: SettingsDep) -> ProjectFiles:
    """The project's `.tex`, `.md` and `.bib` files, by path; empty while the
    project directory does not exist."""
    directory = project_dir(settings, str(project.id))
    return await asyncio.to_thread(_listing, directory)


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


@router.get(
    "/projects/{project_id}/files/source",
    responses={
        404: {"description": "No such file in the project"},
        413: {"description": "The file is larger than latex-mcp reads"},
        503: {"description": "PROJECTS_ROOT is not configured"},
    },
)
async def get_file_source(
    project: OwnedProject,
    settings: SettingsDep,
    path: Annotated[str, Query(max_length=MAX_PATH_LENGTH, description="e.g. chapters/x.tex")],
) -> FileSource:
    """The file's text exactly as stored (line endings untouched), with its SHA-256."""
    relative = _source_path(path)
    directory = project_dir(settings, str(project.id))
    return await asyncio.to_thread(_read, directory, relative)


async def chapter_exists(settings: Settings, project_id: str, relative: str) -> bool | None:
    """Whether the chapter is in the project directory; None when the API cannot
    tell (no `PROJECTS_ROOT`)."""
    if settings.projects_root is None:
        return None
    directory = settings.projects_root / project_id

    def check() -> bool:
        try:
            resolve_file(directory, relative)
        except ApiError:
            return False
        return True

    return await asyncio.to_thread(check)
