"""Text embeddings through the group's LiteLLM server (ADR 0001, TDD §5).

The server speaks the OpenAI embeddings API: `POST {LITELLM_BASE_URL}/embeddings`
with `{"model": MODEL_EMBEDDING, "input": [...], "dimensions": 1024}`. The model
is configuration, never named in code. `dimensions` asks a model with a larger
native output (Cohere's embed-5 models answer 2,048 without it) for the
schema's size; every vector is still checked for the schema's 1,024 dimensions
and L2-normalised, so cosine distance and inner product agree.

There is no retry, response cache or fallback model here (AGENTS.md, "Models"):
a failed call raises `EmbeddingError`, and the caller's retry policy (the
message's redelivery, for the ingest worker) decides what happens next.
"""

import math
from collections.abc import Sequence
from typing import Protocol

import httpx

from app.db.models import EMBEDDING_DIMENSIONS

BATCH_SIZE = 32
TIMEOUT_SECONDS = 120.0


class EmbeddingError(Exception):
    """The embedding call failed or returned something unusable."""


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One normalised vector per text, in the same order."""
        ...


def normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0 or not math.isfinite(norm):
        raise EmbeddingError("the model returned a zero or non-finite vector")
    return [value / norm for value in vector]


class LiteLlmEmbedder:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        client: httpx.AsyncClient | None = None,
        batch_size: int = BATCH_SIZE,
        dimensions: int = EMBEDDING_DIMENSIONS,
    ) -> None:
        self.url = f"{base_url.rstrip('/')}/embeddings"
        self.model = model
        self.batch_size = batch_size
        self.dimensions = dimensions
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._own_client = client is None
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            vectors.extend(await self._batch(texts[start : start + self.batch_size]))
        return vectors

    async def _batch(self, texts: Sequence[str]) -> list[list[float]]:
        try:
            response = await self._client.post(
                self.url,
                headers=self._headers,
                json={
                    "model": self.model,
                    "input": list(texts),
                    "encoding_format": "float",
                    "dimensions": self.dimensions,
                },
            )
        except httpx.HTTPError as error:
            raise EmbeddingError(f"embedding request failed: {type(error).__name__}") from error
        if response.status_code != 200:
            # The body may echo the request; only the status is reported.
            raise EmbeddingError(f"embedding request answered HTTP {response.status_code}")
        try:
            data = sorted(response.json()["data"], key=lambda item: int(item["index"]))
            vectors = [[float(value) for value in item["embedding"]] for item in data]
        except (ValueError, KeyError, TypeError) as error:
            raise EmbeddingError("the embedding response has an unexpected shape") from error
        if len(vectors) != len(texts):
            raise EmbeddingError(f"{len(vectors)} embeddings returned for {len(texts)} texts")
        for vector in vectors:
            if len(vector) != self.dimensions:
                raise EmbeddingError(
                    f"the model returned {len(vector)} dimensions, the schema has "
                    f"{self.dimensions}; is MODEL_EMBEDDING right?"
                )
        return [normalise(vector) for vector in vectors]

    async def close(self) -> None:
        if self._own_client:
            await self._client.aclose()
