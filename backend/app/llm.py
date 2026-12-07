"""Chat completions through the group's LiteLLM server (ADR 0001).

The server speaks the OpenAI chat completions API: `POST {LITELLM_BASE_URL}/chat/completions`.
The model is configuration (`MODEL_FAST` for the ingest worker), never named in code.

There is no response cache or fallback model here (AGENTS.md, "Models"). A call that
fails transiently is sent again, unchanged, to the same model: a timeout or a refused
connection, HTTP 408, 429 or 5xx (524 is Cloudflare's timeout in front of the server),
or an answer without text. A paper's graph takes a few hundred calls, and without this
one of them failing restarted the whole graph through the worker's redelivery
(TDD §5.0, step 6). Retries stop after `RETRY_DELAYS` or once `RETRY_WINDOW_SECONDS`
have passed since the first attempt, so that a call stays inside LightRAG's own limit
(twice its LLM timeout of 240 s). Any other failure raises `ChatError` at once.
"""

import asyncio
import logging
import random
import time
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 300.0
# The pauses before the second, third and fourth attempt of a call, each varied by up
# to a quarter so that concurrent calls that failed together do not return together.
RETRY_DELAYS: tuple[float, ...] = (2.0, 8.0, 30.0)
# No new attempt starts later than this after the first one.
RETRY_WINDOW_SECONDS = 150.0
# The longest pause a 429's Retry-After may ask for.
MAX_RETRY_AFTER_SECONDS = 60.0


class ChatError(Exception):
    """The completion call failed or returned something unusable."""


class _Transient(ChatError):
    """A failure worth sending the same request again for."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _is_transient(status: int) -> bool:
    return status in (408, 429) or status >= 500


def _retry_after(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers.get("Retry-After", ""))
    except ValueError:
        return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_SECONDS)


class LiteLlmChat:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        client: httpx.AsyncClient | None = None,
        retry_delays: Sequence[float] = RETRY_DELAYS,
    ) -> None:
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self.model = model
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._own_client = client is None
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
        self._retry_delays = tuple(retry_delays)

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
        started = time.monotonic()
        for attempt, delay in enumerate((*self._retry_delays, None), start=1):
            try:
                return await self._attempt(body)
            except _Transient as error:
                if delay is None:
                    raise ChatError(str(error)) from error
                pause = (
                    error.retry_after
                    if error.retry_after is not None
                    else delay * random.uniform(0.75, 1.25)
                )
                if time.monotonic() - started + pause > RETRY_WINDOW_SECONDS:
                    raise ChatError(str(error)) from error
                logger.warning("%s (attempt %d); trying again in %.0f s", error, attempt, pause)
                await asyncio.sleep(pause)
        raise AssertionError("unreachable")

    async def _attempt(self, body: dict[str, Any]) -> str:
        try:
            response = await self._client.post(self.url, headers=self._headers, json=body)
        except httpx.TransportError as error:
            raise _Transient(f"completion request failed: {type(error).__name__}") from error
        except httpx.HTTPError as error:
            raise ChatError(f"completion request failed: {type(error).__name__}") from error
        if response.status_code != 200:
            # The body may echo the prompt; only the status is reported.
            message = f"completion request answered HTTP {response.status_code}"
            if _is_transient(response.status_code):
                raise _Transient(message, _retry_after(response))
            raise ChatError(message)
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ChatError("the completion response has an unexpected shape") from error
        if not isinstance(content, str) or not content:
            raise _Transient("the completion response has no text")
        return content

    async def close(self) -> None:
        if self._own_client:
            await self._client.aclose()
