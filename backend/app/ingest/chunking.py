"""Chunking the parsed blocks into `paper_chunks` rows (TDD §5.1).

Rules, in order:

- A chunk never spans two pages, so every chunk has one `page_number` and
  `get_page_window` can return whole pages.
- A heading starts a new chunk; the heading's text is the chunk's first line.
- A table is a chunk of its own (rows split across chunks only when it is longer
  than `MAX_CHARS`), so a row's numbers stay together with the row label.
- Text blocks are joined (with a newline) until the next block would push the
  chunk past `TARGET_CHARS`; a block longer than that is split at sentence ends.
- When a chunk is closed because it is full, its last sentences, up to
  `OVERLAP_CHARS`, open the next chunk, so a quote across the boundary is still
  whole in one chunk.

Chunk text is the source text only: nothing is added (no heading path, no
paper title), because `quote_verifier` checks quotes verbatim against chunks.
The sizes are characters, not tokens; the embedding model accepts 8,192 tokens,
so they are a retrieval-quality setting (TDD §5.1), tuned on the development set.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.ingest import Block

TARGET_CHARS = 1200
MAX_CHARS = 2000
OVERLAP_CHARS = 200

# A sentence ends at . ! or ? followed by whitespace and an upper-case letter,
# a digit or an opening bracket; "e.g. the" and "Fig. 3" style breaks are rare
# enough at this chunk size not to matter.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])")


@dataclass(frozen=True)
class Chunk:
    index: int
    page: int
    text: str


def clean(text: str) -> str:
    # PostgreSQL text cannot hold NUL; other control characters are noise.
    text = "".join(ch for ch in text if ch in "\n\t" or ch >= " ")
    return re.sub(r"[ \t]+", " ", text).strip()


def sentences(text: str) -> list[str]:
    """The text split at sentence ends; a sentence longer than MAX_CHARS is
    split at the last space before the limit."""
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(text):
        while len(sentence) > MAX_CHARS:
            cut = sentence.rfind(" ", 0, MAX_CHARS)
            cut = cut if cut > 0 else MAX_CHARS
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    return pieces


def _overlap(parts: Sequence[str]) -> list[str]:
    """The trailing sentences of a full chunk, up to OVERLAP_CHARS."""
    tail: list[str] = []
    size = 0
    for part in reversed(_SENTENCE_END.split(parts[-1]) if parts else []):
        if size + len(part) > OVERLAP_CHARS:
            break
        tail.insert(0, part)
        size += len(part) + 1
    return [" ".join(tail)] if tail else []


class _Builder:
    def __init__(self) -> None:
        self.chunks: list[Chunk] = []
        self.parts: list[str] = []
        self.page = 0
        # True while the open chunk holds only text carried over from the last one.
        self.carried = False

    @property
    def size(self) -> int:
        return sum(len(part) + 1 for part in self.parts)

    def close(self, overlap: bool = False) -> None:
        if self.parts and not self.carried:
            self.chunks.append(Chunk(len(self.chunks), self.page, "\n".join(self.parts)))
        self.parts = _overlap(self.parts) if overlap and not self.carried else []
        self.carried = bool(self.parts)

    def add(self, page: int, text: str, separate: bool = False) -> None:
        if page != self.page or separate:
            self.close()
            self.page = page
        if self.parts and self.size + len(text) > TARGET_CHARS:
            self.close(overlap=True)
        self.parts.append(text)
        self.carried = False


def chunk_blocks(blocks: Iterable[Block]) -> list[Chunk]:
    builder = _Builder()
    for block in blocks:
        text = clean(block.text)
        if not text:
            continue
        if block.kind == "table":
            builder.close()
            builder.page = block.page
            rows = [clean(row) for row in block.text.splitlines() if clean(row)]
            for row in rows:
                if builder.parts and builder.size + len(row) > MAX_CHARS:
                    builder.close()
                builder.parts.append(row)
            builder.close()
            continue
        if block.kind == "heading":
            builder.add(block.page, text, separate=True)
            continue
        pieces = [text] if len(text) <= TARGET_CHARS else sentences(text)
        for piece in pieces:
            builder.add(block.page, piece)
    builder.close()
    return builder.chunks
