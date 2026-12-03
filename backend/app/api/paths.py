"""Paths inside a project directory, as the API accepts them (TDD §7.1).

The rules are latex-mcp's for its tool arguments (`latex_mcp.paths`), so a path
the API accepts is one latex-mcp will look up: relative, no `..`, no NUL, and a
file of the expected kind.
"""

from pathlib import PurePosixPath

CHAPTER_SUFFIXES = (".tex", ".md")
BIB_SUFFIXES = (".bib",)
MAX_PATH_LENGTH = 1024


def project_relative(value: str, suffixes: tuple[str, ...]) -> str:
    """The path in normal form (`chapters/x.tex`), checked as latex-mcp checks a
    tool argument (`latex_mcp.paths`) before it touches the file system."""
    path = PurePosixPath(value.strip().replace("\\", "/"))
    if not str(path).strip(".") or path.is_absolute() or value.strip().startswith("~"):
        raise ValueError("the path must be relative to the project directory")
    if "\x00" in value:
        raise ValueError("the path must not contain a NUL character")
    if ".." in path.parts:
        raise ValueError("the path must not contain '..'")
    if path.suffix.lower() not in suffixes:
        raise ValueError(f"the file must end in {' or '.join(suffixes)}")
    return str(PurePosixPath(*[part for part in path.parts if part != "."]))
