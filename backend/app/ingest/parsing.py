"""Structured extraction with Docling (ADR 0003): text in reading order, page
numbers and tables. Needs the backend's `ingest` extra.

The pipeline runs Docling's layout and table-structure models on the CPU. OCR is
off: the corpus is born-digital (EVALUATION.md, "Corpus"), and a scan without a
text layer yields no blocks, which fails the paper with a clear reason instead of
indexing OCR guesses. The models are baked into the ingest image and found
through `DOCLING_ARTIFACTS_PATH` (TDD §11.2); outside the image Docling downloads
them into the Hugging Face cache on first use.

Running headers, footers and page numbers are Docling "furniture" and are not
returned; pictures are skipped. A table becomes one block whose text has one
line per row and ` | ` between cells, so a number from a cell is in the chunk text.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.ingest import Block, BlockKind

# A paper that takes longer is failed instead of blocking the worker.
DOCUMENT_TIMEOUT_SECONDS = 600.0
CELL_SEPARATOR = " | "
HEADING_LABELS = frozenset({"title", "section_header"})


class UnparseablePdf(Exception):
    """The PDF could not be converted, or only partly (for example, a timeout)."""


@dataclass(frozen=True)
class ParsedPdf:
    blocks: list[Block]
    pages: int


class PdfParser(Protocol):
    def parse(self, path: Path) -> ParsedPdf: ...


def table_text(grid: list[list[Any]]) -> str:
    """One line per row, cells joined by CELL_SEPARATOR. A cell spanning several
    columns appears once per row, not once per column it covers."""
    lines: list[str] = []
    for row in grid:
        cells: list[str] = []
        previous: tuple[int, int] | None = None
        for cell in row:
            origin = (int(cell.start_row_offset_idx), int(cell.start_col_offset_idx))
            if origin == previous:
                continue
            previous = origin
            cells.append(" ".join(str(cell.text).split()))
        if any(cells):
            lines.append(CELL_SEPARATOR.join(cells))
    return "\n".join(lines)


def _segments(text: str, provenance: list[Any]) -> Iterator[tuple[Any, str]]:
    """A paragraph that continues on the next page has one provenance entry per
    page; its character spans split the text by page when they fit it."""
    if len(provenance) > 1:
        spans = [(int(p.charspan[0]), int(p.charspan[1])) for p in provenance]
        if all(0 <= start < end <= len(text) for start, end in spans):
            for prov, (start, end) in zip(provenance, spans, strict=True):
                if text[start:end].strip():
                    yield prov, text[start:end].strip()
            return
    yield provenance[0], text


class DoclingParser:
    def __init__(self) -> None:
        # Imported here so that the module loads without the ingest extra.
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        options = PdfPipelineOptions(
            do_ocr=False,
            do_table_structure=True,
            document_timeout=DOCUMENT_TIMEOUT_SECONDS,
        )
        self._converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
        )
        # Load the models now rather than on the first paper.
        self._converter.initialize_pipeline(InputFormat.PDF)

    def parse(self, path: Path) -> ParsedPdf:
        """Blocks in reading order. Blocks the thread for seconds to minutes."""
        from docling.datamodel.base_models import ConversionStatus
        from docling_core.types.doc.items.table.table import TableItem
        from docling_core.types.doc.items.text import TextItem

        result = self._converter.convert(path, raises_on_error=False)
        if result.status != ConversionStatus.SUCCESS:
            errors = "; ".join(str(error.error_message) for error in result.errors)
            raise UnparseablePdf(
                f"Docling conversion {result.status.value}: {errors or 'no detail'}"
            )
        document = result.document
        heights = {int(number): float(page.size.height) for number, page in document.pages.items()}
        blocks: list[Block] = []
        for item, _level in document.iterate_items():
            kind: BlockKind
            if isinstance(item, TableItem):
                text, kind = table_text(item.data.grid), "table"
            elif isinstance(item, TextItem):
                label = str(item.label.value)
                text, kind = str(item.text), "heading" if label in HEADING_LABELS else "text"
            else:
                continue
            if not item.prov or not text.strip():
                continue
            provenance = [item.prov[0]] if kind == "table" else list(item.prov)
            for prov, segment in _segments(text, provenance):
                page = int(prov.page_no)
                box = prov.bbox.to_top_left_origin(heights[page])
                blocks.append(
                    Block(
                        page=page,
                        kind=kind,
                        text=segment,
                        box=(float(box.l), float(box.t), float(box.r), float(box.b)),
                    )
                )
        return ParsedPdf(blocks=blocks, pages=len(heights))
