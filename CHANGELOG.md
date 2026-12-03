# Changelog

All notable changes to CiteGuard are recorded in this file.

The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and the project follows [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html). The versioning rules for this project are in [docs/VERSIONING.md](docs/VERSIONING.md).

## [Unreleased]

### Added

- Paper ingestion, part 1 (TDD §5.0, ADR 0003): the ingest worker (`python -m app.workers.ingest_worker`) consumes `ingest.paper.requested`, checks the stored PDF against its hash, parses it with Docling (text, reading order, page numbers, tables), removes text a reader cannot see (white on its background, below 2 pt, outside the page) with a pdfplumber visibility check, chunks it by page, embeds the chunks through LiteLLM (`MODEL_EMBEDDING`) and writes `paper_chunks` with vector and full-text index, then marks the paper `INDEXED`. A paper that cannot be ingested is marked `FAILED` and its message dead-lettered; other errors are retried three times first. New optional variables `HIDDEN_TEXT_FILTER`, `HIDDEN_TEXT_MIN_FONT_PT` and `HIDDEN_TEXT_COLOR_TOLERANCE`. Docling, pdfplumber and CPU-only PyTorch are in the backend's `ingest` extra; the ingest image (`backend/Dockerfile` with `UV_EXTRAS="--extra ingest"`) bakes in Docling's models and needs no network. `python -m app.ingest.check paper.pdf` shows the result for one PDF.
- Reference paper upload: `POST /api/v1/projects/{id}/papers` takes a PDF and its BibTeX metadata, stores the PDF in the paper storage (`PAPER_STORAGE_DIR`, `PAPER_MAX_MB`) and queues `ingest.paper.requested`. The RabbitMQ topology is declared in code (quorum queues, delivery limit 3, dead-letter queue), `/health/ready` checks RabbitMQ, and the AMQP port is published on `127.0.0.1:15673` (`RABBITMQ_HOST_PORT`, `RABBITMQ_MGMT_HOST_PORT`).
- Benchmark data format (EVALUATION.md): the `citeguard-benchmarks` package with schemas for `papers.csv` and `claims.jsonl`, `python -m citeguard_bench validate`, which checks the data across files and reports progress against the selection targets, `python -m citeguard_bench fetch`, which downloads the corpus PDFs from arXiv and rejects a hash mismatch, the empty `benchmarks/data/` files, and an annotator guide (`benchmarks/README.md`). `claims.jsonl` gains `gold_section`, `gold_in_table` and a structured `graph_conflict`.
- LangFuse tracing setup (ADR 0002): the Python SDK pinned to `langfuse==5.3.0`, `app/tracing.py`, which builds the client only when both keys are set and always uses `LANGFUSE_HOST`, and `python -m app.tracing_check`, which sends one test span and reports where it went. The backend image (`backend/Dockerfile`) from TDD §11.2.
- Frontend (TDD §9): login (email and password in dev mode, Google in prod mode), registration, and a project list where projects are created, against the real API on the same origin. Includes the Editorial Scholarly Studio design tokens with a dark theme that follows the system, shadcn/ui components, an API client that refreshes an expired session once, and the container image serving the build with nginx.
- `academic-search-mcp` tools (TDD §4.3): `lookup_paper_by_identifier` returns a paper's metadata, abstract, open-access PDF URL and citation count from OpenAlex, with Semantic Scholar and the arXiv API as fallbacks, and refuses anything that is not a DOI, arXiv ID, OpenAlex ID or Semantic Scholar ID; `search_candidate_citations` searches OpenAlex for papers that could support a claim. Requests are rate-limited per service and cached in memory.
- `latex-mcp` tools (TDD §4.1): `parse_latex_section` splits a LaTeX chapter into sentences with their exact source lines, cited keys and section; `resolve_bibtex_key` reads one `.bib` entry with normalised title, authors, year, DOI, arXiv ID and the hash of its local PDF; `generate_latex_diff` proposes a change as a unified diff that applies with `git apply`, without writing the file. Every path must stay inside its project directory, and symlinks leading out are refused. New optional `PROJECTS_ROOT` for running `latex-mcp` outside Docker.
- MCP server template (TDD §4): `latex-mcp`, `corpus-rag-mcp` and `academic-search-mcp` now run (`python -m latex_mcp` and so on, or their images from `mcp-servers/<server>/Dockerfile`) on ports 8001 to 8003, serving MCP over Streamable HTTP at `/mcp`. Every MCP request needs `Authorization: Bearer` with the server's `MCP_SERVICE_TOKEN` (`LATEX_MCP_TOKEN`, `CORPUS_MCP_TOKEN` and `ACADEMIC_MCP_TOKEN` in Compose), and a server without a token refuses to start. `GET /health` needs no token, and the images run as a non-root user with a health check. The servers have no tools yet.
- Projects API (TDD §7.1): `POST /api/v1/projects` creates a thesis project, `GET /api/v1/projects` lists the caller's projects, and `GET` and `PATCH /api/v1/projects/{id}` read and rename one. Users see only their own projects; another user's project answers `404`.
- Login (TDD §8). With `AUTH_MODE=dev`: `POST /api/v1/auth/dev/register` and `/login` with email and password (Argon2id), and `uv run python -m app.auth.seed`, which creates the demo account `researcher@citeguard.local` (password `citeguard-demo`). With `AUTH_MODE=prod`: Google sign-in at `/api/v1/auth/google/login` (authorization code flow with PKCE; verified end to end in a later release), returning to the new `FRONTEND_URL`. Only the active mode's routes exist. Both modes set HTTP-only cookies: a 15-minute access token and a 14-day refresh token that `POST /api/v1/auth/refresh` rotates; reusing an old refresh token ends all of that user's sessions. `POST /api/v1/auth/logout` revokes the session, `GET /api/v1/auth/me` returns the user, and `GET /api/v1/auth/config` tells the frontend which login to show. Migration `0003` adds the `refresh_tokens` table.
- API application skeleton (`uv run uvicorn app.main:app`): `GET /api/v1/health` and `GET /api/v1/health/ready` (checks the database), RFC 9457 problem documents for every error, CORS for the origins in the new `CORS_ORIGINS` variable, and interactive docs at `/api/v1/docs` in development only. The API refuses to start with an unsafe configuration: `AUTH_MODE=dev` with `ENVIRONMENT=production`, `AUTH_MODE=prod` without the Google settings or with a `JWT_SECRET_KEY` shorter than 32 bytes, production without an explicit `DATABASE_URL`, or a `*` in `CORS_ORIGINS`.
- Database schema and migrations (Alembic, async). `uv run alembic -c backend/alembic.ini upgrade head` enables `pgvector`, checks for PostgreSQL 18 `uuidv7()`, creates the `adk_sessions` and `lightrag` schemas and the `citeguard_lightrag` database role, and then creates the ten application tables of TDD §6.1 with their HNSW, GIN and unique indexes. The SQLAlchemy models are in `backend/app/db/`. `DATABASE_URL` selects the database for host-run migrations and tests, and the role takes its password from `LIGHTRAG_DB_PASSWORD`, which is required when `ENVIRONMENT=production`. CI runs the migration tests against a PostgreSQL 18 service.
- Continuous integration on every pull request and push to `main`: Python lint, format check, strict type check with mypy and tests; frontend type check, tests and build; and a check that `CHANGELOG.md` changed, which the `skip-changelog` label overrides.
- `docker-compose.yml` with the data services: PostgreSQL 18 with pgvector, Neo4j 5.26 with APOC and RabbitMQ 4.4, each with a health check, on the `internal` network. Ports are bound to `127.0.0.1`, and PostgreSQL is published on host port 15432 (`POSTGRES_HOST_PORT`). A CI workflow starts the stack and waits for it to be healthy whenever the file changes.
- Repository scaffold: a uv workspace with the `backend` and three MCP server packages, a Vite, React and TypeScript frontend managed with pnpm, `ruff`, `pytest` and `vitest` with one smoke test each, `.env.example` and a root `.dockerignore`. Every package reads its version from `VERSION`.
- Agent instructions (`AGENTS.md`) for AI coding tools, with `CLAUDE.md` importing it so that every harness reads the same file.
- Architecture decision records (`docs/adr/`) with a process and template, and three proposed records: model selection (0001), LangFuse deployment (0002) and PDF parsing libraries (0003).
- Contributing guide (`CONTRIBUTING.md`) covering tasks and issues, branches, commit and pull-request rules, review pairs and project-specific code rules.
- Evaluation protocol (`docs/EVALUATION.md`) defining the benchmark construction, labelling rules, metric definitions, ablation profiles, injection suite and reporting rules.
- Implementation plan (`docs/IMPLEMENTATION_PLAN.md`) with per-week tasks, dependencies, milestones, cut order and risks.
- Pull request template (`.github/PULL_REQUEST_TEMPLATE.md`) with the review checklist from the contributing guide.

### Changed

- `OPENALEX_API_KEY` replaces `OPENALEX_MAILTO`, which OpenAlex has ignored since February 2026. The key is optional: without it, OpenAlex allows about 100 searches a day.
- TDD §11.3: RabbitMQ 4.4 instead of 4.0, published ports bound to `127.0.0.1`, PostgreSQL published on host port 15432, and start periods for the Neo4j and RabbitMQ health checks.
- Technical Design Document baseline v1.6: the Python projects form one uv workspace with a single lock file, and every image is built with the repository root as its build context. The Dockerfile templates and the `build` entries of the compose file changed accordingly.
- **New models, all served by the group's LiteLLM server, replace Gemini** (ADR 0001 accepted, TDD baseline v1.5). The fast tier is `gpt-6-luna`, the strong tier `gpt-6.1-terra`, and embeddings come from `bge-m3`, so vector columns are `vector(1024)` instead of `vector(768)`. `LITELLM_BASE_URL` and `LITELLM_API_KEY` replace `GOOGLE_API_KEY`, and `MODEL_FAST`, `MODEL_STRONG` and `MODEL_EMBEDDING` are new.
- **Docling and pdfplumber are the PDF parsing libraries; PyMuPDF is dropped** because of its AGPL licence (ADR 0003 accepted, TDD baseline v1.4). Hidden PDF text is removed at ingestion by a pdfplumber-based visibility check, and the ingest worker gets its own image variant with an `ingest` dependency extra.
- **LangFuse Cloud replaces the self-hosted LangFuse stack** (ADR 0002 accepted, TDD baseline v1.3). The compose file no longer contains LangFuse, ClickHouse, Redis or MinIO, `LANGFUSE_HOST` defaults to the EU cloud endpoint, and services start without tracing when the LangFuse keys are empty. The variables `LANGFUSE_ENCRYPTION_KEY`, `CLICKHOUSE_PASSWORD`, `REDIS_PASSWORD` and `MINIO_ROOT_PASSWORD` are no longer used.
- Technical Design Document revised to architecture baseline v1.2:
  - Paper ingestion is a dedicated `ingest-worker` service with a shared `paper_storage` volume. The earlier compose file had no consumer for the ingestion queue.
  - The per-claim workflow has a new `UNGROUNDED` route for when the judge's quote still cannot be verified after 2 retries. Such claims are reported for manual review and never cached.
  - `get_page_window` takes a `project_id`, MCP servers authenticate with `Authorization: Bearer`, and `latex-mcp` rejects paths outside the project directory.
  - Added `auth/refresh`, `auth/logout` and `auth/dev/register` to the API table.
  - Described how the `adk_sessions` and `lightrag` schemas are separated.

### Fixed

- Technical Design Document: corrected the ADK import path to `google.adk.workflow`, the LightRAG configuration (required `embedding_func`, `llm_model_func`, `initialize_storages()` and the `POSTGRES_*` / `NEO4J_USERNAME` environment variables), the backend Dockerfile (the virtualenv was built at a different path than it ran from) and the retry limit on RabbitMQ queues (quorum queues with `x-delivery-limit`).

## [0.1.0] - 2026-11-27

Design baseline. No runnable code yet.

### Added

- Technical Design Document (`docs/TDD.md`, architecture baseline v1.0) covering the agent workflow, MCP tool servers, data model, API, authentication, frontend, security, deployment and evaluation plan.
- `README.md` with a project overview based on the design.
- Semantic versioning policy (`docs/VERSIONING.md`), `VERSION` file, this changelog and the release helper `scripts/bump-version.sh`.

[Unreleased]: https://github.com/FHTW-AI25/CiteGuard/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/FHTW-AI25/CiteGuard/releases/tag/v0.1.0
