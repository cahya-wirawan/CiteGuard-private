# AGENTS.md

This file gives AI coding agents the context they need to work in this repository. It is tool-neutral: `CLAUDE.md` imports it, and other harnesses read it directly. Keep it factual and short, and change it through a pull request like any other shared file.

## Repository state

The repository holds the design documents and a **scaffold**: a uv workspace with seven Python packages (`backend/`, `benchmarks/`, `contracts/`, the MCP server template `mcp-servers/mcp-common/` and three MCP servers), a Vite and React frontend, and their tooling. The three MCP servers are built from the template (FastMCP over Streamable HTTP, bearer-token auth, `/health`, a non-root Dockerfile each); `latex-mcp` has its four tools (golden-file tests on a fictional sample chapter in `mcp-servers/latex-mcp/tests/fixtures/`, regenerated with `UPDATE_GOLDEN=1`), `academic-search-mcp` has its two (tests replay recorded API responses from `tests/cassettes/`; never call the live APIs in a test), and `corpus-rag-mcp` has its four tools (TDD §4.2: BM25 plus dense cosine fused by RRF, a read-only asyncpg connection, every query scoped by project, `dense-only` selected by the `X-CiteGuard-Ablation-Profile` header; `query_lightrag_graph` builds its LightRAG instances exactly like `build_lightrag()` in the backend, and a test compares the two; its database tests migrate a throwaway database with the backend's Alembic migrations inside the test module, because a second `conftest.py` breaks mypy); the frontend (`frontend/src/`) has the design tokens from TDD §9.2 in `index.css`, shadcn/ui components in `components/ui/` (written by hand in the CLI's Radix form, because `shadcn add` fails under pnpm 11; `components.json` is in place), the API client `lib/api.ts` (problem documents as `ApiError`, one shared refresh on `access_token_expired`), routing with React Router, React Query for server state, and the login, registration and project pages; `src/audit/` has the three-pane audit workbench (TDD §9.3), which takes an `AuditReport` and the chapter's source and is shown over the recorded fixture at `/dev/workbench` in the dev server only (`import.meta.env.DEV`, lazy-loaded; no live route yet). The thesis viewer is CodeMirror 6 with the MIT `stex` mode from `@codemirror/legacy-modes`; do not add `codemirror-lang-latex`, which is AGPL. The report types in `src/audit/report.ts` are hand-written and `contracts/tests/test_frontend_types.py` compares them with the Pydantic models, so change both together. CodeMirror renders only the visible lines under jsdom, so tests assert on the first lines' decorations or on the claim menu. The browser reaches the API on its own origin: the Vite dev server forwards `/api` to `API_PROXY_TARGET` (default `http://127.0.0.1:8000`), and in the image `frontend/nginx.conf` forwards it to `backend-api`. Frontend tests run against the fake API in `src/test/fakeApi.ts`. `backend/` has the database layer: the SQLAlchemy models, the session factory and the repositories in `app/db/` (conventions in TDD §6.2), and the Alembic migrations in `backend/alembic/` (bootstrap `0001`, tables and indexes `0002`, refresh tokens `0003`, audit events `0004`, the audit run's request `0005`). `backend/app/auth/` has authentication (TDD §8): one strategy per `AUTH_MODE`, the cookie session, and the dev demo-account seed (`python -m app.auth.seed`); routes that need a logged-in user take the `CurrentUser` dependency from `app/auth/deps.py`, and routes under `/projects/{project_id}` take `OwnedProject`, which answers `404` for another user's project. `app/api/projects.py` has the projects API, `app/api/papers.py` the reference paper upload (`POST /projects/{id}/papers`, PDFs stored by `app/papers/storage.py` under `PAPER_STORAGE_DIR` as `<project_id>/<paper_id>.pdf`), and `app/api/audits.py` the audits API (`POST /projects/{id}/audits` → `202`, always the `full` profile; `GET /audits/{run_id}/report` → `citeguard_contracts.AuditReport`, owner checked through the run's project; `GET /audits/{run_id}/stream`, the run's progress events as server-sent events with replay from `audit_events`, in `app/audit/stream.py` and `app/messaging/progress.py`, tested against a real uvicorn server in `backend/tests/test_audit_stream.py` because the ASGI test transports do not stream). `backend/tests/test_audits.py` records the report of a scripted run over the sample chapter as `frontend/src/test/fixtures/audit-report.json` (with a copy of the chapter beside it), regenerated with `UPDATE_GOLDEN=1`. `app/messaging/` declares the RabbitMQ topology in code (`declare_topology`; quorum command queues with `x-delivery-limit: 3`, dead-lettered to `q.citeguard.dlq`) and publishes commands (`Broker`, publisher confirms); command bodies are the models in `citeguard_contracts.commands`. Tests that need RabbitMQ take the `rabbitmq` fixture from `backend/tests/conftest.py`, a throwaway virtual host created through the management API, skipped locally without a broker and failing in CI. `python -m app.workers.ingest_worker` consumes `q.ingest.paper` and runs `app/ingest/` (TDD §5.0): Docling parsing, the pdfplumber hidden-text check (`visibility.py`, switched by `HIDDEN_TEXT_FILTER`), chunking with page numbers, embeddings through LiteLLM (`app/embeddings.py`), and `paper_chunks` rows; `python -m app.ingest.check paper.pdf` runs the same steps without the database. After the chunks, `app/graph/` builds the knowledge graph before the paper becomes `INDEXED`: the LightRAG insert per project workspace (`build_lightrag()` in `lightrag_index.py` is the one LightRAG configuration, TDD §5.1; `corpus-rag-mcp` must match it), result extraction with `MODEL_FAST` in a strict schema (prompt in `app/graph/prompts/`), deterministic `CITES` and `CONTRADICTS`, and the typed Neo4j nodes of §5.2 in `store.py`, every one carrying the project's `workspace` property, which every query must filter on. LightRAG and the Neo4j driver are the backend's `graph` extra (in CI and in the ingest image); tests that write to Neo4j take the `neo4j` fixture and register their workspaces with `neo4j.workspace()`. `app/tracing.py` builds the LangFuse client (`start_tracing()`, `None` when the keys are empty; `require_tracing()` also stops on refused keys; the SDK is pinned to `langfuse==5.3.0`), and `python -m app.tracing_check` sends one test span. One audit is one trace (TDD §10.2, "As implemented"): the API instruments FastAPI, `Broker.publish` puts the W3C context in the AMQP headers, the worker opens `citeguard.audit_chapter` and one `citeguard.claim` per claim and instruments ADK with OpenInference's `GoogleADKInstrumentor`, and the MCP context travels in the request's `_meta` to the servers, which trace their `tools/call` spans with `citeguard_mcp.tracing` when the same `LANGFUSE_*` variables are set. `export_span` decides what LangFuse receives (the quota); a new span is sent only if it passes it. The trace test (`test_one_audit_is_one_trace`) records with a global provider that samples only while `CITEGUARD_TEST_TRACING=1`, because OpenTelemetry allows one provider per process. `backend/Dockerfile` is the API and worker image from TDD §11.2; built with `--build-arg UV_EXTRAS="--extra ingest"` it is the ingest worker's image, with Docling's models and tiktoken's encoding baked in. `app/pipeline/` has the deterministic nodes of the per-claim workflow (`cache_router`, `evidence_sanitizer`, `quote_verifier`, `cache_writer`, `result_emitter`), the session state they share and `build_claim_workflow`, which joins them with the agents (TDD §3.4); its tests run the real ADK `Workflow` with scripted stand-ins for the agents. `app/agents/` has the agents (TDD §3.5): `litellm_model()`, `mcp_toolset()` with the `scope_headers` provider (project and ablation profile as MCP headers from the session state keys `project_id` and `ablation_profile`), `claim_extractor.py` with `build_claim_extractor()` and `extract_claims()`, which grounds the model's claims in the `parse_latex_section` sentences so that claim text is deterministic, `evidence_retriever.py` (its evidence is copied from the tool results by a callback, only for the audited cite key) and `faithfulness_judge.py` (no MCP tools, the local `record_audit_verdict`, `output_schema=ClaimVerificationVerdict`; an answer that fails validation goes to `quote_verifier` through `temp:judge_output` instead of crashing the run) and `revision_patcher.py` (`read_latex_lines`, `generate_latex_diff` and `search_candidate_citations`; a callback pins latex-mcp calls to the claim's file and lines, the diff and the recommended papers are copied from the tool results, and the checked `RevisionPatch` goes under `patch`); agents are built for one ablation profile (`app/agents/profile.py`); prompts are in `app/agents/prompts/`. `app/audit/` assembles them (TDD §3.6): `AuditSettings` in `settings.py` is the one configuration of every process that runs agents (LiteLLM, `MODEL_FAST`/`MODEL_STRONG`, the `*_MCP_URL` and `*_MCP_TOKEN` of the three servers, `DATABASE_URL`, `RABBITMQ_URL`), whose `agent_config()` gives the `AgentConfig` (two models, three `McpEndpoint`s) that `ClaimExtraction` and `ClaimPipeline` in `pipeline.py` are built from, once per profile; `ClaimPipeline.run(task)` runs one claim in its own ADK session and returns the `ClaimResult`. `python -m app.audit --project … --file … --line N` audits one claim end to end (the thin slice). Agent tests use a scripted `BaseLlm` that reports the production model's capabilities, against `latex-mcp` served in-process (`fastmcp.utilities.tests.asgi_server`, passed to the toolset as `httpx_client_factory`). `contracts/` holds the shared Pydantic schemas (the judge's verdict, extracted claims, the MCP tool results, the progress events, the RabbitMQ commands and the audit report), the ablation profiles and their switches (`citeguard_contracts.ablation`) and the one quote normalisation (`citeguard_contracts.quotes`). `docker-compose.yml` starts the data services (PostgreSQL 18 with pgvector, Neo4j 5.26 with APOC, RabbitMQ 4.4); the application services are added by later tasks. Login, projects, the paper upload, paper ingestion with its knowledge graph, chunk search, claim extraction, the evidence retriever, judge and revision patcher agents, the one-claim audit command, the audit worker, the audits API with its progress stream and the workbench over recorded data are the only features implemented so far. CI (`.github/workflows/ci.yml`) runs the commands below on every pull request.

## Commands

Run Python commands from the repository root. All Python projects share one `uv.lock` and one `.venv`.

```bash
uv sync --all-packages --extra graph                # install everything CI installs (LightRAG, Neo4j driver)
uv sync --all-packages --extra ingest               # also Docling and CPU PyTorch, for ingestion work
uv run pytest                                       # all Python tests
uv run pytest backend/tests/test_x.py::test_name    # one test
uv run ruff check                                   # lint (--fix for safe fixes)
uv run ruff format                                  # format
uv run mypy                                         # type-check (strict)
uv run alembic -c backend/alembic.ini upgrade head  # apply the migrations (needs PostgreSQL running)
uv run alembic -c backend/alembic.ini check         # fail if models and migrations differ
uv run uvicorn app.main:app --reload                # API on :8000, docs at /api/v1/docs
uv add --package citeguard-backend <name>           # add a dependency to one project

docker compose up -d --wait                         # data services, waits for health checks
docker compose down                                 # stop (--volumes also deletes the data)

cd frontend
corepack pnpm install                               # install
corepack pnpm test                                  # vitest, single run
corepack pnpm typecheck                             # tsc
corepack pnpm build                                 # production build
```

- Workspace members and their modules: `citeguard-backend` (`app`), `citeguard-benchmarks` (`citeguard_bench`), `citeguard-contracts` (`citeguard_contracts`), `citeguard-mcp-common` (`citeguard_mcp`), `latex-mcp` (`latex_mcp`), `corpus-rag-mcp` (`corpus_rag_mcp`), `academic-search-mcp` (`academic_search_mcp`). A new member needs a distinct module name, because all are installed into the same environment. A schema that crosses a process boundary (agent output, MCP tool result, RabbitMQ message) belongs in `citeguard_contracts`, not in the package that happens to produce it.
- No manifest contains a version. Python packages read the root `VERSION` through hatchling (`dynamic = ["version"]`), and the frontend reads it in `vite.config.ts`. `tests/test_versions.py` checks this.
- Images are built with the repository root as the build context (`context: .`, `dockerfile: backend/Dockerfile`), because the lock file and `VERSION` are at the root. The Dockerfile pattern is in TDD §11.2.
- Mark a test that calls a real model or external API with `@pytest.mark.live`; CI runs `pytest -m "not live"`. CI does not install the backend's `ingest` extra, so the Docling tests skip there (TDD §11.2, "Docling in CI"); the rest of ingestion is tested with a pdfplumber stand-in for Docling.
- mypy runs in strict mode over every member. A new workspace member is added to `mypy_path` in the root `pyproject.toml` and gets a `py.typed` marker.
- Alembic reads `DATABASE_URL` and falls back to the development database on `127.0.0.1:15432`. A schema change is a new migration plus the matching change in `backend/app/db/models.py`; `backend/tests/test_migrations.py` runs `alembic check` and fails when the two differ. Database tests use the fixtures in `backend/tests/conftest.py` (`database`, `migrated_database`, `sessions`), which create a throwaway database on the running PostgreSQL; without one they are skipped locally and fail in CI. Async tests need no marker (pytest-asyncio auto mode), and a SQLAlchemy deprecation warning fails the test run.
- CI fails a pull request that does not change `CHANGELOG.md`, unless it has the `skip-changelog` label.
- From the host, PostgreSQL is at `127.0.0.1:15432` (`POSTGRES_HOST_PORT`), not 5432, and RabbitMQ's AMQP listener at `127.0.0.1:15673` (`RABBITMQ_HOST_PORT`), not 5672. Inside the compose network they are `postgres:5432` and `rabbitmq:5672`. All published ports bind to `127.0.0.1`.
- When a new environment variable is added, add it to `.env.example`, the compose file in TDD §11.3 and the README table.

`docs/TDD.md` is the source of truth for architecture, schemas, tool signatures, API routes and the compose file. Read the relevant section before implementing a component, and update the TDD when an implementation deliberately diverges from it.

`docs/IMPLEMENTATION_PLAN.md` gives the build order as task IDs (`W1-03`, `W2-10`, …) with dependencies and "done when" conditions. When asked to implement something, find its task there first and respect its dependencies and the cut order.

`CONTRIBUTING.md` holds the group's workflow rules. The ones that affect how changes are made here: branches are named after the task ID (`w2-04-chunk-search`), commit subjects are lower case and imperative with no trailing full stop, pull requests are titled `W2-04: …` and squash-merged, prompts live in version-controlled files rather than inline in code, database tests use real PostgreSQL 18 (not SQLite), and CI tests never call a live model or external API.

`docs/adr/` holds architecture decision records. Check the status before relying on one: a **Proposed** ADR is a recommendation, and the TDD still shows the old choice until it is **Accepted**. As of baseline v1.6 all three are Accepted: 0001 (OpenAI models and a local embedding model), 0002 (LangFuse Cloud, EU region, Hobby plan) and 0003 (Docling and pdfplumber). Each lists open checks under "Still to check" that belong to named tasks.

## Versioning and changelog

The project uses Semantic Versioning with one version for the whole repository, stored in `VERSION`. Rules, including what counts as a breaking change, are in `docs/VERSIONING.md`.

- Add a line under `## [Unreleased]` in `CHANGELOG.md` in the same change as any user- or deployer-visible modification (Keep a Changelog headings).
- Do not edit `VERSION` or released changelog sections by hand. Releases are cut with `scripts/bump-version.sh <major|minor|patch|X.Y.Z>`, which updates both files but does not commit or tag.
- A new package manifest must read its version from `VERSION` like the existing ones, and a new Python package is added to the list in `tests/test_versions.py`.

## What CiteGuard is

A multi-agent system that audits Master's thesis drafts (`.tex` / `.md`) sentence by sentence against the cited literature, detecting unsupported claims, numeric drift and citation-key swaps. It is a course group project with four mandatory requirements that the design must keep satisfying (TDD §1): at least 3 agents, at least 3 tools plus constrained decoding, hybrid (short- and long-term) agent memory, and a security and observability pipeline.

Non-goals: CiteGuard never mutates the thesis repository (it emits reviewable unified `.patch` diffs only) and does not compile LaTeX to PDF.

## Stack and layout (TDD §11)

- `backend/`: FastAPI API, Google ADK 2.x worker, SQLAlchemy 2.0 async models, Alembic. Python 3.12, managed with `uv` as a workspace member. The API and the `adk-worker` are the same image with different commands (`uvicorn app.main:app` vs `python -m app.workers.audit_worker`). The `ingest-worker` is built from the same Dockerfile with the `ingest` extra, which is the only place Docling and pdfplumber are installed. Do not add PyMuPDF (`fitz`): it is AGPL and was rejected in ADR 0003.
- `mcp-servers/{latex-mcp,corpus-rag-mcp,academic-search-mcp}/`: three FastMCP servers over Streamable HTTP on ports 8001, 8002, 8003.
- `frontend/`: Vite 6, React 19, strict TypeScript, Tailwind v4, shadcn/ui, managed with `pnpm`.
- `benchmarks/`: the benchmark data in `benchmarks/data/` and the `citeguard_bench` package: record schemas, `python -m citeguard_bench validate` (format and progress against the EVALUATION.md targets) and `fetch` (corpus PDFs into the git-ignored `data/pdfs/`, checked by sha256). The annotator guide is `benchmarks/README.md`. The corruption generator and ablation runner (`benchmarks/run_eval.py`) come later. Never write benchmark claims, gold evidence or labels with a model: EVALUATION.md requires annotators to do this without one.
- `docker-compose.yml`: PostgreSQL 18 (`pgvector/pgvector:pg18`), Neo4j 5, RabbitMQ, the three MCP servers, `backend-api`, `adk-worker`, `frontend`.

## Architecture in brief

Request path: frontend → FastAPI (`/api/v1`) → RabbitMQ (`citeguard.commands`) → ADK worker → MCP servers → PostgreSQL / Neo4j. Progress flows back through the `citeguard.events` topic exchange (`audit.{run_id}.progress`) to an SSE endpoint. Failed messages dead-letter to `q.citeguard.dlq` after 3 retries and mark the `audit_runs` row `FAILED`.

Per-claim ADK `Workflow` (TDD §3), mixing `LlmAgent`s with deterministic `FunctionNode`s:

```
claim_extractor → cache_router ─ CACHE_HIT ──────────────────────────────→ result_emitter
                       └ CACHE_MISS → evidence_retriever → evidence_sanitizer
                                      → faithfulness_judge → quote_verifier
                                           ↑ RETRY_JUDGE (max 2) ┘
                         quote_verifier ─ VERIFIED_OK → cache_writer → result_emitter
                                        └ NEEDS_PATCH → revision_patcher → cache_writer
                                        └ UNGROUNDED (retries exhausted) → result_emitter, never cached
```

`claim_extractor` runs once per chapter; the graph from `cache_router` onward is one workflow instance per claim. Nodes with several incoming edges must be plain nodes, not `JoinNode` (which waits for all predecessors). The import is `google.adk.workflow` (singular).

Library facts verified against the released packages (google-adk 2.15, lightrag-hku 1.5): LightRAG takes its PostgreSQL and Neo4j connections from `POSTGRES_*` and `NEO4J_URI` / `NEO4J_USERNAME` / `NEO4J_PASSWORD` environment variables and needs `embedding_func`, `llm_model_func` and `await rag.initialize_storages()`. LangFuse is not in the compose stack: traces go to LangFuse Cloud (`LANGFUSE_HOST`, default `https://cloud.langfuse.com`), and services must start without tracing when `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` are empty, so tests and CI need no account. The Hobby plan has a monthly quota of 50,000 units, so do not add spans or scores casually. Paper ingestion is a separate `ingest-worker` service that writes to PostgreSQL and Neo4j directly; `corpus-rag-mcp` is read-only.

## Design invariants

These are load-bearing for the security model and the benchmark ablations. Do not relax them without updating the TDD.

- **Least-privilege tools.** Each agent gets an explicit `tool_filter` list (table in TDD §3.2). `faithfulness_judge` has zero MCP tools, only the local constrained tool `record_audit_verdict`. `search_candidate_citations` is restricted to `revision_patcher`.
- **Evidence is untrusted.** Retrieved text must pass through `evidence_sanitizer` (strip invisible Unicode, flag instruction-like strings, wrap in `<untrusted_evidence>`) before the judge sees it.
- **Quote grounding is deterministic.** Every verdict other than `NOT_FOUND` requires `exact_source_quote` and `evidence_ref` (enforced by the `ClaimVerificationVerdict` validator) and `quote_verifier` checks the quote is verbatim in the retrieved chunks, retrying the judge at most twice.
- **Constrained decoding.** The judge's `output_schema` and `record_audit_verdict` use strict Pydantic schemas (TDD §3.3), not prompt-instructed JSON.
- **Thesis files are read-only.** `latex-mcp` mounts `/data/projects:ro`, and `generate_latex_diff` returns a diff without writing to disk. `revision_patcher` may only read and diff the claim's own lines.
- **Claim cache key.** `claim_fingerprint = sha256(norm_claim || cite_key || doc_sha256)`, unique per `(project_id, claim_fingerprint)` in `verified_claim_cache`.
- **UUID v7 everywhere.** Primary keys use PostgreSQL 18 `uuidv7()` as server default and `uuid_utils.uuid7()` in Python, through `UUIDv7TimestampMixin` (TDD §6.2).
- **Schema separation.** App tables in `public`, ADK session tables in `adk_sessions`, LightRAG tables in `lightrag`, so Alembic autogenerate does not drift. LightRAG reuses the existing Postgres and Neo4j (no extra vector store), with `workspace=project_id` for tenant isolation.
- **Auth strategy by `AUTH_MODE`.** `dev` mounts email/password routes, `prod` mounts Google OAuth (PKCE) routes. The other mode's routes are never registered. Startup fails closed if `AUTH_MODE=dev` with `ENVIRONMENT=production`. Every project-scoped route goes through `require_project_owner`.
- **Network boundary.** MCP servers sit on the internal Docker network only and validate a service token. Services run as non-root.
- **One trace per audit.** W3C `traceparent` is propagated through AMQP message properties so FastAPI, worker, ADK and MCP spans share a trace ID exported to LangFuse.

## Models

Decided in ADR 0001. Never hard-code a model name; read the tier from configuration. The values are the names the group's LiteLLM server exposes.

- `MODEL_FAST` (default `openai/gpt-6-luna`): `claim_extractor`, `evidence_retriever`, LightRAG extraction and query keywords.
- `MODEL_STRONG` (default `openai/gpt-6.1-terra`): `faithfulness_judge`, `revision_patcher`.
- `MODEL_EMBEDDING` (default `baai/bge-m3`): 1024 dimensions, dense output only.

Every model call, including embeddings, goes to the LiteLLM server at `LITELLM_BASE_URL` with `LITELLM_API_KEY`. ADK reaches it through its `LiteLlm` wrapper (`google.adk.models.lite_llm`, which needs `litellm`; the backend pins it and does not install ADK's `extensions` extra, which would add about 740 MB of unused packages), as `LiteLlm(model=f"litellm_proxy/{name}", api_base=..., api_key=...)`; the `litellm_proxy/` prefix selects the transport and the rest is the name on the server. There is no provider key in the project, no Gemini model and no `GOOGLE_API_KEY` (the `GOOGLE_CLIENT_*` variables are for Google login only). Do not add a library that loads a model inside a container, and do not add client-side response caching or model fallbacks: both would distort the evaluation.

Embeddings are `vector(1024)` with HNSW cosine indexes.

## Frontend direction

The UI follows the "Editorial Scholarly Studio" language in TDD §9.2 (warm paper canvas, serif for quoted passages, mono for LaTeX and diffs, muted status colors), not a dark-neon developer dashboard. The core view is a 3-pane audit workbench (thesis viewer, evidence and lineage inspector, patch and memory panel).

## Evaluation

`docs/EVALUATION.md` is the binding protocol for `benchmarks/`: dataset format (`claims.jsonl`, joined to system output by file and line number), scoring rules, metric definitions and the ablation profile names (`full`, `mono`, `free-json`, `dense-only`, `no-cache`, `unsanitized`). Never tune prompts or thresholds against the frozen benchmark; use the development set. The quote normalisation must be one shared function used by both `quote_verifier` and the evaluator: `normalize_quote` in `citeguard_contracts.quotes`.

The benchmark is a 180-claim suite (90 ground-truth, 90 controlled corruptions) run across a 5-axis ablation matrix (TDD §12). Each axis compares a control variant against the full system, so components such as the sanitizer, the claim cache, hybrid retrieval and constrained decoding need to be switchable per run (`ablation_profile` span attribute).
