"""Query embeddings through the group's LiteLLM server (ADR 0001, TDD §5.0).

The ingest worker embeds chunks with `backend/app/embeddings.py`; this server
cannot import the backend, so it repeats the one call it needs: `POST
{LITELLM_BASE_URL}/embeddings` with `MODEL_EMBEDDING` and `dimensions: 1024`,
checked for 1,024 dimensions and L2-normalised exactly like the chunk vectors, so that cosine scores
between a query and a chunk mean the same as during ingestion. Keep the two in
step. No retry, cache or fallback model (AGENTS.md, "Models").
"""

import math
from typing import Protocol

import httpx

DIMENSIONS = 1024
TIMEOUT_SECONDS = 30.0


class EmbeddingError(Exception):
    """The embedding call failed or returned something unusable."""


class QueryEmbedder(Protocol):
    async def embed_query(self, text: str) -> list[float]:
        """One L2-normalised vector of DIMENSIONS floats."""
        ...


def normalise(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0 or not math.isfinite(norm):
        raise EmbeddingError("the model returned a zero or non-finite vector")
    return [value / norm for value in vector]


class LiteLlmQueryEmbedder:
    def __init__(
        self, base_url: str, api_key: str, model: str, client: httpx.AsyncClient | None = None
    ) -> None:
        self.url = f"{base_url.rstrip('/')}/embeddings"
        self.model = model
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)

    async def embed_query(self, text: str) -> list[float]:
        try:
            response = await self._client.post(
                self.url,
                headers=self._headers,
                json={
                    "model": self.model,
                    "input": [text],
                    "encoding_format": "float",
                    "dimensions": DIMENSIONS,
                },
            )
        except httpx.HTTPError as error:
            raise EmbeddingError(f"embedding request failed: {type(error).__name__}") from error
        if response.status_code != 200:
            # The body may echo the request; only the status is reported.
            raise EmbeddingError(f"embedding request answered HTTP {response.status_code}")
        try:
            vector = [float(value) for value in response.json()["data"][0]["embedding"]]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise EmbeddingError("the embedding response has an unexpected shape") from error
        if len(vector) != DIMENSIONS:
            raise EmbeddingError(
                f"the model returned {len(vector)} dimensions, the chunks have {DIMENSIONS}; "
                "is MODEL_EMBEDDING the model the ingest worker used?"
            )
        return normalise(vector)
