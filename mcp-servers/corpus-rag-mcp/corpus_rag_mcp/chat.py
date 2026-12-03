"""Chat completions through the group's LiteLLM server (ADR 0001).

LightRAG asks `MODEL_FAST` for the keywords of a graph query. This server cannot
import the backend, so it repeats the one call of `backend/app/llm.py`: `POST
{LITELLM_BASE_URL}/chat/completions`. No retry, response cache or fallback model
(AGENTS.md, "Models"); a failed call raises `ChatError`.
"""

from collections.abc import Mapping, Sequence
from typing import Any

import httpx

TIMEOUT_SECONDS = 120.0


class ChatError(Exception):
    """The completion call failed or returned something unusable."""


class LiteLlmChat:
    def __init__(
        self, base_url: str, api_key: str, model: str, client: httpx.AsyncClient | None = None
    ) -> None:
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self.model = model
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)

    async def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        response_format: Mapping[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        body: dict[str, Any] = {"model": self.model, "messages": list(messages)}
        if response_format is not None:
            body["response_format"] = dict(response_format)
        if temperature is not None:
            body["temperature"] = temperature
        try:
            response = await self._client.post(self.url, headers=self._headers, json=body)
        except httpx.HTTPError as error:
            raise ChatError(f"completion request failed: {type(error).__name__}") from error
        if response.status_code != 200:
            # The body may echo the prompt; only the status is reported.
            raise ChatError(f"completion request answered HTTP {response.status_code}")
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ChatError("the completion response has an unexpected shape") from error
        if not isinstance(content, str) or not content:
            raise ChatError("the completion response has no text")
        return content
