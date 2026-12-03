# Built with the repository root as the context (TDD §11.2):
#   docker build -f backend/Dockerfile .
# The API and the audit worker share this image with different commands.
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
# UV_EXTRAS="--extra ingest", which adds Docling and pdfplumber (ADR 0003).
ARG UV_EXTRAS=""
# Step 1, cached until a manifest or the lock changes: third-party packages only.
RUN uv sync --frozen --no-dev --no-install-workspace --package citeguard-backend ${UV_EXTRAS}
# Step 2: the application, installed into the virtualenv as a normal package.
COPY contracts/citeguard_contracts contracts/citeguard_contracts
COPY backend/app backend/app
RUN uv sync --frozen --no-dev --no-editable --package citeguard-backend ${UV_EXTRAS}

FROM python:3.12-slim AS runtime
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --create-home app
# The paper_storage volume is mounted here. An empty named volume takes this
# directory's owner, so the non-root API can write uploads to it.
RUN mkdir -p /data/papers && chown app:app /data/papers
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
