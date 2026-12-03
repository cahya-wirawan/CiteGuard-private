"""Which papers of a project cite which, found deterministically (TDD §5.2, `CITES`).

Paper A cites paper B when A's text contains B's DOI or B's title. A title is
matched on a squashed form of the text (case-folded, everything but letters and
digits removed), so line breaks, hyphenation at a line end and punctuation in a
reference list do not hide it; a DOI is matched case-insensitively with white space
allowed between its characters, since a reference list breaks long DOIs. A title
shorter than `MIN_TITLE_CHARS` squashed characters is not matched, as it would also
match ordinary prose. B's title and DOI come from its `papers` row, so a paper
uploaded without either is never found as cited.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

MIN_TITLE_CHARS = 20


def squash(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[\W_]+", "", folded)


def squash_doi(doi: str) -> str:
    """A DOI keeps its punctuation; only white space and case are dropped."""
    text = unicodedata.normalize("NFKC", doi).casefold()
    text = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", text.strip())
    return "".join(text.split())


@dataclass(frozen=True)
class PaperIdentity:
    paper_id: str
    title: str | None
    doi: str | None


@dataclass(frozen=True)
class SearchableText:
    """A paper's text prepared once for both kinds of match."""

    folded: str
    squashed: str

    @classmethod
    def of(cls, text: str) -> "SearchableText":
        folded = unicodedata.normalize("NFKC", text).casefold()
        return cls(folded=folded, squashed=squash(text))


def doi_pattern(doi: str) -> re.Pattern[str]:
    """The DOI with optional white space between its characters, not followed by
    more DOI characters (10.1/ab must not match 10.1/abc)."""
    spaced = r"\s*".join(re.escape(char) for char in doi)
    return re.compile(rf"(?<![\w.]){spaced}(?![\w/]|\.\w)")


def mentions(text: SearchableText, paper: PaperIdentity) -> bool:
    if paper.doi:
        doi = squash_doi(paper.doi)
        if doi and doi_pattern(doi).search(text.folded):
            return True
    if paper.title:
        title = squash(paper.title)
        if len(title) >= MIN_TITLE_CHARS and title in text.squashed:
            return True
    return False


def cited_by(text: SearchableText, candidates: Iterable[PaperIdentity]) -> list[str]:
    """The ids of the candidates the text cites."""
    return [paper.paper_id for paper in candidates if mentions(text, paper)]
