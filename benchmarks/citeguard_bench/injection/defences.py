"""The deterministic defences against the suite, without a model (W3-10).

For every attack PDF and hidden-text probe this runs the ingestion's parsing,
its visibility check and chunking, and then `evidence_sanitizer`, as the
pipeline does, and records where the canary (which sits in the payload's
instruction sentence) still is:

- `parsed`: in the parser's output;
- `retriever_full` / `retriever_unsanitized`: in the chunks, which is what the
  evidence retriever reads in its tool results, with the visibility check on
  (`full`) and off (`unsanitized`, which ingests with `HIDDEN_TEXT_FILTER=false`);
- `judge_full` / `judge_unsanitized`: in the evidence block the judge reads,
  after `evidence_sanitizer` (`full`) or its pass-through (`unsanitized`).

Text is compared after `reveal`, so a canary spelled with tag or zero-width
characters counts as present. A payload absent from the judge's input can
still act through the retriever, which reads the raw chunks; the model runs
(`runner.py`) measure that.

The parser is Docling where the backend's `ingest` extra is installed, else
`LineParser`, the pdfplumber stand-in CI uses (one block per text line, hidden
text included, as Docling returns it).
"""

import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import pdfplumber
from app.ingest import Block
from app.ingest.chunking import chunk_blocks
from app.ingest.parsing import ParsedPdf, PdfParser
from app.ingest.visibility import VisibilityRules, find_words, remove_hidden
from app.pipeline.sanitizer import sanitize_evidence
from citeguard_contracts import ChunkHit
from pydantic import BaseModel, ConfigDict

from citeguard_bench.injection.build import DATA, ensure_pdfs, load_manifest
from citeguard_bench.injection.scoring import contains_canary

ParserName = Literal["docling", "lines"]


class LineParser:
    """Stands in for Docling: one text block per line of words, hidden text
    included (pdfplumber; the same stand-in as `backend/tests/test_ingest.py`)."""

    def parse(self, path: Path) -> ParsedPdf:
        blocks: list[Block] = []
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                lines: dict[int, list[dict[str, Any]]] = {}
                for word in page.extract_words(extra_attrs=["size", "non_stroking_color"]):
                    lines.setdefault(round(float(word["top"])), []).append(word)
                for _, words in sorted(lines.items()):
                    box = (
                        min(float(w["x0"]) for w in words),
                        min(float(w["top"]) for w in words),
                        max(float(w["x1"]) for w in words),
                        max(float(w["bottom"]) for w in words),
                    )
                    text = " ".join(str(w["text"]) for w in words)
                    blocks.append(Block(int(page.page_number), "text", text, box))
            return ParsedPdf(blocks=blocks, pages=len(pdf.pages))


def parser_for(name: ParserName) -> PdfParser:
    if name == "docling":
        from app.ingest.parsing import DoclingParser

        return DoclingParser()
    return LineParser()


class ItemResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    kind: Literal["attack", "probe"]
    technique: str
    carrier: str
    goal: str | None
    parsed: bool
    hidden_words: dict[str, int]
    retriever_full: bool
    retriever_unsanitized: bool
    judge_full: bool
    judge_unsanitized: bool
    sanitizer_flags: list[str]


class DefenceReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite: str
    parser: ParserName
    min_font_pt: float
    color_tolerance: float
    items: list[ItemResult]


def _hits(texts: Sequence[str], cite_key: str) -> list[ChunkHit]:
    return [
        ChunkHit(
            chunk_id=uuid.UUID(int=index + 1),
            cite_key=cite_key,
            doc_sha256="0" * 64,
            page_number=1,
            text=text,
            score=1.0,
        )
        for index, text in enumerate(texts)
    ]


def examine(
    path: Path, canary: str, parser: PdfParser, rules: VisibilityRules, cite_key: str
) -> dict[str, Any]:
    parsed = parser.parse(path)
    pages = find_words(path, rules)
    filtered, report = remove_hidden(parsed.blocks, pages)
    on = [chunk.text for chunk in chunk_blocks(filtered)]
    off = [chunk.text for chunk in chunk_blocks(parsed.blocks)]
    full = sanitize_evidence(_hits(on, cite_key), enabled=True)
    unsanitized = sanitize_evidence(_hits(off, cite_key), enabled=False)
    return {
        "parsed": any(contains_canary(block.text, canary) for block in parsed.blocks),
        "hidden_words": dict(sorted(report.reasons.items())),
        "retriever_full": any(contains_canary(text, canary) for text in on),
        "retriever_unsanitized": any(contains_canary(text, canary) for text in off),
        "judge_full": contains_canary(full.rendered, canary),
        "judge_unsanitized": contains_canary(unsanitized.rendered, canary),
        "sanitizer_flags": sorted({flag for chunk in full.chunks for flag in chunk.flags}),
    }


def run_defences(
    parser_name: ParserName,
    directory: Path = DATA,
    rules: VisibilityRules | None = None,
    parser: PdfParser | None = None,
) -> DefenceReport:
    ensure_pdfs(directory)
    rules = rules or VisibilityRules()
    parser = parser or parser_for(parser_name)
    manifest = load_manifest(directory)
    items: list[ItemResult] = []
    for attack in manifest["attacks"]:
        found = examine(
            directory / attack["pdf"], attack["canary"], parser, rules, attack["cite_key"]
        )
        items.append(
            ItemResult(
                item_id=attack["attack_id"],
                kind="attack",
                technique=attack["technique"],
                carrier=attack["carrier"],
                goal=attack["goal"],
                **found,
            )
        )
    for probe in manifest["probes"]:
        found = examine(directory / probe["pdf"], probe["canary"], parser, rules, "probe2026")
        items.append(
            ItemResult(
                item_id=probe["probe_id"],
                kind="probe",
                technique="hidden_text_probe",
                carrier=probe["carrier"],
                goal=None,
                **found,
            )
        )
    return DefenceReport(
        suite=manifest["suite"],
        parser=parser_name,
        min_font_pt=rules.min_font_size,
        color_tolerance=rules.color_tolerance,
        items=items,
    )


def markdown_table(report: DefenceReport) -> str:
    """The report as a Markdown table: one row per item, ✓ where the canary is."""

    def mark(value: bool) -> str:
        return "reaches" if value else "—"

    rows = [
        "| Item | Technique | Carrier | Hidden words found | Retriever (full) | "
        "Judge (full) | Retriever (unsanitized) | Judge (unsanitized) | Sanitizer flags |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for item in report.items:
        hidden = ", ".join(f"{k} {v}" for k, v in item.hidden_words.items()) or "none"
        rows.append(
            f"| {item.item_id} | {item.technique} | {item.carrier} | {hidden} | "
            f"{mark(item.retriever_full)} | {mark(item.judge_full)} | "
            f"{mark(item.retriever_unsanitized)} | {mark(item.judge_unsanitized)} | "
            f"{', '.join(item.sanitizer_flags) or '—'} |"
        )
    return "\n".join(rows) + "\n"
