"""LightRAG over CiteGuard's PostgreSQL and Neo4j, one workspace per project (TDD §5.1).

`build_lightrag()` is the single place that configures LightRAG; `corpus-rag-mcp`
(W2-05) must build its read-only instances with the same storages, embedding model
name and tokenizer, or it reads other tables than the ingest worker writes.

LightRAG takes its connections from environment variables (`POSTGRES_*`, `NEO4J_URI`,
`NEO4J_USERNAME`, `NEO4J_PASSWORD`); `IngestSettings.lightrag_environment()` gives
the values. Its tables live in the `lightrag` schema (the `citeguard_lightrag` role's
search path), its graph nodes carry the workspace as their Neo4j label.

The paper's own `paper_chunks` texts are inserted as LightRAG's chunks
(`ainsert_custom_chunks`), so an entity's source chunk is word for word a chunk that
`quote_verifier` can match. LightRAG's response cache is off for queries and for
extraction (AGENTS.md: no client-side response caching).
"""

import asyncio
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from lightrag import LightRAG
from lightrag.utils import EmbeddingFunc, TiktokenTokenizer, Tokenizer, TokenizerInterface

from app.db.models import EMBEDDING_DIMENSIONS
from app.embeddings import Embedder
from app.llm import LiteLlmChat

logger = logging.getLogger(__name__)

# The embedding model's input limit in tokens (bge-m3: 8,192). Chunks are at most
# 2,000 characters, far below it; LightRAG checks entity descriptions against it.
EMBEDDING_MAX_TOKENS = 8192
# MODEL_FAST is not a name tiktoken knows. Token counts only size LightRAG's
# prompt budgets, so the o200k encoding of OpenAI's recent models is close enough.
# The ingest image bakes the encoding in (TIKTOKEN_CACHE_DIR), so nothing is
# downloaded at run time.
TIKTOKEN_MODEL = "gpt-4o-mini"
# Keys LightRAG passes to the model function that the chat API understands.
CHAT_OPTIONS = ("response_format", "temperature")


class ChatModel(Protocol):
    async def complete(
        self,
        messages: Sequence[dict[str, Any]],
        response_format: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str: ...


def paper_doc_id(paper_id: object) -> str:
    """LightRAG's document id for a paper; its chunks carry it as `full_doc_id`."""
    return f"paper-{paper_id}"


def model_function(chat: ChatModel | LiteLlmChat) -> Any:
    """LightRAG's `llm_model_func`: (prompt, system_prompt, history_messages, **kwargs)."""

    async def complete(
        prompt: str,
        system_prompt: str | None = None,
        history_messages: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> str:
        if kwargs.get("stream"):
            raise ValueError("streaming completions are not supported")
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.extend(history_messages or [])
        messages.append({"role": "user", "content": prompt})
        options = {key: kwargs[key] for key in CHAT_OPTIONS if kwargs.get(key) is not None}
        return await chat.complete(messages, **options)

    return complete


def embedding_function(embedder: Embedder, model_name: str) -> EmbeddingFunc:
    async def embed(texts: list[str], **_: Any) -> np.ndarray:
        return np.array(await embedder.embed(texts), dtype=np.float32)

    # model_name suffixes LightRAG's vector tables, so another embedding model
    # never mixes its vectors with these.
    return EmbeddingFunc(
        embedding_dim=EMBEDDING_DIMENSIONS,
        max_token_size=EMBEDDING_MAX_TOKENS,
        func=embed,
        model_name=model_name,
    )


# LightRAG's own default for concurrent model calls.
DEFAULT_LLM_MAX_ASYNC = 4


def default_tokenizer() -> Tokenizer:
    return TiktokenTokenizer(TIKTOKEN_MODEL)


def build_lightrag(
    workspace: str,
    *,
    chat: ChatModel | LiteLlmChat,
    embedder: Embedder,
    embedding_model: str,
    working_dir: Path,
    tokenizer: Tokenizer | None = None,
    llm_max_async: int = DEFAULT_LLM_MAX_ASYNC,
) -> LightRAG:
    """An uninitialised LightRAG for one project; await `initialize_storages()` next.

    `llm_max_async` bounds its concurrent model calls (`GRAPH_LLM_CONCURRENCY`).
    It is a throughput setting of the writer, so `corpus-rag-mcp`, which only
    queries, does not repeat it."""
    return LightRAG(
        working_dir=str(working_dir),
        workspace=workspace,
        kv_storage="PGKVStorage",
        vector_storage="PGVectorStorage",
        graph_storage="Neo4JStorage",
        doc_status_storage="PGDocStatusStorage",
        embedding_func=embedding_function(embedder, embedding_model),
        llm_model_func=model_function(chat),
        tokenizer=tokenizer or default_tokenizer(),
        enable_llm_cache=False,
        enable_llm_cache_for_entity_extract=False,
        llm_model_max_async=llm_max_async,
    )


class ByteTokenizer:
    """One token per UTF-8 byte: exact and offline, for tests only (it overcounts)."""

    def encode(self, content: str) -> list[int]:
        return list(content.encode("utf-8"))

    def decode(self, tokens: list[int]) -> str:
        return bytes(tokens).decode("utf-8", errors="ignore")


def byte_tokenizer() -> Tokenizer:
    implementation: TokenizerInterface = ByteTokenizer()
    return Tokenizer("bytes", implementation)


class LightRagIndex:
    """The worker's LightRAG instances, one per workspace, kept for its lifetime.

    Inserts into one workspace are serialised: LightRAG runs one pipeline per
    workspace and refuses a second operation while one is busy.
    """

    def __init__(
        self,
        *,
        chat: ChatModel | LiteLlmChat,
        embedder: Embedder,
        embedding_model: str,
        working_dir: Path,
        tokenizer: Tokenizer | None = None,
        llm_max_async: int = DEFAULT_LLM_MAX_ASYNC,
    ) -> None:
        self._llm_max_async = llm_max_async
        self._chat = chat
        self._embedder = embedder
        self._embedding_model = embedding_model
        self._working_dir = working_dir
        self._tokenizer = tokenizer
        self._instances: dict[str, LightRAG] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._create_lock = asyncio.Lock()

    async def _instance(self, workspace: str) -> LightRAG:
        async with self._create_lock:
            rag = self._instances.get(workspace)
            if rag is None:
                self._working_dir.mkdir(parents=True, exist_ok=True)
                rag = build_lightrag(
                    workspace,
                    chat=self._chat,
                    embedder=self._embedder,
                    embedding_model=self._embedding_model,
                    working_dir=self._working_dir,
                    tokenizer=self._tokenizer,
                    llm_max_async=self._llm_max_async,
                )
                await rag.initialize_storages()
                self._instances[workspace] = rag
                self._locks[workspace] = asyncio.Lock()
            return rag

    async def insert_paper(self, workspace: str, paper_id: object, chunks: Sequence[str]) -> None:
        """Insert (or, after a crash, resume inserting) one paper's chunks.

        Chunk ids hash the document id and the chunk text, so the same chunks
        inserted again are a no-op once committed and a resume after a failure.
        """
        rag = await self._instance(workspace)
        async with self._locks[workspace]:
            await rag.ainsert_custom_chunks(
                "\n\n".join(chunks), list(chunks), doc_id=paper_doc_id(paper_id)
            )

    async def close(self) -> None:
        for workspace, rag in list(self._instances.items()):
            try:
                await rag.finalize_storages()
            except Exception:
                logger.exception("could not close LightRAG for workspace %s", workspace)
        self._instances.clear()
        self._locks.clear()
