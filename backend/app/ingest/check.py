"""Parse PDFs as the ingest worker would, without the database or RabbitMQ.

    uv sync --all-packages --extra ingest
    uv run python -m app.ingest.check paper.pdf [more.pdf ...] [--embed] [--show N]

Prints, per PDF, the time Docling and the visibility check take, the hidden words
found (by rule), the chunks with their page numbers, and the first N chunks. With
`--embed` it also embeds the chunks through LiteLLM (needs `LITELLM_BASE_URL`,
`LITELLM_API_KEY` and optionally `MODEL_EMBEDDING`), which calls the real model.
This is how the ADR 0003 measurements were taken.
"""

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

from app.embeddings import LiteLlmEmbedder
from app.ingest.chunking import chunk_blocks
from app.ingest.visibility import VisibilityRules, find_words, remove_hidden


async def embed(texts: list[str]) -> None:
    base_url, api_key = os.environ.get("LITELLM_BASE_URL"), os.environ.get("LITELLM_API_KEY")
    if not base_url or not api_key:
        sys.exit("--embed needs LITELLM_BASE_URL and LITELLM_API_KEY")
    embedder = LiteLlmEmbedder(base_url, api_key, os.environ.get("MODEL_EMBEDDING", "baai/bge-m3"))
    started = time.perf_counter()
    try:
        vectors = await embedder.embed(texts)
    finally:
        await embedder.close()
    print(
        f"  embeddings: {len(vectors)} x {len(vectors[0])} dimensions "
        f"in {time.perf_counter() - started:.1f}s"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.ingest.check")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--embed", action="store_true", help="also call the embedding model")
    parser.add_argument("--show", type=int, default=3, help="chunks to print per PDF")
    args = parser.parse_args(argv)

    from app.ingest.parsing import DoclingParser

    started = time.perf_counter()
    docling = DoclingParser()
    print(f"Docling loaded in {time.perf_counter() - started:.1f}s")
    for path in args.pdfs:
        print(path)
        started = time.perf_counter()
        parsed = docling.parse(path)
        parse_seconds = time.perf_counter() - started
        started = time.perf_counter()
        pages = find_words(path, VisibilityRules())
        blocks, report = remove_hidden(parsed.blocks, pages)
        check_seconds = time.perf_counter() - started
        chunks = chunk_blocks(blocks)
        tables = sum(1 for block in blocks if block.kind == "table")
        print(
            f"  {parsed.pages} pages, {len(parsed.blocks)} blocks ({tables} tables), "
            f"{len(chunks)} chunks"
        )
        print(f"  Docling {parse_seconds:.1f}s, visibility check {check_seconds:.1f}s")
        print(
            f"  hidden words {report.hidden_words} {report.reasons}, blocks dropped "
            f"{report.dropped_blocks}, runs cut {report.cut_runs}"
        )
        for chunk in chunks[: args.show]:
            preview = chunk.text.replace("\n", " / ")[:160]
            print(f"  [{chunk.index} p{chunk.page}] {preview}")
        if args.embed and chunks:
            asyncio.run(embed([chunk.text for chunk in chunks]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
