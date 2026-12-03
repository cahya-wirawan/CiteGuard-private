"""Paper ingestion (TDD §5, §10.1; ADR 0003), run by the ingest worker.

    PDF ─┬─ parsing (Docling) ──────────┬─ hidden-text removal ─ chunking ─ embeddings
         └─ visibility check (pdfplumber) ┘    ─ paper_chunks (vector and tsvector)

Only `parsing` needs the backend's `ingest` extra; everything else runs with the
default dependencies plus pdfplumber, so it is tested in CI.
"""

from dataclasses import dataclass
from typing import Literal

BlockKind = Literal["heading", "text", "table"]

# (left, top, right, bottom) in PDF points, origin at the top-left corner of the
# page, as pdfplumber reports positions.
Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Block:
    """One element of the parsed document, in reading order: a heading, a
    paragraph (or list item, caption, footnote) or a table, on one page."""

    page: int
    kind: BlockKind
    text: str
    box: Box
