"""The sample chapter and its bibliography, taken from the unpacked arXiv source,
and the seeded copy.

`build_chapter` follows `\\input`/`\\include` from the main file (never outside the
source directory), drops comments, `\\iffalse … \\fi` and `comment` environments,
copies the chosen sections and writes the BibTeX entries they cite. `seed` applies
`seeded_errors.jsonl` to the result. The text is the authors' own; nothing here
writes or rewrites prose.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from latex_mcp.bibtex import RawEntry, parse
from latex_mcp.latex import latex_to_text

from citeguard_bench.dev.records import (
    BUILD,
    CHAPTER_CLEAN,
    CHAPTER_SEEDED,
    REFERENCES,
    SEEDED,
    SEEDED_ERRORS,
    ChapterSource,
    DevError,
    SeededError,
)

CITE = re.compile(
    r"\\(?:[cC]ite[a-zA-Z]*|[pP]arencite|[tT]extcite|[aA]utocite|footcite)\*?"
    r"(?:\[[^\]]*\]){0,2}\{([^}]*)\}"
)
INPUT = re.compile(r"\\(?:input|include|subfile)\s*\{([^}]+)\}")
BIBLIOGRAPHY = re.compile(
    r"\\bibliography\s*\{([^}]+)\}|\\addbibresource(?:\[[^\]]*\])?\{([^}]+)\}"
)
HEADING = re.compile(r"\\(part|chapter|section|subsection|subsubsection)\*?\s*(?:\[[^\]]*\])?\s*\{")
LEVELS = {"part": 0, "chapter": 1, "section": 2, "subsection": 3, "subsubsection": 4}
# Where the body of a paper ends, whatever heading comes next.
END_OF_BODY = re.compile(
    r"\\end\{document\}|\\appendix\b|\\bibliography\s*\{|\\printbibliography"
    r"|\\begin\{thebibliography\}"
)
CONDITIONAL = re.compile(r"\\(if[a-zA-Z]*|fi)(?![a-zA-Z])")
# Commands named \if… that are not TeX conditionals and have no \fi.
NOT_CONDITIONAL = ("ifthenelse", "iftoggle", "ifbool", "ifstr", "ifdefstring", "ifdefempty")
COMMENT_ENV = re.compile(r"\\begin\{comment\}.*?\\end\{comment\}", re.S)
MAX_DEPTH = 10


@dataclass
class ChapterResult:
    sections: list[str]
    lines: int
    citations: int
    cited_keys: list[str]
    missing_keys: list[str] = field(default_factory=list)


@dataclass
class SeededLine:
    error_id: str
    line: int
    failure_mode: str
    find: str
    replace: str
    note: str
    cite_keys: list[str]


# --- reading the source --------------------------------------------------------


def strip_comments(text: str) -> str:
    """Drops `%` comments; a line that held only a comment is dropped entirely."""
    kept: list[str] = []
    for line in text.splitlines():
        cut = _comment_start(line)
        if cut is None:
            kept.append(line.rstrip())
        elif line[:cut].strip():
            kept.append(line[:cut].rstrip())
    return "\n".join(kept) + "\n"


def _comment_start(line: str) -> int | None:
    for match in re.finditer("%", line):
        backslashes = len(line[: match.start()]) - len(line[: match.start()].rstrip("\\"))
        if backslashes % 2 == 0:
            return match.start()
    return None


def strip_disabled(text: str) -> str:
    """Drops `\\iffalse … \\fi` blocks (nested conditionals counted) and `comment`
    environments: authors park old text there, and it is not part of the paper."""
    text = COMMENT_ENV.sub("", text)
    while (start := text.find("\\iffalse")) >= 0:
        depth, end = 0, None
        for match in CONDITIONAL.finditer(text, start):
            name = match.group(1)
            if name == "fi":
                depth -= 1
                if depth == 0:
                    end = match.end()
                    break
            elif not name.startswith(NOT_CONDITIONAL):
                depth += 1
        if end is None:
            raise DevError("an \\iffalse block has no matching \\fi")
        text = text[:start] + text[end:]
    return text


def _resolve(root: Path, name: str) -> Path:
    candidate = (root / name.strip()).resolve()
    if not candidate.exists() and candidate.suffix != ".tex":
        candidate = candidate.with_name(candidate.name + ".tex")
    if not candidate.is_relative_to(root.resolve()):
        raise DevError(f"{name} points outside the source directory")
    if not candidate.is_file():
        raise DevError(f"{name} is not in the source")
    return candidate


def expand(root: Path, name: str, depth: int = 0) -> str:
    """The file with its comments and disabled blocks removed and its \\input files
    inlined (an \\input inside an \\iffalse block is never followed)."""
    if depth > MAX_DEPTH:
        raise DevError(f"\\input nests more than {MAX_DEPTH} levels deep at {name}")
    raw = _resolve(root, name).read_text(encoding="utf-8", errors="replace")
    text = strip_disabled(strip_comments(raw))
    return INPUT.sub(lambda m: expand(root, m.group(1), depth + 1).rstrip("\n"), text)


# --- sections --------------------------------------------------------------------


@dataclass
class _Heading:
    start: int
    level: int
    title: str


def _balanced(text: str, i: int) -> int:
    """The index just past the brace that closes the one before `i`."""
    depth = 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
        if depth == 0:
            return i
    raise DevError("a heading's title has no closing brace")


def headings(text: str) -> list[_Heading]:
    found = []
    for match in HEADING.finditer(text):
        end = _balanced(text, match.end())
        title = latex_to_text(text[match.end() : end - 1])
        found.append(_Heading(match.start(), LEVELS[match.group(1)], title))
    return found


def _same_title(a: str, b: str) -> bool:
    return " ".join(a.casefold().split()) == " ".join(b.casefold().split())


def extract_sections(text: str, titles: list[str]) -> list[str]:
    """Each named section from its heading up to the next heading of the same or a
    higher level, or the end of the paper's body."""
    found = headings(text)
    body_end = m.start() if (m := END_OF_BODY.search(text)) else len(text)
    parts = []
    for title in titles:
        matches = [h for h in found if _same_title(h.title, title)]
        if not matches:
            available = "; ".join(h.title for h in found) or "none"
            raise DevError(f"no section titled {title!r} (headings: {available})")
        if len(matches) > 1:
            raise DevError(f"{len(matches)} sections are titled {title!r}")
        heading = matches[0]
        end = min(
            [h.start for h in found if h.start > heading.start and h.level <= heading.level]
            + [body_end if body_end > heading.start else len(text)]
        )
        parts.append(text[heading.start : end].strip("\n"))
    return parts


def cited_keys(text: str) -> list[str]:
    """Cite keys in order of first citation."""
    keys: dict[str, None] = {}
    for match in CITE.finditer(text):
        for key in match.group(1).split(","):
            if key.strip():
                keys.setdefault(key.strip(), None)
    return list(keys)


def _tidy(text: str) -> str:
    """Trailing spaces removed and runs of blank lines collapsed to one."""
    lines = [line.rstrip() for line in text.splitlines()]
    tidy: list[str] = []
    for line in lines:
        if line or (tidy and tidy[-1]):
            tidy.append(line)
    return "\n".join(tidy).strip("\n") + "\n"


# --- the chapter and its bibliography ------------------------------------------


def serialize(entry: RawEntry) -> str:
    fields = ",\n".join(f"  {name} = {{{value}}}" for name, value in entry.fields.items())
    return f"@{entry.entry_type}{{{entry.key},\n{fields}\n}}\n"


def bib_files(root: Path, source: ChapterSource, document: str) -> list[Path]:
    """The `.bib` files in source.toml, all of which must exist, or else those the
    document names that the source contains (`IEEEabrv` and other files from the
    TeX distribution are not shipped with a paper)."""
    if source.bib:
        return [_resolve(root, _bib_name(name)) for name in source.bib]
    named = [
        n.strip()
        for match in BIBLIOGRAPHY.finditer(document)
        for n in (match.group(1) or match.group(2)).split(",")
    ]
    paths = []
    for name in named:
        try:
            paths.append(_resolve(root, _bib_name(name)))
        except DevError:
            continue
    if not paths:
        found = ", ".join(named) or "none"
        raise DevError(f"no .bib file of the document is in the source (named: {found})")
    return paths


def _bib_name(name: str) -> str:
    return name if name.endswith(".bib") else name + ".bib"


def build_chapter(directory: Path, source: ChapterSource, root: Path) -> ChapterResult:
    document = expand(root, source.main)
    sections = extract_sections(document, source.sections)
    header = (
        f"% CiteGuard development set (P-06), written by `python -m citeguard_bench dev chapter`.\n"
        f"% Source: arXiv:{source.arxiv_id} ({source.licence}), {source.main}, sections: "
        f"{'; '.join(source.sections)}.\n"
        "% Do not edit or commit this file; change benchmarks/dev/source.toml and rebuild.\n"
    )
    chapter = header + "\n" + _tidy("\n\n".join(sections))
    keys = cited_keys(chapter)

    entries: dict[str, RawEntry] = {}
    for path in bib_files(root, source, document):
        for key, entry in parse(path.read_text(encoding="utf-8", errors="replace")).items():
            entries.setdefault(key, entry)
    missing = [k for k in keys if k not in entries]
    references = "".join(serialize(entries[k]) + "\n" for k in keys if k in entries)

    build = directory / BUILD
    build.mkdir(exist_ok=True)
    (build / CHAPTER_CLEAN).write_text(chapter, encoding="utf-8")
    (build / REFERENCES).write_text(references, encoding="utf-8")
    return ChapterResult(
        sections=list(source.sections),
        lines=chapter.count("\n"),
        citations=sum(len(m.group(1).split(",")) for m in CITE.finditer(chapter)),
        cited_keys=keys,
        missing_keys=missing,
    )


def bib_title(entry: RawEntry) -> str:
    return latex_to_text(entry.fields.get("title", ""))


def read_references(directory: Path) -> dict[str, RawEntry]:
    path = directory / BUILD / REFERENCES
    if not path.exists():
        raise DevError(f"{BUILD}/{REFERENCES} is missing; run `dev chapter` first")
    return parse(path.read_text(encoding="utf-8"))


# --- the seeded copy -------------------------------------------------------------


def apply_errors(chapter: str, errors: list[SeededError]) -> tuple[str, list[SeededLine]]:
    text, placed = chapter, []
    lines_taken: dict[int, str] = {}
    for error in errors:
        count = text.count(error.find)
        if count != 1:
            where = "does not occur" if count == 0 else f"occurs {count} times"
            raise DevError(f"{SEEDED_ERRORS}: {error.error_id}: find {where} in the chapter")
        at = text.index(error.find)
        line = text.count("\n", 0, at) + 1
        if line in lines_taken:
            raise DevError(
                f"{SEEDED_ERRORS}: {error.error_id} is on line {line} with "
                f"{lines_taken[line]}; put one error per line"
            )
        lines_taken[line] = error.error_id
        text = text[:at] + error.replace + text[at + len(error.find) :]
        placed.append(
            SeededLine(
                error_id=error.error_id,
                line=line,
                failure_mode=error.failure_mode,
                find=error.find,
                replace=error.replace,
                note=error.note,
                cite_keys=cited_keys(text.splitlines()[line - 1]),
            )
        )
    return text, placed


def seed(directory: Path, errors: list[SeededError]) -> list[SeededLine]:
    clean = directory / BUILD / CHAPTER_CLEAN
    if not clean.exists():
        raise DevError(f"{BUILD}/{CHAPTER_CLEAN} is missing; run `dev chapter` first")
    text, placed = apply_errors(clean.read_text(encoding="utf-8"), errors)
    (directory / BUILD / CHAPTER_SEEDED).write_text(text, encoding="utf-8")
    (directory / BUILD / SEEDED).write_text(
        "".join(json.dumps(line.__dict__, ensure_ascii=False) + "\n" for line in placed),
        encoding="utf-8",
    )
    return placed
