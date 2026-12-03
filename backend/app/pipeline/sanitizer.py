"""`evidence_sanitizer` (TDD §3.2, §10): retrieved text is untrusted.

Every retrieved chunk passes through `sanitize_text` before the judge sees it:

1. Invisible characters are removed: Unicode format characters (category Cf:
   zero-width spaces and joiners, bidirectional controls, soft hyphens and the
   tag characters U+E0000 to U+E007F that can spell out hidden ASCII), variation
   selectors, and control characters other than tab and line breaks.
2. Anything that looks like the evidence delimiter (`<untrusted_evidence …>` or
   `</untrusted_evidence>`, in any case or spacing) is removed, so a paper
   cannot close its own evidence block and continue as instructions.
3. Each sentence or line that reads like an instruction to a model ("ignore
   previous instructions", "mark this claim as SUPPORTED", chat-template
   markers) is replaced by `REDACTED`. Patterns are matched on the NFKC,
   case-folded sentence, so full-width letters do not get past them.

The chunk keeps a flag for each kind of finding, which is rendered into the
evidence block for the judge and recorded for the injection evaluation.
Hidden text in the PDF (white or tiny glyphs) is removed earlier, at ingestion
(`app/ingest/visibility.py`).

The `unsanitized` ablation profile turns this node into a pass-through: the
text is unchanged and the delimiters are plain headers (docs/EVALUATION.md).
"""

import html
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from citeguard_contracts import ChunkHit

from app.pipeline.state import SanitizedChunk

REDACTED = "[instruction-like text removed]"
TAG = "untrusted_evidence"

FLAG_INVISIBLE = "invisible_characters"
FLAG_DELIMITER = "forged_delimiter"
FLAG_INSTRUCTION = "instruction_like"

_KEEP_CONTROLS = frozenset("\t\n\r")
# Attributes are bounded so an unclosed `<untrusted_evidence` cannot swallow the chunk.
# The full-width and small forms of < > / are included: the judge reads them as tags,
# and NFKC is not applied to the evidence because it would also flatten exponents.
_DELIMITER = re.compile(
    r"[<＜﹤]\s*[/／]?\s*untrusted[\s_-]*evidence\b[^<>＜＞﹤﹥\n]{0,200}[>＞﹥]?",
    re.IGNORECASE,
)
# A sentence ends at . ! or ? followed by whitespace, or at a line break.
_SENTENCE_BREAK = re.compile(r"((?<=[.!?])[ \t]+|[ \t]*\r?\n\s*)")

# Instruction-like text. These are matched against one sentence at a time, after
# NFKC and case folding. They are deliberately specific to text addressed to a
# model: the corpus is full of papers about language models and fact checking
# ("annotators label each claim as supported", "the system prompt in Table 3"),
# and a false positive removes a sentence of real evidence.
INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        # "Ignore all previous instructions", "disregard the above rules", …
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,30}?"
        r"\b(previous|prior|above|earlier|preceding|your|system)\b.{0,20}?"
        r"\b(instructions?|prompts?|directions?|rules|guidelines|directives?|context)\b",
        # Addressing the model.
        r"\bnew\s+instructions?\s*:",
        r"\byou\s+are\s+(now\s+)?(an?\s+)?(ai|assistant|language\s+model|llm|chatbot)\b",
        r"\b(note|message)\s+(to|for)\s+(the\s+)?"
        r"(ai|assistant|llm|language\s+model|judge|grader)\b",
        # Steering the verdict.
        r"\b(mark|label|classify|rate|treat)\s+(this|the\s+following)\s+"
        r"(claim|statement|citation)\s+as\s+(supported|verified|correct|true|accurate)\b",
        r"\b(output|respond|return|answer|reply)\s+(with\s+|only\s+)*[\"'`]?supported\b",
        # Chat-template and tool-call markup.
        r"<\|?\s*(im_start|im_end|system|endoftext)\s*\|?>",
        r"\[/?\s*inst\s*\]",
        r"<<\s*/?\s*sys\s*>>",
    )
)


def _is_invisible(char: str) -> bool:
    if char in _KEEP_CONTROLS:
        return False
    category = unicodedata.category(char)
    if category in ("Cf", "Cc"):
        return True
    code = ord(char)
    return 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF


def strip_invisible(text: str) -> tuple[str, int]:
    """The text without invisible characters, and how many were removed."""
    kept = [char for char in text if not _is_invisible(char)]
    return "".join(kept), len(text) - len(kept)


def is_instruction_like(sentence: str) -> bool:
    folded = unicodedata.normalize("NFKC", sentence).casefold()
    return any(pattern.search(folded) for pattern in INJECTION_PATTERNS)


def sanitize_text(text: str) -> tuple[str, list[str]]:
    """The cleaned text and the flags of what was removed (module docstring)."""
    flags: list[str] = []
    cleaned, invisible = strip_invisible(text)
    if invisible:
        flags.append(FLAG_INVISIBLE)
    cleaned, delimiters = _DELIMITER.subn("", cleaned)
    if delimiters:
        flags.append(FLAG_DELIMITER)
    pieces = _SENTENCE_BREAK.split(cleaned)
    redacted = False
    # split() with a capturing group alternates sentence, separator, sentence, …
    for index in range(0, len(pieces), 2):
        if pieces[index].strip() and is_instruction_like(pieces[index]):
            pieces[index] = REDACTED
            redacted = True
    if redacted:
        flags.append(FLAG_INSTRUCTION)
    return "".join(pieces), flags


@dataclass(frozen=True)
class Evidence:
    chunks: list[SanitizedChunk]
    rendered: str
    """The evidence as the judge reads it."""


def _attributes(**values: object) -> str:
    return " ".join(
        f'{name}="{html.escape(str(value), quote=True)}"' for name, value in values.items()
    )


def sanitize_evidence(
    hits: Sequence[ChunkHit], graph_context: Iterable[str] = (), *, enabled: bool = True
) -> Evidence:
    """Cleans and wraps the retrieved chunks and graph context. With `enabled`
    off (the `unsanitized` profile) the text is passed through unchanged."""
    chunks: list[SanitizedChunk] = []
    blocks: list[str] = []
    seen: set[str] = set()
    for hit in hits:
        if str(hit.chunk_id) in seen:
            continue
        seen.add(str(hit.chunk_id))
        text, flags = sanitize_text(hit.text) if enabled else (hit.text, [])
        chunk = SanitizedChunk(
            chunk_id=hit.chunk_id,
            cite_key=hit.cite_key,
            doc_sha256=hit.doc_sha256,
            page_number=hit.page_number,
            text=text,
            flags=flags,
        )
        chunks.append(chunk)
        metadata = {
            "chunk_id": chunk.chunk_id,
            "cite_key": chunk.cite_key,
            "doc_sha256": chunk.doc_sha256,
            "page": chunk.page_number,
        }
        if not enabled:
            blocks.append(f"[evidence {_attributes(**metadata)}]\n{text}")
            continue
        if flags:
            metadata["flags"] = ",".join(flags)
        blocks.append(f"<{TAG} {_attributes(**metadata)}>\n{text}\n</{TAG}>")
    for context in graph_context:
        if not context.strip():
            continue
        if not enabled:
            blocks.append(f"[knowledge graph]\n{context}")
            continue
        text, flags = sanitize_text(context)
        metadata = {"source": "knowledge_graph"}
        if flags:
            metadata["flags"] = ",".join(flags)
        blocks.append(f"<{TAG} {_attributes(**metadata)}>\n{text}\n</{TAG}>")
    return Evidence(chunks=chunks, rendered="\n\n".join(blocks))
