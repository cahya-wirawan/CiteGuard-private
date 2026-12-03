"""The visibility check: text a reader of the PDF cannot see (ADR 0003, TDD §10.1).

A PDF can carry text that a viewer never shows but a text extractor returns: in
white on a white page, in a font a fraction of a point high, or placed outside
the page. Such text is a classic prompt-injection carrier, so it is removed from
the parsed document before chunking.

`find_words` reads every word with pdfplumber and marks the hidden ones by three
rules, whose thresholds are configuration (`VisibilityRules`):

- **tiny**: the font size is below `min_font_size` points (zero-size text included);
- **background**: the fill colour is within `color_tolerance` of the background,
  which is the colour of the last filled rectangle or curve (by bounding box)
  under the word, else white;
- **off_page**: the word's centre lies outside the page's visible area.

`remove_hidden` then takes the hidden words out of the parser's blocks. A block
that contains only hidden words is dropped. From a block that mixes visible and
hidden words, each run of consecutive hidden words is cut out of the text where
it occurs; when the run's text occurs several times, the occurrence with the same
index as in the PDF is cut. A run of two or more hidden words that lies in no
block is searched for in every block on its page, in case the parser placed it
elsewhere.

Not detected here (ADR 0003, W3-10): text in the invisible render mode, zero
opacity, text covered by an image or a vector shape, and text over a dark image.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import pdfplumber

from app.ingest import Block, Box

logger = logging.getLogger(__name__)

HiddenReason = Literal["tiny", "background", "off_page"]
Rgb = tuple[float, float, float]

WHITE: Rgb = (1.0, 1.0, 1.0)
# How far (in points) a word's centre may lie outside a block's box and still
# count as part of the block. Zero-size text has a zero-area box.
BOX_TOLERANCE = 1.0
# An orphan run (in no block) is only searched for when it has this many words,
# so that a single common word is never cut from unrelated text.
MIN_ORPHAN_WORDS = 2


@dataclass(frozen=True)
class VisibilityRules:
    min_font_size: float = 2.0
    color_tolerance: float = 0.1


@dataclass(frozen=True)
class Word:
    text: str
    box: Box
    hidden: HiddenReason | None = None

    @property
    def centre(self) -> tuple[float, float]:
        left, top, right, bottom = self.box
        return (left + right) / 2, (top + bottom) / 2


@dataclass(frozen=True)
class PageWords:
    page: int
    words: tuple[Word, ...]

    @property
    def hidden(self) -> tuple[Word, ...]:
        return tuple(word for word in self.words if word.hidden)


@dataclass
class FilterReport:
    hidden_words: int = 0
    dropped_blocks: int = 0
    cut_runs: int = 0
    unmatched_runs: int = 0
    reasons: dict[str, int] = field(default_factory=dict)


def to_rgb(color: Any) -> Rgb | None:
    """A pdfplumber colour (grey, RGB or CMYK components in 0..1) as RGB, or None
    for a pattern or an unknown colour space."""
    if not isinstance(color, (tuple, list)) or not all(
        isinstance(value, (int, float)) for value in color
    ):
        return None
    values = [float(value) for value in color]
    if len(values) == 1:
        return values[0], values[0], values[0]
    if len(values) == 3:
        return values[0], values[1], values[2]
    if len(values) == 4:
        cyan, magenta, yellow, black = values
        return (
            (1 - cyan) * (1 - black),
            (1 - magenta) * (1 - black),
            (1 - yellow) * (1 - black),
        )
    return None


def _inside(point: tuple[float, float], box: Box, tolerance: float = 0.0) -> bool:
    x, y = point
    left, top, right, bottom = box
    return left - tolerance <= x <= right + tolerance and top - tolerance <= y <= bottom + tolerance


def _background(point: tuple[float, float], fills: Sequence[tuple[Box, Rgb]]) -> Rgb:
    # pdfplumber lists rectangles in drawing order, so the last one wins.
    for box, color in reversed(fills):
        if _inside(point, box):
            return color
    return WHITE


def _reason(
    word: dict[str, Any],
    page_box: Box,
    fills: Sequence[tuple[Box, Rgb]],
    rules: VisibilityRules,
) -> HiddenReason | None:
    box: Box = (float(word["x0"]), float(word["top"]), float(word["x1"]), float(word["bottom"]))
    centre = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    if not _inside(centre, page_box):
        return "off_page"
    if float(word["size"]) < rules.min_font_size:
        return "tiny"
    color = to_rgb(word.get("non_stroking_color"))
    if color is None:
        return None

    def matches(other: Rgb) -> bool:
        return max(abs(a - b) for a, b in zip(color, other, strict=True)) <= rules.color_tolerance

    # Most words match no fill colour at all; only the others need the search.
    if (matches(WHITE) or any(matches(fill) for _, fill in fills)) and matches(
        _background(centre, fills)
    ):
        return "background"
    return None


def find_words(path: Path, rules: VisibilityRules) -> list[PageWords]:
    """Every word of the PDF with its position and, if hidden, the reason. Blocks."""
    pages: list[PageWords] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            page_box: Box = tuple(float(value) for value in page.bbox)  # type: ignore[assignment]
            fills: list[tuple[Box, Rgb]] = []
            # Filled shapes a word may sit on: rectangles (table headers, boxes)
            # and curves (rounded boxes in figures), each by its bounding box.
            for shape in [*page.rects, *page.curves]:
                color = to_rgb(shape.get("non_stroking_color"))
                if shape.get("fill") and color is not None:
                    box = (
                        float(shape["x0"]),
                        float(shape["top"]),
                        float(shape["x1"]),
                        float(shape["bottom"]),
                    )
                    fills.append((box, color))
            # Words split where the size or colour changes, so each word has one of each.
            raw = page.extract_words(extra_attrs=["size", "non_stroking_color"])
            words = tuple(
                Word(
                    text=str(word["text"]),
                    box=(
                        float(word["x0"]),
                        float(word["top"]),
                        float(word["x1"]),
                        float(word["bottom"]),
                    ),
                    hidden=_reason(word, page_box, fills, rules),
                )
                for word in raw
            )
            pages.append(PageWords(page=int(page.page_number), words=words))
            page.close()  # frees the page's parsed objects; a long paper adds up
    return pages


def _runs(words: Sequence[Word]) -> list[tuple[int, int]]:
    """(start, end) index ranges of consecutive hidden words."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for index, word in enumerate(words):
        if word.hidden and start is None:
            start = index
        elif not word.hidden and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, len(words)))
    return runs


def _pattern(words: Sequence[Word]) -> re.Pattern[str]:
    # Parsers differ in the whitespace they put between words, and may drop it.
    return re.compile(r"\s*".join(re.escape(word.text) for word in words))


def _occurrence(words: Sequence[Word], start: int, end: int) -> int:
    """How often the run's word sequence occurs before position `start`."""
    run = [word.text for word in words[start:end]]
    texts = [word.text for word in words]
    return sum(1 for i in range(start) if texts[i : i + len(run)] == run)


def _cut(text: str, spans: Sequence[tuple[int, int]]) -> str:
    """The text without the spans; only the whitespace at each cut is tidied."""
    result = ""
    position = 0
    for start, end in sorted(set(spans)):
        if start < position:  # overlaps a span already cut
            continue
        result = _join(result, text[position:start])
        position = end
    return _join(result, text[position:]).strip()


def _join(left: str, right: str) -> str:
    if not left:
        return right
    if not right:
        return left
    left, right = left.rstrip(" \t"), right.lstrip(" \t")
    if not right or right[0] in ".,;:)" or not left or left[-1] in "\n(":
        return left + right
    return f"{left} {right}"


def remove_hidden(
    blocks: Sequence[Block], pages: Sequence[PageWords]
) -> tuple[list[Block], FilterReport]:
    report = FilterReport()
    by_page = {page.page: page for page in pages}
    for page in pages:
        for word in page.hidden:
            report.hidden_words += 1
            reason = word.hidden or ""
            report.reasons[reason] = report.reasons.get(reason, 0) + 1

    result: list[Block | None] = list(blocks)
    covered: dict[int, set[Word]] = {}
    for position, block in enumerate(blocks):
        words = by_page.get(block.page)
        if words is None or not words.hidden:
            continue
        inside = [w for w in words.words if _inside(w.centre, block.box, BOX_TOLERANCE)]
        if not any(word.hidden for word in inside):
            continue
        seen = covered.setdefault(block.page, set())
        if all(word.hidden for word in inside):
            seen.update(inside)
            result[position] = None
            report.dropped_blocks += 1
            continue
        spans: list[tuple[int, int]] = []
        for start, end in _runs(inside):
            matches = list(_pattern(inside[start:end]).finditer(block.text))
            if not matches:
                # The parser left the run out of this block's text; the orphan
                # pass below looks for it in the other blocks.
                report.unmatched_runs += 1
                continue
            occurrence = min(_occurrence(inside, start, end), len(matches) - 1)
            spans.append(matches[occurrence].span())
            seen.update(inside[start:end])
            report.cut_runs += 1
        if spans:
            text = _cut(block.text, spans)
            result[position] = replace(block, text=text) if text else None
            if not text:
                report.dropped_blocks += 1

    # Hidden runs outside every block's box: look for them on the whole page.
    for page in pages:
        seen = covered.get(page.page, set())
        for start, end in _runs(page.words):
            run = page.words[start:end]
            if all(word in seen for word in run) or end - start < MIN_ORPHAN_WORDS:
                continue
            pattern = _pattern(run)
            for position, candidate in enumerate(result):
                if candidate is None or candidate.page != page.page:
                    continue
                match = pattern.search(candidate.text)
                if match:
                    text = _cut(candidate.text, [match.span()])
                    result[position] = replace(candidate, text=text) if text else None
                    report.cut_runs += 1
                    break
    kept = [block for block in result if block is not None]
    if report.hidden_words:
        logger.info(
            "hidden text: %d words (%s), %d blocks dropped, %d runs cut",
            report.hidden_words,
            ", ".join(f"{k} {v}" for k, v in sorted(report.reasons.items())),
            report.dropped_blocks,
            report.cut_runs,
        )
    return kept, report
