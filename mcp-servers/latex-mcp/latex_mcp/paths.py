"""Path containment (TDD §4.1). The tool arguments come from a language model, so a
path is accepted only if it stays inside its project's directory:

- the project ID must be a UUID, so it cannot itself contain a path;
- the path must be relative and contain no `..` component;
- the resolved path, with every symlink followed, must still lie inside the project.

A path whose first component is `uploads` names a file the author uploaded
through the API: it is looked up under the uploads root
(`<THESIS_UPLOADS_ROOT>/<project_id>/uploads/…`) instead of the project
directory, with the same rules (`citeguard_contracts.thesis`).
"""

import uuid
from pathlib import Path, PurePosixPath

from citeguard_contracts.thesis import UPLOADS_DIR

MAX_FILE_BYTES = 5 * 1024 * 1024


class ToolInputError(ValueError):
    """A tool argument was rejected. The message is shown to the calling agent."""


class ProjectFiles:
    def __init__(self, root: Path, uploads_root: Path | None = None) -> None:
        self.root = root
        self.uploads_root = uploads_root

    @staticmethod
    def _canonical(project_id: str) -> str:
        try:
            canonical = str(uuid.UUID(project_id))
        except ValueError:
            raise ToolInputError("project_id must be a UUID") from None
        if canonical != project_id.lower():
            raise ToolInputError("project_id must be a UUID in its canonical form")
        return canonical

    def _directories(self, canonical: str) -> list[Path]:
        roots = [self.root] + ([self.uploads_root] if self.uploads_root is not None else [])
        return [root / canonical for root in roots if (root / canonical).is_dir()]

    def project_dir(self, project_id: str) -> Path:
        """The project directory, or its uploads directory for a project that has
        only uploaded files. Raises ToolInputError for an unknown project."""
        canonical = self._canonical(project_id)
        directories = self._directories(canonical)
        if not directories:
            raise ToolInputError(f"unknown project {canonical}")
        return directories[0]

    def _base(self, canonical: str, path: PurePosixPath) -> Path:
        """The directory a project-relative path is looked up in."""
        uploaded = self.uploads_root is not None and path.parts[:1] == (UPLOADS_DIR,)
        root = self.uploads_root if uploaded and self.uploads_root is not None else self.root
        return root / canonical

    def resolve(
        self, project_id: str, relative: str, suffixes: tuple[str, ...]
    ) -> tuple[Path, str]:
        """The file and its normalised project-relative path. Raises ToolInputError."""
        canonical = self.project_dir(project_id).name
        path = PurePosixPath(relative.replace("\\", "/"))
        if not relative.strip() or path.is_absolute() or relative.startswith("~"):
            raise ToolInputError("the path must be relative to the project directory")
        if ".." in path.parts:
            raise ToolInputError("the path must not contain '..'")
        if path.suffix.lower() not in suffixes:
            raise ToolInputError(f"the file must end in {' or '.join(suffixes)}")
        path = PurePosixPath(*[p for p in path.parts if p != "."])
        directory = self._base(canonical, path)
        candidate = directory / path
        try:
            resolved = candidate.resolve(strict=True)
            base = directory.resolve(strict=True)
        except (FileNotFoundError, RuntimeError):
            raise ToolInputError(f"no such file: {path}") from None
        if not resolved.is_relative_to(base):
            raise ToolInputError("the path leaves the project directory")
        if not resolved.is_file():
            raise ToolInputError(f"not a file: {path}")
        if resolved.stat().st_size > MAX_FILE_BYTES:
            raise ToolInputError(f"{path} is larger than {MAX_FILE_BYTES // 1024 // 1024} MB")
        return resolved, str(path)

    def contained(self, project_id: str, path: Path) -> Path | None:
        """The resolved path if it exists inside the project (its directory or its
        uploads), else None."""
        directories = [
            d.resolve(strict=True) for d in self._directories(self._canonical(project_id))
        ]
        try:
            resolved = path.resolve(strict=True)
        except (FileNotFoundError, RuntimeError):
            return None
        inside = any(resolved.is_relative_to(directory) for directory in directories)
        return resolved if inside and resolved.is_file() else None


def read_text(path: Path, display: str) -> str:
    """The file's text with its line endings untouched (no universal-newline
    translation), so that diffs keep CRLF files intact."""
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise ToolInputError(f"{display} is not UTF-8 text") from None
