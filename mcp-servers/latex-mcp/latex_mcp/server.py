"""The latex-mcp server: thesis sources and diffs (TDD §4.1).

Thesis files are read from PROJECTS_ROOT/{project_id} (in Compose the
read-only mount /data/projects), and the files an author uploaded through the
API (paths under `uploads/`) from THESIS_UPLOADS_ROOT/{project_id} (the
thesis_uploads volume, also mounted read-only here). They are never written: `generate_latex_diff`
returns a patch for the user to review, and `read_latex_lines` gives
`revision_patcher` the exact lines it rewrites.

**Project scope.** Every tool takes `project_id`, and every path is resolved
inside that project's directory. The argument is written by an agent that reads
the thesis, so the audit worker also sends the run's project in the
`X-CiteGuard-Project-Id` header: when that header is present, a call naming any
other project is refused.
"""

import hashlib
import os
from pathlib import Path, PurePosixPath

from citeguard_contracts import (
    PROJECT_HEADER,
    BibEntry,
    RawSegment,
    SourceLines,
    UnifiedDiff,
)
from citeguard_mcp import create_server, load_token, serve
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers

from latex_mcp import __version__, bibtex, latex
from latex_mcp.diff import read_lines, replace_lines
from latex_mcp.paths import ProjectFiles, ToolInputError, read_text

NAME = "latex-mcp"
PORT = 8001
DEFAULT_PROJECTS_ROOT = Path("/data/projects")

INSTRUCTIONS = (
    "Reads a thesis project's LaTeX sources and BibTeX files and proposes changes as "
    "unified diffs. Paths are relative to the project directory."
)


def _normalise(text: str) -> str:
    return " ".join(text.split()).casefold()


def _check_project(project_id: str) -> None:
    # Header names are case-insensitive; get_http_headers() returns them in lower case.
    bound = get_http_headers().get(PROJECT_HEADER.lower(), "").strip()
    if bound and project_id.strip() != bound:
        raise ToolError("project_id is not the project of this audit run")


def build_server(
    token: str,
    projects_root: Path = DEFAULT_PROJECTS_ROOT,
    uploads_root: Path | None = None,
) -> FastMCP:
    server = create_server(NAME, __version__, token, INSTRUCTIONS)
    files = ProjectFiles(projects_root, uploads_root)

    @server.tool(annotations={"readOnlyHint": True})
    def parse_latex_section(
        project_id: str, file_path: str, section_heading: str | None = None
    ) -> list[RawSegment]:
        """Split a chapter into sentences with their exact source lines and cited keys.

        Comments, styling macros, math and tables are removed; each citation command
        appears in the text as \\cite{key1,key2}. With section_heading, only sentences
        under that heading (and its subsections) are returned.
        """
        _check_project(project_id)
        try:
            path, display = files.resolve(project_id, file_path, (".tex",))
            source = read_text(path, display)
        except ToolInputError as error:
            raise ToolError(str(error)) from None
        found = latex.sentences(source)
        if section_heading is not None:
            wanted = _normalise(section_heading)
            if wanted not in {_normalise(t) for t in latex.heading_titles(source)}:
                titles = ", ".join(repr(t) for t in latex.heading_titles(source)[:20])
                raise ToolError(f"no heading {section_heading!r} in {display}; headings: {titles}")
            found = [s for s in found if wanted in {_normalise(t) for t in s.sections}]
        return [
            RawSegment(
                text=s.text,
                line_start=s.line_start,
                line_end=s.line_end,
                cite_keys=s.cite_keys,
                section=s.sections[-1] if s.sections else None,
            )
            for s in found
        ]

    @server.tool(annotations={"readOnlyHint": True})
    def resolve_bibtex_key(project_id: str, bib_path: str, cite_key: str) -> BibEntry:
        """Look up one entry of a .bib file: normalised title, authors, year, DOI,
        arXiv ID, and the SHA-256 of its PDF if the entry's `file` field names one
        inside the project."""
        _check_project(project_id)
        try:
            path, display = files.resolve(project_id, bib_path, (".bib",))
            entries = bibtex.parse(read_text(path, display))
        except ToolInputError as error:
            raise ToolError(str(error)) from None
        entry = bibtex.find(entries, cite_key.strip())
        if entry is None:
            raise ToolError(f"no entry {cite_key!r} in {display}")
        pdf_sha256 = None
        if (pdf := bibtex.pdf_path(entry)) and not PurePosixPath(pdf).is_absolute():
            located = files.contained(project_id, path.parent / pdf)
            if located is not None:
                pdf_sha256 = hashlib.sha256(located.read_bytes()).hexdigest()
        title = entry.fields.get("title")
        return BibEntry(
            cite_key=entry.key,
            entry_type=entry.entry_type,
            title=latex.latex_to_text(title) if title else None,
            authors=bibtex.authors(entry),
            year=bibtex.year(entry),
            doi=bibtex.doi(entry),
            arxiv_id=bibtex.arxiv_id(entry),
            pdf_sha256=pdf_sha256,
        )

    @server.tool(annotations={"readOnlyHint": True})
    def read_latex_lines(
        project_id: str, file_path: str, line_start: int, line_end: int
    ) -> SourceLines:
        """Return lines line_start to line_end (inclusive, 1-based, at most 40) exactly
        as written, joined with \\n: the text a generate_latex_diff replacement for the
        same lines starts from."""
        _check_project(project_id)
        try:
            path, display = files.resolve(project_id, file_path, (".tex", ".bib"))
            text = read_lines(read_text(path, display), display, line_start, line_end)
        except ToolInputError as error:
            raise ToolError(str(error)) from None
        return SourceLines(file_path=display, line_start=line_start, line_end=line_end, text=text)

    @server.tool(annotations={"readOnlyHint": True})
    def generate_latex_diff(
        project_id: str, file_path: str, line_start: int, line_end: int, replacement: str
    ) -> UnifiedDiff:
        """Propose replacing lines line_start to line_end (inclusive, 1-based) with
        replacement. Returns a unified diff that applies with `git apply`; the file
        itself is not changed. An empty replacement deletes the lines."""
        _check_project(project_id)
        try:
            path, display = files.resolve(project_id, file_path, (".tex", ".bib"))
            diff = replace_lines(
                read_text(path, display), display, line_start, line_end, replacement
            )
        except ToolInputError as error:
            raise ToolError(str(error)) from None
        return UnifiedDiff(file_path=display, line_start=line_start, line_end=line_end, diff=diff)

    return server


def main() -> None:
    root = Path(os.environ.get("PROJECTS_ROOT") or DEFAULT_PROJECTS_ROOT)
    uploads = os.environ.get("THESIS_UPLOADS_ROOT")
    serve(build_server(load_token(), root, Path(uploads) if uploads else None), PORT)
