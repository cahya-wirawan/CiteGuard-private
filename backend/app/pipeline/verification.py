"""The checks of `quote_verifier` (TDD §3.1, §3.3), without the workflow around them.

`verify_verdict` takes whatever the judge returned and either accepts it as a
grounded `ClaimVerificationVerdict` or says what was wrong, which the node turns
into a retry or, once the retries are spent, an `UNGROUNDED` result.

What it trusts and what it does not:

* `claim_id` and `cite_key` are taken from the task, never from the judge.
* The quote must occur in the text of a retrieved chunk after `normalize_quote`,
  the normalisation the evaluator uses. It is looked up in the chunk that
  `evidence_ref` names first and then in the other retrieved chunks.
* `evidence_ref` is rebuilt from the chunk the quote was found in, so its page,
  paper and hash are those of the database row, not what the judge wrote.
* A `NOT_FOUND` verdict needs no quote. If it carries one that cannot be found,
  the quote and reference are dropped instead of asking the judge again.

Output that is not a valid verdict (no JSON, a missing field, a supported
verdict without a quote) is a schema failure. It counts against the same retry
budget as a quote that cannot be found (TDD §3.3). JSON text is parsed
leniently, because under the `free-json` profile the judge has no output schema.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from citeguard_contracts import ClaimVerificationVerdict, EntailmentStatus, quote_occurs_in
from google.genai import types
from pydantic import BaseModel, ValidationError

from app.pipeline.state import ClaimTask, SanitizedChunk

_CODE_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)

QUOTE_NOT_FOUND = (
    "exact_source_quote does not occur verbatim in the retrieved evidence; copy the "
    "quote character for character from one <untrusted_evidence> block"
)


@dataclass(frozen=True)
class Check:
    verdict: ClaimVerificationVerdict | None = None
    problem: str | None = None
    schema_failure: bool = False


def _as_dict(output: Any) -> dict[str, Any]:
    if isinstance(output, types.Content):
        # An agent without an output schema (`free-json`) hands on its message.
        output = "".join(part.text for part in output.parts or [] if part.text and not part.thought)
    elif isinstance(output, BaseModel):
        output = output.model_dump(mode="json")
    if isinstance(output, str):
        text = _CODE_FENCE.sub("", output).strip()
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end < start:
            raise ValueError("the answer contains no JSON object")
        output = json.loads(text[start : end + 1])
    if not isinstance(output, dict):
        raise ValueError(f"the answer is a {type(output).__name__}, not a JSON object")
    return dict(output)


def _reference(chunk: SanitizedChunk) -> dict[str, Any]:
    return {
        "doc_sha256": chunk.doc_sha256,
        "cite_key": chunk.cite_key,
        "page_number": chunk.page_number,
        "chunk_id": str(chunk.chunk_id),
    }


def _find(
    quote: str, chunks: Sequence[SanitizedChunk], preferred: str | None
) -> SanitizedChunk | None:
    ordered = sorted(chunks, key=lambda chunk: str(chunk.chunk_id) != preferred)
    return next((chunk for chunk in ordered if quote_occurs_in(quote, chunk.text)), None)


def verify_verdict(output: Any, task: ClaimTask, chunks: Sequence[SanitizedChunk]) -> Check:
    try:
        data = _as_dict(output)
    except (ValueError, json.JSONDecodeError) as error:
        return Check(problem=f"the answer is not a verdict: {error}", schema_failure=True)

    data["claim_id"] = str(task.claim_id)
    data["cite_key"] = task.cite_key
    reference = data.get("evidence_ref")
    preferred = str(reference.get("chunk_id")) if isinstance(reference, dict) else None
    quote = data.get("exact_source_quote")
    if isinstance(quote, str) and quote.strip():
        chunk = _find(quote, chunks, preferred)
        if chunk is not None:
            data["evidence_ref"] = _reference(chunk)
        elif data.get("status") == EntailmentStatus.NOT_FOUND:
            data["exact_source_quote"] = None
            data["evidence_ref"] = None
        else:
            # Validate first, so a verdict that is also malformed reports that.
            try:
                ClaimVerificationVerdict.model_validate(data)
            except ValidationError as error:
                return Check(problem=_describe(error), schema_failure=True)
            return Check(problem=QUOTE_NOT_FOUND)
    else:
        # No quote, no grounding: a reference without a quote is dropped.
        data["exact_source_quote"] = None
        if data.get("status") == EntailmentStatus.NOT_FOUND:
            data["evidence_ref"] = None

    try:
        verdict = ClaimVerificationVerdict.model_validate(data)
    except ValidationError as error:
        return Check(problem=_describe(error), schema_failure=True)
    return Check(verdict=verdict)


def validate_verdict(output: Any, task: ClaimTask) -> Check:
    """The answer as a verdict for `task`, checked against the schema and the
    grounding rule only: the quote is not looked up in any evidence. This is
    the `mono` profile's check (app.pipeline.mono), which has no `quote_verifier`."""
    try:
        data = _as_dict(output)
    except (ValueError, json.JSONDecodeError) as error:
        return Check(problem=f"the answer is not a verdict: {error}", schema_failure=True)
    data["claim_id"] = str(task.claim_id)
    data["cite_key"] = task.cite_key
    quote = data.get("exact_source_quote")
    if not (isinstance(quote, str) and quote.strip()):
        data["exact_source_quote"] = None
    if data.get("status") == EntailmentStatus.NOT_FOUND:
        data["exact_source_quote"] = None
        data["evidence_ref"] = None
    try:
        return Check(verdict=ClaimVerificationVerdict.model_validate(data))
    except ValidationError as error:
        return Check(problem=_describe(error), schema_failure=True)


def _describe(error: ValidationError) -> str:
    problems = []
    for item in error.errors()[:5]:
        location = ".".join(str(part) for part in item["loc"]) or "verdict"
        problems.append(f"{location}: {item['msg']}")
    return "the verdict is invalid: " + "; ".join(problems)


def ungrounded_verdict(task: ClaimTask) -> ClaimVerificationVerdict:
    """The verdict reported once the retries are spent (TDD §3.1): `NOT_FOUND`
    with confidence 0, for manual review."""
    return ClaimVerificationVerdict(
        claim_id=str(task.claim_id),
        cite_key=task.cite_key,
        status=EntailmentStatus.NOT_FOUND,
        reasoning="The judge's quote could not be found in the retrieved evidence after "
        "the allowed retries; the claim needs manual review.",
        confidence=0.0,
    )
