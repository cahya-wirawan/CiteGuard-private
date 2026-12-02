"""Path containment (TDD §4.1). The tool arguments come from a language model, so a
path is accepted only if it stays inside its project's directory:

- the project ID must be a UUID, so it cannot itself contain a path;
- the path must be relative and contain no `..` component;
- the resolved path, with every symlink followed, must still lie inside the project.
"""

import uuid
from pathlib import Path, PurePosixPath

MAX_FILE_BYTES = 5 * 1024 * 1024


class ToolInputError(ValueError):
    """A tool argument was rejected. The message is shown to the calling agent."""


class ProjectFiles:
    def __init__(self, root: Path) -> None:
        self.root = root

    def project_dir(self, project_id: str) -> Path:
        try:
            canonical = str(uuid.UUID(project_id))
        except ValueError:
            raise ToolInputError("project_id must be a UUID") from None
        if canonical != project_id.lower():
            raise ToolInputError("project_id must be a UUID in its canonical form")
        directory = self.root / canonical
        if not directory.is_dir():
            raise ToolInputError(f"unknown project {canonical}")
        return directory

    def resolve(
        self, project_id: str, relative: str, suffixes: tuple[str, ...]
    ) -> tuple[Path, str]:
        """The file and its normalised project-relative path. Raises ToolInputError."""
        directory = self.project_dir(project_id)
        path = PurePosixPath(relative.replace("\\", "/"))
        if not relative.strip() or path.is_absolute() or relative.startswith("~"):
            raise ToolInputError("the path must be relative to the project directory")
        if ".." in path.parts:
            raise ToolInputError("the path must not contain '..'")
        if path.suffix.lower() not in suffixes:
            raise ToolInputError(f"the file must end in {' or '.join(suffixes)}")
        candidate = directory / path
        try:
            resolved = candidate.resolve(strict=True)
        except (FileNotFoundError, RuntimeError):
            raise ToolInputError(f"no such file: {path}") from None
        if not resolved.is_relative_to(directory.resolve(strict=True)):
            raise ToolInputError("the path leaves the project directory")
        if not resolved.is_file():
            raise ToolInputError(f"not a file: {path}")
        if resolved.stat().st_size > MAX_FILE_BYTES:
            raise ToolInputError(f"{path} is larger than {MAX_FILE_BYTES // 1024 // 1024} MB")
        return resolved, str(PurePosixPath(*[p for p in path.parts if p != "."]))

    def contained(self, project_id: str, path: Path) -> Path | None:
        """The resolved path if it exists inside the project, else None."""
        directory = self.project_dir(project_id).resolve(strict=True)
        try:
            resolved = path.resolve(strict=True)
        except (FileNotFoundError, RuntimeError):
            return None
        return resolved if resolved.is_relative_to(directory) and resolved.is_file() else None


def read_text(path: Path, display: str) -> str:
    """The file's text with its line endings untouched (no universal-newline
    translation), so that diffs keep CRLF files intact."""
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise ToolInputError(f"{display} is not UTF-8 text") from None
