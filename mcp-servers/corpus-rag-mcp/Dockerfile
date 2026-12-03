# corpus-rag-mcp (TDD §4, §11.2). Build from the repository root:
#   docker build -f mcp-servers/corpus-rag-mcp/Dockerfile .
FROM python:3.12-slim AS builder
# Same path as the runtime stage: a virtualenv is not relocatable.
WORKDIR /app
RUN pip install --no-cache-dir uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
# The workspace has one lock file, and uv needs every member's manifest to read it.
COPY pyproject.toml uv.lock VERSION ./
COPY backend/pyproject.toml backend/
COPY benchmarks/pyproject.toml benchmarks/
COPY contracts/pyproject.toml contracts/
COPY mcp-servers/mcp-common/pyproject.toml mcp-servers/mcp-common/
COPY mcp-servers/latex-mcp/pyproject.toml mcp-servers/latex-mcp/
COPY mcp-servers/corpus-rag-mcp/pyproject.toml mcp-servers/corpus-rag-mcp/
COPY mcp-servers/academic-search-mcp/pyproject.toml mcp-servers/academic-search-mcp/
# Step 1, cached until a manifest or the lock changes: third-party packages only.
RUN uv sync --frozen --no-dev --no-install-workspace --package corpus-rag-mcp
# Step 2: this server and the workspace packages it depends on.
COPY contracts/citeguard_contracts contracts/citeguard_contracts
COPY mcp-servers/mcp-common/citeguard_mcp mcp-servers/mcp-common/citeguard_mcp
COPY mcp-servers/corpus-rag-mcp/corpus_rag_mcp mcp-servers/corpus-rag-mcp/corpus_rag_mcp
RUN uv sync --frozen --no-dev --no-editable --package corpus-rag-mcp
# The tiktoken encoding LightRAG counts tokens with (o200k, via gpt-4o-mini), baked
# in so that nothing is downloaded at run time (as in the ingest worker's image).
RUN /app/.venv/bin/lightrag-download-cache --cache-dir /app/tiktoken-cache --models gpt-4o-mini

FROM python:3.12-slim AS runtime
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --create-home app
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/tiktoken-cache /app/tiktoken-cache
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 TIKTOKEN_CACHE_DIR=/app/tiktoken-cache
USER app
EXPOSE 8002
# GET /health needs no token. The slim image has no curl, so Python asks.
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/health', timeout=2)"]
CMD ["python", "-m", "corpus_rag_mcp"]
