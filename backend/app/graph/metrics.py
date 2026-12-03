"""Reported results from a paper's chunks, for the typed graph (TDD §5.2).

`MODEL_FAST` reads each chunk that may hold a result and answers in a strict JSON
schema (constrained decoding, not prompt-instructed JSON). Every record is then
checked against the chunk: a value that is not written in the chunk is dropped, so
a `MetricResult` node never holds a number the paper does not contain.
"""

import asyncio
import hashlib
import json
import logging
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from app.llm import LiteLlmChat

if TYPE_CHECKING:
    # Only for its type: lightrag_index imports numpy, which the API image (no
    # `graph` extra) lacks, and the API imports name_key from here.
    from app.graph.lightrag_index import ChatModel

logger = logging.getLogger(__name__)

PROMPT = files("app.graph").joinpath("prompts/metric_extraction.md").read_text("utf-8")
PROMPT_SHA256 = hashlib.sha256(PROMPT.encode("utf-8")).hexdigest()

# A chunk is sent to the model only if it may report a result: a decimal number,
# a percentage, or a table row with a number in it.
RESULT_HINT = re.compile(r"\d\.\d|\d\s?%|\|[^|\n]*\d")
CONCURRENCY = 4
NAME_MAX = 200


# Strict structured outputs: every field required, no extra keys, and only the
# keywords OpenAI's strict mode accepts (no maxLength: lengths are checked in ground()).
class ExtractedResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str
    role: Literal["proposes", "evaluates"]
    dataset: str
    dataset_version: str | None
    metric: str
    value: str
    unit: str | None
    split: str | None


class MetricExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    results: list[ExtractedResult]


RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "metric_extraction",
        "strict": True,
        "schema": MetricExtraction.model_json_schema(),
    },
}


@dataclass(frozen=True)
class MetricFact:
    """One reported result, grounded in the chunk it came from."""

    chunk_index: int
    method: str
    role: Literal["proposes", "evaluates"]
    dataset: str
    dataset_version: str | None
    metric: str
    value: float
    value_text: str
    unit: str | None
    split: str | None


def name_key(text: str) -> str:
    """The matching key of a method, dataset, metric or split name."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.sub(r"[^\w.+]+", " ", folded).split())


def may_report_results(text: str) -> bool:
    return RESULT_HINT.search(text) is not None


def value_in_text(value: str, text: str) -> bool:
    """The number is written in the text, not as part of a longer number."""
    return re.search(rf"(?<![\d.]){re.escape(value)}(?!\.?\d)", text) is not None


def _clean(text: str | None) -> str | None:
    if text is None:
        return None
    cleaned = " ".join(text.split())
    return cleaned if 0 < len(cleaned) <= NAME_MAX else None


def ground(chunk_index: int, chunk_text: str, result: ExtractedResult) -> MetricFact | None:
    value_text = result.value.strip()
    method, dataset, metric = _clean(result.method), _clean(result.dataset), _clean(result.metric)
    if not (method and dataset and metric):
        return None
    if not re.fullmatch(r"\d+(\.\d+)?", value_text) or not value_in_text(value_text, chunk_text):
        return None
    return MetricFact(
        chunk_index=chunk_index,
        method=method,
        role=result.role,
        dataset=dataset,
        dataset_version=_clean(result.dataset_version),
        metric=metric,
        value=float(value_text),
        value_text=value_text,
        unit=_clean(result.unit),
        split=_clean(result.split),
    )


class MetricExtractor:
    def __init__(self, chat: "ChatModel | LiteLlmChat", concurrency: int = CONCURRENCY) -> None:
        self._chat = chat
        self._limit = asyncio.Semaphore(concurrency)

    async def _chunk(self, index: int, text: str, title: str | None) -> list[MetricFact]:
        header = f"Paper: {title}\n\n" if title else ""
        messages = [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": f"{header}Passage:\n<passage>\n{text}\n</passage>"},
        ]
        async with self._limit:
            answer = await self._chat.complete(messages, response_format=RESPONSE_FORMAT)
        try:
            extraction = MetricExtraction.model_validate(json.loads(answer))
        except (ValueError, ValidationError):
            # The schema is enforced by the server; an answer outside it is a
            # model failure on this chunk, not a reason to fail the paper.
            logger.warning("chunk %d: the metric extraction does not match the schema", index)
            return []
        facts = [ground(index, text, result) for result in extraction.results]
        dropped = facts.count(None)
        if dropped:
            logger.info("chunk %d: dropped %d results not grounded in the text", index, dropped)
        return [fact for fact in facts if fact is not None]

    async def extract(
        self, chunks: Sequence[tuple[int, str]], title: str | None = None
    ) -> list[MetricFact]:
        """Results from the chunks given as (chunk_index, text), in chunk order."""
        candidates = [(index, text) for index, text in chunks if may_report_results(text)]
        per_chunk = await asyncio.gather(
            *(self._chunk(index, text, title) for index, text in candidates)
        )
        return [fact for facts in per_chunk for fact in facts]
