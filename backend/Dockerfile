# Built with the repository root as the context (TDD §11.2):
#   docker build -f backend/Dockerfile .
# The API and the audit worker share this image with different commands. The
# ingest worker's variant adds the `ingest` extra, Docling's model files and
# tiktoken's encoding:
#   docker build -f backend/Dockerfile --build-arg UV_EXTRAS="--extra ingest" .
FROM python:3.12-slim AS builder
# Same path as the runtime stage: a virtualenv is not relocatable, its
# console scripts (uvicorn, alembic) hard-code the interpreter path.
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
# Empty for the API and the audit worker. The ingest worker is built with
# UV_EXTRAS="--extra ingest", which adds Docling and pdfplumber (ADR 0003) and,
# through the `graph` extra, LightRAG and the Neo4j driver.
ARG UV_EXTRAS=""
# Step 1, cached until a manifest or the lock changes: third-party packages only.
RUN uv sync --frozen --no-dev --no-install-workspace --package citeguard-backend ${UV_EXTRAS}
# Step 2: the application, installed into the virtualenv as a normal package.
COPY contracts/citeguard_contracts contracts/citeguard_contracts
COPY backend/app backend/app
RUN uv sync --frozen --no-dev --no-editable --package citeguard-backend ${UV_EXTRAS}
# Docling's layout and table-structure models (about 670 MB), baked into the
# ingest image so that the worker never downloads at run time (ADR 0003). OCR
# is off, so its models are not needed. The directory stays empty otherwise.
RUN mkdir -p /app/docling-models && if [ -x /app/.venv/bin/docling-tools ]; then \
        /app/.venv/bin/docling-tools models download layout tableformer \
            --output-dir /app/docling-models; \
    fi
# The tiktoken encoding LightRAG counts tokens with (o200k, via gpt-4o-mini),
# baked in for the same reason. Empty in the API image.
RUN mkdir -p /app/tiktoken-cache && if [ -x /app/.venv/bin/lightrag-download-cache ]; then \
        /app/.venv/bin/lightrag-download-cache --cache-dir /app/tiktoken-cache \
            --models gpt-4o-mini; \
    fi

FROM python:3.12-slim AS runtime
ARG UV_EXTRAS=""
# Ingest image only: fonts for PDFs that do not embed theirs (often Helvetica,
# Times, Courier). Without them pdfium renders such text blank, and Docling's
# layout model, which sees the rendered page, mistakes a table for a picture.
# Liberation is metric-compatible with those three and under the SIL OFL 1.1.
RUN if [ -n "${UV_EXTRAS}" ]; then \
        apt-get update && apt-get install -y --no-install-recommends fonts-liberation \
        && rm -rf /var/lib/apt/lists/*; \
    fi
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --create-home app
# The paper_storage and thesis_uploads volumes are mounted here. An empty named
# volume takes its directory's owner, so the non-root API can write uploads to it.
RUN mkdir -p /data/papers /data/uploads /data/downloads \
    && chown app:app /data/papers /data/uploads /data/downloads
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/docling-models /app/docling-models
COPY --from=builder /app/tiktoken-cache /app/tiktoken-cache
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
# Docling reads its models from here and Hugging Face is never contacted.
ENV DOCLING_ARTIFACTS_PATH=/app/docling-models HF_HUB_OFFLINE=1
# LightRAG's tokenizer reads its encoding from here (ingest image).
ENV TIKTOKEN_CACHE_DIR=/app/tiktoken-cache
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
