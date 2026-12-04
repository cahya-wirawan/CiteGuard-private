"""The development set's committed files (`benchmarks/dev/`, decision P-06).

`source.toml` names the arXiv paper whose LaTeX source gives the sample chapter,
`papers.csv` the cited papers that CiteGuard indexes (the benchmark's format, but
with the source's own BibTeX keys), and `seeded_errors.jsonl` the mistakes planted
in the seeded copy of the chapter. Everything derived from the arXiv source is
written under `build/`, which git ignores, except the chapter and its `.bib` when
`commit_chapter` is set: a source under CC BY, CC BY-SA or CC0 may be shared with
changes, so those two files go to `chapter/` and are committed, with the
attribution the licence asks for in the chapter's header.
"""

import json
import re
import tomllib
from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from citeguard_bench.dataset import _brief
from citeguard_bench.schema import ARXIV_ID, FailureMode, Licence, PaperRecord, Sha256, Text

SOURCE = "source.toml"
SEEDED_ERRORS = "seeded_errors.jsonl"
BIB_MAP = "bib_map.csv"
BUILD = "build"
CHAPTER = "chapter"
CHAPTER_CLEAN = "chapter_clean.tex"
CHAPTER_SEEDED = "chapter_seeded.tex"
REFERENCES = "references.bib"
SEEDED = "seeded.jsonl"

# A BibTeX key as the source paper wrote it (`masuyama2025retrieval`, `LAP24`); it
# also names the PDF file, so it has no path separator.
BibKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_:.+-]*$")]

# Licences that allow sharing a changed copy (the chapter is an extract) without
# a non-commercial condition, with the deed to name in the attribution.
REDISTRIBUTABLE = {
    "CC-BY-4.0": "CC BY 4.0, https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-SA-4.0": "CC BY-SA 4.0, https://creativecommons.org/licenses/by-sa/4.0/",
    "CC0-1.0": "CC0 1.0, https://creativecommons.org/publicdomain/zero/1.0/",
}


class DevError(Exception):
    """A problem with the development set's files or its arXiv source."""


class DevPaperRecord(PaperRecord):
    """A row of the development set's `papers.csv`: the benchmark's columns, with
    the cite key taken unchanged from the source paper's `.bib`."""

    cite_key: BibKey


class ChapterSource(BaseModel):
    """`source.toml`: the arXiv paper the chapter comes from, pinned by version and
    by the sha256 of its e-print, and what to take from it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    arxiv_id: Annotated[str, Field(pattern=ARXIV_ID.pattern)]
    licence: Licence
    sha256: Sha256 | None = None
    # The main .tex file inside the source; a source that is one gzipped file is
    # saved as main.tex.
    main: Text
    # Headings of the sections to copy into the chapter, in the order given.
    sections: Annotated[list[Text], Field(min_length=1)]
    # .bib files inside the source; empty means those named by \bibliography or
    # \addbibresource in the main file.
    bib: list[Text] = []
    # Commit the chapter and its .bib (in chapter/) instead of keeping them in
    # build/; only for a licence in REDISTRIBUTABLE, and the attribution needs the
    # paper's title and authors.
    commit_chapter: bool = False
    title: str = ""
    authors: list[Text] = []

    @model_validator(mode="after")
    def _may_commit(self) -> Self:
        if not self.commit_chapter:
            return self
        if self.licence not in REDISTRIBUTABLE:
            raise ValueError(
                f"commit_chapter: {self.licence} does not allow sharing a changed copy; "
                f"allowed: {', '.join(REDISTRIBUTABLE)}"
            )
        if not self.title.strip() or not self.authors:
            raise ValueError("commit_chapter: the attribution needs title and authors")
        return self

    @property
    def abs_url(self) -> str:
        return f"https://arxiv.org/abs/{self.arxiv_id}"

    @property
    def eprint_url(self) -> str:
        return f"https://arxiv.org/e-print/{self.arxiv_id}"

    @property
    def slug(self) -> str:
        """The ID as a file name (old-style IDs contain a slash)."""
        return self.arxiv_id.replace("/", "_")


class SeededError(BaseModel):
    """One line of `seeded_errors.jsonl`: replace `find`, which must occur exactly
    once in the chapter, by `replace`. Neither may contain a line break, so the
    seeded chapter keeps the clean chapter's line numbers. A model may suggest one,
    but a person checks it against the PDF and decides (benchmarks/dev/README.md)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    error_id: Annotated[str, Field(pattern=r"^S\d{2}$")]
    failure_mode: FailureMode
    find: Annotated[str, Field(min_length=1)]
    replace: str
    # What is wrong and what the sentence should say; the M2 check compares
    # CiteGuard's patch with it.
    note: Text

    @model_validator(mode="after")
    def _one_line(self) -> Self:
        if "\n" in self.find or "\n" in self.replace:
            raise ValueError("find and replace stay on one line")
        if self.find == self.replace:
            raise ValueError("replace must differ from find")
        return self


def load_source(directory: Path) -> ChapterSource | None:
    """The chapter source, or None while `arxiv_id` is still empty (P-06 open)."""
    path = directory / SOURCE
    if not path.exists():
        raise DevError(f"{SOURCE}: missing")
    try:
        values = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise DevError(f"{SOURCE}: not TOML ({error})") from error
    if not values.get("arxiv_id"):
        return None
    if values.get("sha256") == "":
        values["sha256"] = None
    try:
        return ChapterSource.model_validate(values)
    except ValidationError as error:
        raise DevError(f"{SOURCE}: {_brief(error)}") from error


def chapter_dir(directory: Path, source: ChapterSource | None = None) -> Path:
    """Where the clean chapter and its .bib are: `chapter/` (committed) when the
    source sets commit_chapter, otherwise `build/`."""
    source = source if source is not None else load_source(directory)
    return directory / (CHAPTER if source is not None and source.commit_chapter else BUILD)


def write_source_hash(directory: Path, digest: str) -> None:
    """Fills in the empty `sha256` of source.toml, keeping the rest of the file."""
    path = directory / SOURCE
    text, count = re.subn(
        r'^sha256\s*=\s*""', f'sha256 = "{digest}"', path.read_text(encoding="utf-8"), flags=re.M
    )
    if count != 1:
        raise DevError(f'{SOURCE}: expected one line `sha256 = ""` to fill in')
    path.write_text(text, encoding="utf-8")


def load_seeded_errors(directory: Path) -> list[SeededError]:
    path = directory / SEEDED_ERRORS
    if not path.exists():
        raise DevError(f"{SEEDED_ERRORS}: missing")
    errors: list[SeededError] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            errors.append(SeededError.model_validate(json.loads(line)))
        except json.JSONDecodeError as error:
            raise DevError(f"{SEEDED_ERRORS}:{number}: not JSON ({error.msg})") from error
        except ValidationError as error:
            raise DevError(f"{SEEDED_ERRORS}:{number}: {_brief(error)}") from error
    seen: set[str] = set()
    for item in errors:
        if item.error_id in seen:
            raise DevError(f"{SEEDED_ERRORS}: {item.error_id} appears twice")
        seen.add(item.error_id)
    return errors
