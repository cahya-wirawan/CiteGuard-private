"""The four latex-mcp tools: golden files on the sample chapter, path
containment, BibTeX resolution, and diffs checked with `git apply`.

Regenerate the golden file after a deliberate parser change with
`UPDATE_GOLDEN=1 uv run pytest mcp-servers/latex-mcp`, and review the diff.
"""

import json
import os
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from latex_mcp.server import build_server

FIXTURES = Path(__file__).parent / "fixtures"
PROJECT_ID = "0190a5f1-0000-7000-8000-000000000001"
GOLDEN = Path(__file__).parent / "golden" / "related-work.segments.json"
CHAPTER = "chapters/related-work.tex"


@pytest.fixture
def projects_root(tmp_path: Path) -> Path:
    """A projects root holding one copy of the sample project, per test."""
    root = tmp_path / "projects"
    shutil.copytree(FIXTURES / "sample", root / PROJECT_ID)
    return root


@pytest.fixture
def project_dir(projects_root: Path) -> Path:
    return projects_root / PROJECT_ID


@pytest.fixture
async def client(projects_root: Path) -> AsyncIterator[Client[Any]]:
    async with Client(build_server("token", projects_root)) as c:
        yield c


async def call(client: Client[Any], tool: str, **arguments: Any) -> Any:
    result = await client.call_tool(tool, {"project_id": PROJECT_ID, **arguments})
    content = result.structured_content
    assert content is not None
    return content.get("result", content)


# --- parse_latex_section -----------------------------------------------------


async def test_sample_chapter_matches_the_golden_file(client: Client[Any]) -> None:
    segments = await call(client, "parse_latex_section", file_path=CHAPTER)
    if os.environ.get("UPDATE_GOLDEN"):
        GOLDEN.write_text(json.dumps(segments, indent=2, ensure_ascii=False) + "\n")
    assert segments == json.loads(GOLDEN.read_text())


async def test_line_numbers_and_cite_variants(client: Client[Any]) -> None:
    by_line = {
        s["line_start"]: s for s in await call(client, "parse_latex_section", file_path=CHAPTER)
    }
    # A sentence over three lines, \citep with a page and \citet* with a tie.
    spread = by_line[14]
    assert spread["line_end"] == 16
    assert spread["cite_keys"] == ["lindqvist2021", "marsh2022"]
    assert "71.3% recall@10" in spread["text"] and "64.8%" in spread["text"]
    # Two keys in one \citep; a trailing comment ends the line before it.
    assert by_line[7]["cite_keys"] == [] and by_line[7]["line_end"] == 7
    assert by_line[8]["cite_keys"] == ["lindqvist2021", "okafor2019"]
    # \citep with two optional arguments; e.g.\ does not end the sentence.
    assert by_line[17]["text"].startswith("Hybrid retrieval combines both, e.g. by")
    assert by_line[17]["cite_keys"] == ["marsh2022"]
    # "et al." does not end the sentence; \citeyearpar counts as a citation.
    assert by_line[19]["cite_keys"] == ["marsh2022"]
    # \parencite, \textcite in a footnote, \cite in a caption and \autocite in a list.
    assert by_line[22]["cite_keys"] == ["novak2020"]
    assert by_line[23]["cite_keys"] == ["okafor2019"]
    assert by_line[33]["cite_keys"] == ["lindqvist2021"]
    assert by_line[41]["cite_keys"] == ["okafor2019"]
    # Math is skipped: nothing from the equation on lines 25 to 27.
    assert not any(25 <= line <= 27 for line in by_line)
    for segment in by_line.values():
        assert "%" not in segment["text"].replace("71.3%", "").replace("64.8%", "")
        assert "\\textbf" not in segment["text"] and "\\label" not in segment["text"]


async def test_section_filter_includes_subsections(client: Client[Any]) -> None:
    retrieval = await call(
        client,
        "parse_latex_section",
        file_path=CHAPTER,
        section_heading="retrieval  for verification",
    )
    assert [s["line_start"] for s in retrieval] == [14, 17, 19, 22, 23, 28, 33]
    assert {s["section"] for s in retrieval} == {"Retrieval for Verification", "Handling Numbers"}
    numbers = await call(
        client, "parse_latex_section", file_path=CHAPTER, section_heading="Handling Numbers"
    )
    assert [s["line_start"] for s in numbers] == [22, 23, 28, 33]


async def test_unknown_section_lists_the_headings(client: Client[Any]) -> None:
    with pytest.raises(ToolError, match="no heading 'Methods'.*'Related Work'"):
        await call(client, "parse_latex_section", file_path=CHAPTER, section_heading="Methods")


# --- path containment --------------------------------------------------------


@pytest.mark.parametrize(
    ("file_path", "message"),
    [
        ("../escape.tex", "must not contain '..'"),
        ("chapters/../../escape.tex", "must not contain '..'"),
        ("/etc/passwd.tex", "must be relative"),
        ("~/thesis.tex", "must be relative"),
        ("\\\\server\\share\\x.tex", "must be relative"),
        ("", "must be relative"),
        ("chapters/missing.tex", "no such file"),
        ("references.bib", "must end in .tex"),
        ("chapters", "must end in .tex"),
    ],
)
async def test_paths_outside_the_project_are_rejected(
    client: Client[Any], file_path: str, message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        await call(client, "parse_latex_section", file_path=file_path)


async def test_symlinks_out_of_the_project_are_rejected(
    client: Client[Any], projects_root: Path, project_dir: Path
) -> None:
    secret = projects_root.parent / "secret.tex"
    secret.write_text("Secret text.\n")
    (project_dir / "chapters" / "link.tex").symlink_to(secret)
    (project_dir / "outside").symlink_to(projects_root.parent, target_is_directory=True)
    for path in ("chapters/link.tex", "outside/secret.tex"):
        with pytest.raises(ToolError, match="leaves the project directory"):
            await call(client, "parse_latex_section", file_path=path)
    # A symlink that stays inside the project is fine.
    (project_dir / "alias.tex").symlink_to(project_dir / CHAPTER)
    assert await call(client, "parse_latex_section", file_path="alias.tex")


async def test_another_projects_files_are_out_of_reach(
    client: Client[Any], projects_root: Path
) -> None:
    other = "0190a5f1-0000-7000-8000-000000000002"
    shutil.copytree(projects_root / PROJECT_ID, projects_root / other)
    for project_id, message in [
        ("../" + other, "must be a UUID"),
        (PROJECT_ID + "/../" + other, "must be a UUID"),
        ("not-a-uuid", "must be a UUID"),
        ("0190a5f100007000800000000000000a", "canonical form"),
        ("0190a5f1-0000-7000-8000-00000000000a", "unknown project"),
    ]:
        with pytest.raises(ToolError, match=message):
            await client.call_tool(
                "parse_latex_section", {"project_id": project_id, "file_path": CHAPTER}
            )


# --- resolve_bibtex_key ------------------------------------------------------


async def test_bibtex_entries_are_normalised(client: Client[Any]) -> None:
    okafor = await call(
        client, "resolve_bibtex_key", bib_path="references.bib", cite_key="okafor2019"
    )
    assert okafor == {
        "cite_key": "okafor2019",
        "entry_type": "article",
        "title": "A Taxonomy of Citation Errors in Theses",
        "authors": ["Chidi Okafor", "Anna Müller"],
        "year": 2019,
        "doi": "10.1234/jcs.2019.042",
        "arxiv_id": None,
        "pdf_sha256": None,
    }
    lindqvist = await call(
        client, "resolve_bibtex_key", bib_path="references.bib", cite_key="LINDQVIST2021"
    )
    assert lindqvist["cite_key"] == "lindqvist2021"  # case-insensitive fallback
    assert lindqvist["authors"] == ["Erik Lindqvist", "João Baço"]  # "others" dropped
    assert lindqvist["arxiv_id"] == "2105.01234"  # from eprint, version removed
    assert lindqvist["pdf_sha256"] == (
        "3372ad9a1cc1053842b6ccefad5fceb0936fc4a774d9569eb5f6dce415ad7888"
    )
    marsh = await call(
        client, "resolve_bibtex_key", bib_path="references.bib", cite_key="marsh2022"
    )
    assert (marsh["year"], marsh["arxiv_id"]) == (2022, "2203.04567")  # from date and url
    novak = await call(
        client, "resolve_bibtex_key", bib_path="references.bib", cite_key="novak2020"
    )
    assert novak["arxiv_id"] == "2001.00001"  # from an arXiv DOI
    # A `file` field pointing outside the project yields no checksum.
    dubois = await call(
        client, "resolve_bibtex_key", bib_path="references.bib", cite_key="dubois2023"
    )
    assert dubois["pdf_sha256"] is None


async def test_unknown_bibtex_key(client: Client[Any]) -> None:
    with pytest.raises(ToolError, match="no entry 'nobody2024'"):
        await call(client, "resolve_bibtex_key", bib_path="references.bib", cite_key="nobody2024")


async def test_pdf_symlink_out_of_the_project_is_not_hashed(
    client: Client[Any], projects_root: Path, project_dir: Path
) -> None:
    outside = projects_root.parent / "outside.pdf"
    outside.write_bytes(b"%PDF-1.4 outside")
    target = project_dir / "papers" / "lindqvist2021.pdf"
    target.unlink()
    target.symlink_to(outside)
    entry = await call(
        client, "resolve_bibtex_key", bib_path="references.bib", cite_key="lindqvist2021"
    )
    assert entry["pdf_sha256"] is None


def test_bibtex_parser_edge_cases() -> None:
    from latex_mcp import bibtex

    entries = bibtex.parse(
        """
        @string{conf = "Conf" # " on Tests"}
        @misc{broken, title = {unclosed
        @article(paren2020, title = "A {"}quoted{"} title", journal = conf, year = 2020)
        @article{dup, title = {First}}
        @article{dup, title = {Second}}
        """
    )
    assert entries["paren2020"].fields["journal"] == "Conf on Tests"
    assert entries["dup"].fields["title"] == "First"
    assert "broken" not in entries


# --- generate_latex_diff -----------------------------------------------------

UNCHANGED_LINE_6 = (
    "Citation auditing has a long history in scholarly communication \\cite{okafor2019}."
)
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def apply(project_dir: Path, diff: str) -> None:
    patch = project_dir.parent / "change.patch"
    patch.write_text(diff, newline="")
    subprocess.run(["git", "apply", "--check", str(patch)], cwd=project_dir, check=True)
    subprocess.run(["git", "apply", str(patch)], cwd=project_dir, check=True)


@needs_git
@pytest.mark.parametrize(
    ("line_start", "line_end", "replacement"),
    [
        (14, 16, "Dense retrievers reach 71.3\\% recall@10 \\citep{lindqvist2021}.\n"),
        (1, 1, "% A new first line.\n% And a second one."),
        (44, 44, "Does any system address all three? Not yet \\citep{dubois2023}."),
        (40, 42, ""),
        (6, 6, "One.\nTwo.\nThree.\n"),
    ],
)
async def test_diffs_apply_with_git(
    client: Client[Any], project_dir: Path, line_start: int, line_end: int, replacement: str
) -> None:
    original = (project_dir / CHAPTER).read_text()
    result = await call(
        client,
        "generate_latex_diff",
        file_path=CHAPTER,
        line_start=line_start,
        line_end=line_end,
        replacement=replacement,
    )
    assert result["file_path"] == CHAPTER
    assert (project_dir / CHAPTER).read_text() == original  # nothing written
    apply(project_dir, result["diff"])

    lines = original.splitlines(keepends=True)
    new = (
        [line + "\n" for line in replacement.removesuffix("\n").split("\n")] if replacement else []
    )
    expected = "".join(lines[: line_start - 1] + new + lines[line_end:])
    assert (project_dir / CHAPTER).read_text() == expected


@needs_git
async def test_diff_keeps_crlf_and_a_missing_final_newline(
    client: Client[Any], project_dir: Path
) -> None:
    path = project_dir / "chapters" / "windows.tex"
    path.write_bytes(b"First line.\r\nSecond line.\r\nLast line without newline.")
    for line_start, line_end, replacement, expected in [
        (2, 2, "Changed.", b"First line.\r\nChanged.\r\nLast line without newline."),
        (3, 3, "New last.", b"First line.\r\nChanged.\r\nNew last."),
    ]:
        result = await call(
            client,
            "generate_latex_diff",
            file_path="chapters/windows.tex",
            line_start=line_start,
            line_end=line_end,
            replacement=replacement,
        )
        apply(project_dir, result["diff"])
        assert path.read_bytes() == expected


@pytest.mark.parametrize(
    ("line_start", "line_end", "replacement", "message"),
    [
        (0, 1, "x", "outside"),
        (44, 45, "x", "outside"),
        (5, 4, "x", "outside"),
        (6, 6, UNCHANGED_LINE_6, "unchanged"),
        (6, 6, "x" * 20_001, "longer than"),
    ],
)  # fmt: skip
async def test_invalid_diffs_are_rejected(
    client: Client[Any], line_start: int, line_end: int, replacement: str, message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        await call(
            client,
            "generate_latex_diff",
            file_path=CHAPTER,
            line_start=line_start,
            line_end=line_end,
            replacement=replacement,
        )


# --- read_latex_lines --------------------------------------------------------


@needs_git
async def test_read_lines_round_trip_through_a_diff(client: Client[Any], project_dir: Path) -> None:
    original = (project_dir / CHAPTER).read_text()
    lines = await call(client, "read_latex_lines", file_path=CHAPTER, line_start=14, line_end=16)
    assert lines["file_path"] == CHAPTER
    assert lines["text"] == "".join(original.splitlines(keepends=True)[13:16]).removesuffix("\n")
    edited = lines["text"].replace("71.3", "73.1")
    result = await call(
        client,
        "generate_latex_diff",
        file_path=CHAPTER,
        line_start=14,
        line_end=16,
        replacement=edited,
    )
    apply(project_dir, result["diff"])
    assert (project_dir / CHAPTER).read_text() == original.replace("71.3", "73.1")


async def test_read_lines_strips_crlf(client: Client[Any], project_dir: Path) -> None:
    (project_dir / "chapters" / "windows.tex").write_bytes(b"One.\r\nTwo.\r\nThree.")
    lines = await call(
        client, "read_latex_lines", file_path="chapters/windows.tex", line_start=2, line_end=3
    )
    assert lines["text"] == "Two.\nThree."


@pytest.mark.parametrize(
    ("file_path", "line_start", "line_end", "message"),
    [
        (CHAPTER, 0, 1, "outside"),
        (CHAPTER, 44, 45, "outside"),
        (CHAPTER, 1, 41, "at most 40"),
        ("../escape.tex", 1, 1, ".."),
        ("papers/lindqvist2021.pdf", 1, 1, ".tex"),
    ],
)  # fmt: skip
async def test_invalid_reads_are_rejected(
    client: Client[Any], file_path: str, line_start: int, line_end: int, message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        await call(
            client, "read_latex_lines", file_path=file_path, line_start=line_start,
            line_end=line_end,
        )  # fmt: skip


# --- the server --------------------------------------------------------------


async def test_tools_are_listed_as_read_only(client: Client[Any]) -> None:
    tools = {tool.name: tool for tool in await client.list_tools()}
    assert set(tools) == {
        "parse_latex_section",
        "resolve_bibtex_key",
        "read_latex_lines",
        "generate_latex_diff",
    }
    for tool in tools.values():
        assert tool.annotations is not None and tool.annotations.read_only_hint is True


# --- uploaded files (THESIS_UPLOADS_ROOT) -------------------------------------


def _uploads(tmp_path: Path, project_id: str = PROJECT_ID) -> tuple[Path, Path]:
    """An uploads root holding the sample chapter and .bib as one upload."""
    root = tmp_path / "uploads"
    version = root / project_id / "uploads" / "20261205-120000"
    version.mkdir(parents=True)
    shutil.copy(FIXTURES / "sample" / CHAPTER, version / "related-work.tex")
    shutil.copy(FIXTURES / "sample" / "references.bib", version / "references.bib")
    return root, version


async def test_uploaded_files_are_read_from_the_uploads_root(
    tmp_path: Path, projects_root: Path
) -> None:
    uploads, _ = _uploads(tmp_path)
    async with Client(build_server("token", projects_root, uploads)) as c:
        uploaded = await call(
            c, "parse_latex_section", file_path="uploads/20261205-120000/related-work.tex"
        )
        assert uploaded == await call(c, "parse_latex_section", file_path=CHAPTER)
        entry = await call(
            c,
            "resolve_bibtex_key",
            bib_path="./uploads/20261205-120000/references.bib",
            cite_key="okafor2019",
        )
        assert entry["cite_key"] == "okafor2019"
        lines = await call(
            c,
            "read_latex_lines",
            file_path="uploads/20261205-120000/related-work.tex",
            line_start=1,
            line_end=1,
        )
        assert lines["file_path"] == "uploads/20261205-120000/related-work.tex"


async def test_a_project_with_only_uploads_is_known(tmp_path: Path) -> None:
    other = "0190a5f1-0000-7000-8000-000000000003"
    uploads, _ = _uploads(tmp_path, other)
    async with Client(build_server("token", tmp_path / "projects", uploads)) as c:
        result = await c.call_tool(
            "parse_latex_section",
            {"project_id": other, "file_path": "uploads/20261205-120000/related-work.tex"},
        )
        assert result.structured_content
        with pytest.raises(ToolError, match="no such file"):
            await c.call_tool("parse_latex_section", {"project_id": other, "file_path": CHAPTER})


async def test_uploads_stay_inside_their_project(tmp_path: Path, projects_root: Path) -> None:
    uploads, version = _uploads(tmp_path)
    other = "0190a5f1-0000-7000-8000-000000000004"
    _, foreign = _uploads(tmp_path / "other", other)
    (version / "link.tex").symlink_to(foreign / "related-work.tex")
    (version / "checkout.tex").symlink_to(projects_root / PROJECT_ID / CHAPTER)
    async with Client(build_server("token", projects_root, uploads)) as c:
        with pytest.raises(ToolError, match="leaves the project directory"):
            await call(c, "parse_latex_section", file_path="uploads/20261205-120000/link.tex")
        # Out of the uploads directory, even into the project's own checkout.
        with pytest.raises(ToolError, match="leaves the project directory"):
            await call(c, "parse_latex_section", file_path="uploads/20261205-120000/checkout.tex")
        with pytest.raises(ToolError, match="must not contain"):
            await call(c, "parse_latex_section", file_path="uploads/../chapters/related-work.tex")


async def test_without_an_uploads_root_uploads_is_an_ordinary_directory(
    projects_root: Path, client: Client[Any]
) -> None:
    (projects_root / PROJECT_ID / "uploads").mkdir()
    shutil.copy(
        projects_root / PROJECT_ID / CHAPTER, projects_root / PROJECT_ID / "uploads" / "x.tex"
    )
    assert await call(client, "parse_latex_section", file_path="uploads/x.tex")
