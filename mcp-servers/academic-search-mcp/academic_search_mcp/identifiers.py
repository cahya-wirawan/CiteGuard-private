"""Identifier validation (TDD §4.3). The identifier comes from a language model, so
only the exact forms below are accepted, and anything else, in particular a title
or a sentence, is rejected with a pointer to `search_candidate_citations`.
"""

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["doi", "arxiv", "openalex", "semantic_scholar"]

DOI = re.compile(r"10\.\d{4,9}/\S+")
ARXIV_NEW = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")
ARXIV_OLD = re.compile(r"([a-z][a-z\-]*(?:\.[A-Z]{2})?/\d{7})(v\d+)?")
OPENALEX = re.compile(r"[Ww](\d{4,12})")
S2_SHA = re.compile(r"[0-9a-f]{40}")
S2_CORPUS = re.compile(r"corpusid:(\d{1,12})", re.IGNORECASE)


class IdentifierError(ValueError):
    pass


@dataclass(frozen=True)
class Identifier:
    kind: Kind
    value: str  # normalised: DOI lower case, arXiv without version, OpenAlex "W…"

    def __str__(self) -> str:
        return self.value


def parse(raw: str) -> Identifier:
    text = raw.strip()
    if not text or len(text) > 200 or any(c.isspace() for c in text):
        raise IdentifierError(
            "not an identifier: give a DOI, an arXiv ID, an OpenAlex work ID or a Semantic "
            "Scholar paper ID; to find papers by their content, use search_candidate_citations"
        )
    lowered = text.lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if lowered.startswith(prefix):
            text, lowered = text[len(prefix) :], lowered[len(prefix) :]
            break
    if DOI.fullmatch(lowered):
        return Identifier("doi", lowered)

    arxiv = re.sub(r"^(arxiv:|https?://(www\.)?arxiv\.org/(abs|pdf)/)", "", text, flags=re.I)
    arxiv = arxiv.removesuffix(".pdf")
    for pattern in (ARXIV_NEW, ARXIV_OLD):
        if match := pattern.fullmatch(arxiv):
            return Identifier("arxiv", match.group(1))

    openalex = re.sub(r"^https?://(api\.)?openalex\.org/(works/)?", "", text, flags=re.I)
    if match := OPENALEX.fullmatch(openalex):
        return Identifier("openalex", f"W{match.group(1)}")
    if S2_SHA.fullmatch(lowered):
        return Identifier("semantic_scholar", lowered)
    if match := S2_CORPUS.fullmatch(text):
        return Identifier("semantic_scholar", f"CorpusId:{match.group(1)}")
    raise IdentifierError(
        f"{raw.strip()!r} is not a DOI, arXiv ID, OpenAlex work ID (W…) or Semantic Scholar "
        "paper ID; to find papers by their content, use search_candidate_citations"
    )
