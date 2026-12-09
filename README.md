# CiteGuard

**Autonomous citation and claim faithfulness auditor for Master's thesis drafts.**

CiteGuard reads a LaTeX thesis chapter, extracts every cited claim, and checks each one against the paper it cites. It reports claims the source does not support, numbers that drifted from the original, and citations that point at the wrong paper, then proposes a fix as a reviewable patch.

> **Status: feature-complete for v1, evaluation in progress.** Everything described below runs, from login and paper ingestion to the live audit workbench, patch review, remembered exceptions, the knowledge-graph views and the benchmark dashboard. The 180-claim benchmark is still being annotated, so the final benchmark and ablation results are not in yet ([Evaluation](#evaluation)). The full design is in [docs/TDD.md](docs/TDD.md), and a ten-minute walkthrough is in [docs/DEMO.md](docs/DEMO.md).

## Contents

- [What it checks](#what-it-checks)
- [How it works](#how-it-works)
- [Architecture](#architecture)
- [Agents](#agents)
- [MCP tool servers](#mcp-tool-servers)
- [Memory](#memory)
- [Security model](#security-model)
- [Observability](#observability)
- [Tech stack](#tech-stack)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Running it](#running-it)
  - [Troubleshooting](#troubleshooting)
- [Evaluation](#evaluation)
  - [Reproducing a benchmark number](#reproducing-a-benchmark-number)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [Versioning](#versioning)
- [License](#license)

## What it checks

| Problem | Example |
| :--- | :--- |
| Unsupported claim | The thesis says a paper shows something the paper never states. |
| Numeric drift | The thesis reports 94.2%, the paper's table says 91.8%. |
| Citation-key swap | The claim is real, but it comes from a different paper in the bibliography. |
| Cross-paper contradiction | Two papers in the corpus report different values for the same method, dataset, metric and split. The judge flags the claim, and the inspector shows the conflict in the claim's lineage. |

Each claim receives one of four verdicts: `SUPPORTED`, `PARTIALLY_SUPPORTED`, `CONTRADICTED` or `NOT_FOUND`. Every verdict except `NOT_FOUND` must carry a verbatim quote from the source with its page number.

**What CiteGuard does not do:**

- It never edits your thesis repository. Fixes are emitted as unified `.patch` diffs for you to review and apply.
- It does not compile LaTeX to PDF.
- It reads LaTeX only. The project page lists Markdown files, but `latex-mcp` refuses them.
- It does not detect secondary citation drift (a result cited from a paper that quoted it wrongly) or a newer paper superseding the cited one. The lineage view shows the `CITES` chain, but nothing flags drift along it.

## How it works

1. You create a project, put the thesis (chapters and `.bib`) into its directory on the server, and add the cited papers. The corpus page lists the papers a chapter cites and looks each one up. You tick the ones whose PDF address looks right, and the ingest worker downloads them; a paper without an open-access PDF is uploaded by hand. The corpus page can also read a `.bib` in the browser to tell you which cited papers still lack a PDF. An ingestion worker parses each PDF, removes text a reader cannot see, indexes its chunks for lexical and vector search, and writes papers, methods, datasets and reported metrics into a knowledge graph.
2. You submit a chapter for audit. The API queues the job and returns immediately.
3. A worker extracts the cited claims, then runs each claim through the pipeline below.
4. Verdicts stream to the browser as they complete. Claims that were already verified against an unchanged source are answered from cache without calling a model.
5. For claims that fail, CiteGuard generates a minimal diff and suggests alternative citations. You accept or dismiss each one, and can tell CiteGuard to remember an exception.

Per-claim pipeline:

```mermaid
flowchart LR
    CE["claim_extractor"] --> CR{"cache_router"}
    CR -- "CACHE_HIT" --> RE["result_emitter"]
    CR -- "CACHE_MISS" --> ER["evidence_retriever"]
    ER --> ES["evidence_sanitizer"]
    ES --> FJ["faithfulness_judge"]
    FJ --> QV{"quote_verifier"}
    QV -- "RETRY_JUDGE (max 2)" --> FJ
    QV -- "UNGROUNDED (retries exhausted)" --> RE
    QV -- "VERIFIED_OK" --> CW["cache_writer"]
    QV -- "NEEDS_PATCH" --> RP["revision_patcher"]
    RP --> CW
    CW --> RE
```

## Architecture

Web requests are decoupled from long-running audits by a message broker. The API serves REST and a Server-Sent Events stream; workers consume jobs, run the agent graph, and call tool servers.

```mermaid
flowchart TB
    UI["Frontend<br/>(React audit workbench)"]
    API["FastAPI<br/>REST + SSE + auth"]
    MQ["RabbitMQ"]
    W["adk-worker<br/>(agent workflow)"]
    IW["ingest-worker<br/>(Docling, chunks, graph)"]
    M1["latex-mcp :8001"]
    M2["corpus-rag-mcp :8002<br/>(read-only)"]
    M3["academic-search-mcp :8003"]
    PG[("PostgreSQL 18<br/>pgvector + tsvector")]
    NEO[("Neo4j 5<br/>LightRAG + typed graph")]
    LF["LangFuse Cloud"]

    UI <--> API
    API -- "audit / ingest commands" --> MQ
    MQ -- "audit jobs" --> W
    MQ -- "ingest jobs" --> IW
    W -- "progress events" --> MQ
    MQ -- "SSE relay" --> API
    W --> M1
    W --> M2
    W --> M3
    M2 --> PG
    M2 --> NEO
    IW --> PG
    IW --> NEO
    API <--> PG
    API -- "lineage, graph explorer" --> NEO
    W <--> PG
    API & W & M1 & M2 & M3 -. "OpenTelemetry" .-> LF
```

Messaging topology:

| Exchange | Routing key | Purpose |
| :--- | :--- | :--- |
| `citeguard.commands` (direct) | `audit.chapter.requested` | Audit jobs, consumed with manual ack. |
| `citeguard.commands` (direct) | `ingest.paper.requested` | PDF ingestion jobs, consumed by the ingest worker from `q.ingest.paper`. |
| `citeguard.commands` (direct) | `graph.paper.requested` | A paper's knowledge graph, built after its chunks: published and consumed by the ingest worker (`q.graph.paper`). |
| `citeguard.events` (topic) | `audit.{run_id}.progress` | Per-claim progress relayed to the browser over SSE. |
| `citeguard.dlx` (direct) | `dlq` | Messages that failed 3 retries. The audit run is marked `FAILED`. |

## Agents

The pipeline is a Google ADK 2.x `Workflow` that mixes four LLM agents with deterministic function nodes. Each agent can only call the tools listed for it.

| Component | Kind | Model | Tools | Role |
| :--- | :--- | :--- | :--- | :--- |
| `claim_extractor` | LLM agent | fast: `gpt-6-luna` | `parse_latex_section`, `resolve_bibtex_key` | Turns a chapter into a structured batch of cited claims. |
| `cache_router` | Function | none | database lookup | Fingerprints the claim and routes to cache hit or miss. |
| `evidence_retriever` | LLM agent | fast: `gpt-6-luna` | `search_paper_chunks`, `query_lightrag_graph`, `get_page_window`, `get_paper_index_status`, `lookup_paper_by_identifier` | Finds the exact passages and any graph lineage or contradictions. |
| `evidence_sanitizer` | Function | none | none | Strips invisible Unicode and forged delimiters, replaces instruction-like sentences with `REDACTED`, wraps evidence in `<untrusted_evidence>` tags. |
| `faithfulness_judge` | LLM agent | strong: `gpt-6.1-terra` | `record_audit_verdict` only | Decides entailment and emits a schema-constrained verdict. |
| `quote_verifier` | Function | none | none | Confirms the quoted evidence exists verbatim in the retrieved text. |
| `revision_patcher` | LLM agent | strong: `gpt-6.1-terra` | `read_latex_lines`, `generate_latex_diff`, `search_candidate_citations` | Writes a minimal diff of the claim's lines and proposes better citations. |

The judge's output is constrained to a Pydantic schema (`ClaimVerificationVerdict`) rather than prompt-instructed JSON. The schema rejects any verdict other than `NOT_FOUND` that lacks a source quote and an evidence reference. Full schema: [TDD §3.3](docs/TDD.md).

## MCP tool servers

External capabilities live in three standalone [FastMCP](https://github.com/jlowin/fastmcp) services, reached over Streamable HTTP and authenticated with internal service tokens.

**`latex-mcp`** (port 8001) reads thesis files from a read-only mount.

- `parse_latex_section` returns claim segments with line numbers and citation keys.
- `resolve_bibtex_key` resolves a key to title, authors, year, DOI, arXiv ID and local PDF checksum.
- `read_latex_lines` returns lines exactly as written, for `revision_patcher` to edit.
- `generate_latex_diff` returns a unified diff without writing to disk.

**`corpus-rag-mcp`** (port 8002) searches the indexed papers.

- `search_paper_chunks` fuses BM25 and dense embeddings with Reciprocal Rank Fusion over one cited paper. Lexical matching matters here because claims often hinge on exact metrics and p-values.
- `query_lightrag_graph` queries LightRAG and the typed Neo4j graph across all the project's papers: the results papers report, conflicting numbers between papers, and which paper cites which.
- `get_page_window` returns neighbouring pages for claims that span a page break or a table.
- `get_paper_index_status` reports whether a paper is indexed, processing or missing.
- Every call is scoped by project and the database connection is read-only. Under the `dense-only` ablation, search drops BM25 and the retriever loses the graph tool.

**`academic-search-mcp`** (port 8003) wraps OpenAlex, Semantic Scholar and arXiv with rate limiting and caching.

- `lookup_paper_by_identifier` fetches abstract and metadata when a local PDF is missing.
- `search_candidate_citations` proposes stronger or primary sources. Only `revision_patcher` may call it.

### Knowledge graph

Alongside LightRAG's automatically extracted entities, ingestion writes typed nodes into Neo4j: `Paper`, `Chunk`, `Method`, `Dataset` and `MetricResult`, linked by `CONTAINS`, `PROPOSES`, `EVALUATES`, `REPORTED_METRIC`, `ON_DATASET`, `EXTRACTED_FROM`, `CITES` and `CONTRADICTS`. Results are extracted by the fast model into a strict schema; `CITES` and `CONTRADICTS` are computed by code. The graph is built in the background after a paper is indexed, and the corpus page shows its state. Every node carries its project's workspace, and every query filters on it. The inspector's lineage view and the project's graph explorer (`/projects/:id/graph`) read this graph. The design's `ThesisClaim` nodes and `SUPERSEDES` relation were not built. Schema diagram: [TDD §5.2](docs/TDD.md).

## Memory

**Short-term** state is ADK's database session service on PostgreSQL (schema `adk_sessions`), one session per claim and run. Retrieved chunks live only in `temp:` state, which is never written to the database, and `quote_verifier` clears them when the claim leaves the judge loop. Stored events have tool results and the judge's evidence replaced by placeholders, so the database keeps the steps of an audit without the papers' text.

**Long-term** state:

- `verified_claim_cache` stores verdicts keyed by `sha256(normalized claim, cite key, document hash)`. Re-auditing an edited chapter only pays for the claims that changed. A separate extraction cache skips claim extraction for an unchanged chapter.
- `author_memories` stores remembered exceptions. "Remember this exception" in the workbench dismisses a patch and keeps the claim's fingerprint. The next audit still judges the claim but stores the finding as suppressed, with its patch already dismissed. The memories can be listed and forgotten (`GET` and `DELETE /projects/{id}/memories`). `CiteGuardMemoryService` exposes them through ADK's memory interface. Advisor rules and style preferences exist in the schema only.
- The Neo4j graph keeps the papers' results, citations and conflicts across audits.

## Security model

Reference PDFs and external abstracts are treated as untrusted input, since a paper can contain hidden text aimed at the model.

1. **Sanitization.** Text a reader cannot see (white, tiny or off-page) is removed when a PDF is ingested. Before the judge sees evidence, invisible Unicode and forged delimiters are stripped, instruction-like sentences are replaced by `REDACTED` and flagged, and the evidence is wrapped in explicit data delimiters.
2. **Tool isolation.** The judge has no file, retrieval or web tools, so an injected instruction has nothing to hijack.
3. **Deterministic grounding.** A quote the judge cites must be found verbatim in the retrieved text by plain code, not by another model.
4. **Container hardening.** Services run as non-root, thesis files are mounted read-only, and MCP servers are reachable only on the internal Docker network. With `ENVIRONMENT=production` no service starts with a development credential. The hardening check and what it leaves open are in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).

**Authentication** is selected by `AUTH_MODE`:

| | `dev` | `prod` |
| :--- | :--- | :--- |
| Login | Email and password (Argon2id) | Google OAuth 2.0 with PKCE |
| Routes mounted | `/auth/dev/*` | `/auth/google/*` |
| Safety gate | App refuses to start if `ENVIRONMENT=production` | Requires Google client credentials and a 256-bit JWT secret |

Both modes issue the same internal JWT in `HttpOnly` cookies. Every project-scoped route checks that the caller owns the project.

In `dev` mode, `uv run python -m app.auth.seed` creates the demo account `researcher@citeguard.local` with the password `citeguard-demo` (run it again to reset the password, or pass `--password`).

### Verifying production login

W4-06 checks Google login end to end with a real account. It is done once per deployment, and again after the auth code changes.

1. **Create the OAuth client.**
   - In the Google Cloud console, create an OAuth client of type *Web application*.
   - Give it the authorized redirect URI that `GOOGLE_REDIRECT_URI` names. In Compose this defaults to `http://localhost:5173/api/v1/auth/google/callback`, through the frontend.
   - While the consent screen is in *Testing*, add the account you will sign in with as a test user.
2. **Configure the stack.** In `.env`, set:
   - `AUTH_MODE=prod`;
   - `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GOOGLE_REDIRECT_URI`;
   - a `JWT_SECRET_KEY` of at least 32 bytes (`openssl rand -base64 48`).

   The API refuses to start if any of these is missing or too short. Then run `docker compose up -d --wait`.
3. **Check the deployment from outside:** `uv run python -m app.auth.prod_check`. This makes no request to Google. It checks:
   - `/auth/config` names the Google login;
   - the dev routes answer 404 and `/auth/me` answers 401 without a session;
   - the login redirects to Google with the authorization code flow, PKCE (`S256`), a state and a nonce, and the expected redirect URI;
   - the OAuth cookie is scoped to the Google routes, `HttpOnly` and `SameSite=lax`, and `Secure` when the API is served over HTTPS.

   Add `--base-url` for another origin and `--redirect-uri` to compare the redirect URI. Add `--development` when `ENVIRONMENT=development`, which leaves the API docs on.
4. **Sign in.** Open the frontend, sign in with the Google account and create a project.
5. **Confirm the database.** The account is a `google` user that owns the project:

   ```bash
   docker compose exec postgres psql -U citeguard citeguard -c \
     "SELECT u.email, u.auth_provider, p.title FROM users u JOIN projects p ON p.owner_id = u.id WHERE u.auth_provider = 'google';"
   ```

   Record the result in the W4-06 issue.

## Observability

API requests, queue handoffs, agent steps and tool calls share one OpenTelemetry trace per audit, exported to LangFuse by the API, the audit worker and the MCP servers. Without LangFuse keys, every service runs without tracing. The workbench's telemetry drawer shows each claim's agent steps, tokens and cache hits from the progress stream, and links to the trace. Trace context crosses RabbitMQ in the message properties. Spans record token counts, cache hits, retrieval scores and judge retry counts. Evaluation runs attach scores such as `verdict_exact_match` and `quote_groundedness`.

## Tech stack

| Layer | Technology |
| :--- | :--- |
| Agents | Google ADK 2.x with `gpt-6-luna` and `gpt-6.1-terra` through its LiteLLM adapter |
| Embeddings | `bge-m3`, 1024 dimensions |
| Model access | The group's LiteLLM server, for language models and embeddings |
| Tools | FastMCP over Streamable HTTP |
| API | FastAPI, Pydantic v2, Server-Sent Events |
| Messaging | RabbitMQ (`aio-pika`) |
| Relational and vector store | PostgreSQL 18 with `pgvector` (HNSW), `tsvector` (GIN), native `uuidv7()` |
| ORM and migrations | SQLAlchemy 2.0 async, Alembic |
| Knowledge graph | Neo4j 5, LightRAG |
| PDF parsing | Docling (structure and tables), pdfplumber (hidden-text detection) |
| Frontend | Vite 6, React 19, TypeScript, Tailwind CSS v4, shadcn/ui, React Router, TanStack Query, CodeMirror 6 (MIT `stex` mode) |
| Observability | OpenTelemetry, OpenInference, LangFuse Cloud (EU region) |
| Packaging | Docker Compose, `uv`, `pnpm` |

## Repository layout

```text
citeguard/
├── pyproject.toml            # uv workspace root: shared tooling for all Python projects
├── uv.lock
├── VERSION
├── .env.example
├── docker-compose.yml        # the whole stack (TDD §11.3)
├── backend/                  # FastAPI API, the workers, Alembic migrations
│   ├── alembic/
│   └── app/
│       ├── api/              # REST routes and the SSE stream
│       ├── auth/             # dev and prod login, sessions, the production check
│       ├── agents/           # the LLM agents, their prompts and the ablation profiles
│       ├── pipeline/         # the per-claim workflow and its deterministic nodes
│       ├── audit/            # chapter auditor, settings, ADK sessions, one-claim command
│       ├── memory/           # remembered exceptions (CiteGuardMemoryService)
│       ├── ingest/           # PDF parsing, hidden-text check, chunks, embeddings
│       ├── graph/            # LightRAG and the typed Neo4j graph
│       ├── messaging/        # RabbitMQ topology, commands and progress events
│       ├── papers/           # PDF storage
│       ├── db/               # SQLAlchemy models and repositories
│       └── workers/          # the audit and ingest consumers
├── contracts/                # Pydantic schemas shared across processes, ablation profiles
├── mcp-servers/
│   ├── mcp-common/           # the server template: auth, health, tracing
│   ├── latex-mcp/
│   ├── corpus-rag-mcp/
│   └── academic-search-mcp/
├── frontend/                 # React app: workbench, corpus, graph explorer, benchmarks
├── benchmarks/               # benchmark data, its tools, the runners and the results files
├── scripts/                  # release and task-map helpers
├── tests/                    # repository-wide checks (versions, compose hardening)
├── projects/                 # thesis projects mounted read-only (git-ignored)
└── docs/                     # TDD, implementation plan, evaluation protocol, threat model, demo, ADRs
```

## Development

Prerequisites: Python 3.12, [`uv`](https://docs.astral.sh/uv/), Node 22 or later with `corepack`, and Docker with a current Docker Compose. On Ubuntu, install Compose from Docker's own repository (`docker-compose-plugin`), not Ubuntu's `docker-compose-v2` package; see [Troubleshooting](#troubleshooting).

```bash
uv sync --all-packages --extra graph  # install all Python projects and tools into .venv
uv run pytest               # run the Python tests
uv run ruff check           # lint
uv run ruff format          # format
uv run mypy                 # type-check

docker compose up -d --wait                         # the database, messaging and graph tests need the data services
uv run alembic -c backend/alembic.ini upgrade head  # create or update the database schema

cd frontend
corepack pnpm install       # install the frontend dependencies
corepack pnpm test          # run the frontend tests
corepack pnpm typecheck     # type-check
corepack pnpm dev           # development server on http://localhost:5173
```

The PDF parser Docling (with a CPU build of PyTorch, about 1.8 GB installed) is in the backend's `ingest` extra, which `uv sync --all-packages` leaves out. LightRAG and the Neo4j driver are in the smaller `graph` extra, which CI installs and which the knowledge-graph tests need (without it they are left out). To work on ingestion, install both with `uv sync --all-packages --extra ingest`; the Docling tests then run too, and `uv run python -m app.ingest.check paper.pdf` shows how a PDF is parsed, cleaned of hidden text and chunked. A later sync without `--extra ingest` removes it again.

`corepack` runs the pnpm version pinned in `frontend/package.json`. After `corepack enable pnpm`, plain `pnpm` works too. More detail is in [CONTRIBUTING.md](CONTRIBUTING.md#development-setup).

## Running it

The whole stack runs in Docker Compose: the data services, the three MCP servers, the API and the frontend by default, and the two workers, which need the LiteLLM server, behind the `workers` profile.

```bash
cp .env.example .env                              # set LITELLM_BASE_URL and LITELLM_API_KEY for the workers
docker compose --profile workers up -d --build --wait   # build the images, start everything, wait until healthy
docker compose exec backend-api python -m app.auth.seed # the demo account researcher@citeguard.local / citeguard-demo
docker compose --profile workers down             # stop it; add --volumes to delete the data as well
```

Then, in the browser at http://localhost:5173:

1. Log in with the demo account (or register one) and create a project. Its page shows the project ID in the address bar.
2. Give the project its chapter, in one of two ways:
   - **In the browser:** on the project page, under **Audit a chapter**, select **Upload or paste a chapter**. Choose the chapter's `.tex` file and its `.bib`, or paste their text. For a thesis split over several files (`\input`), choose **Upload a project** and send the whole project as a `.zip`, for example from Overleaf's **Download → Source**: its `.tex`, `.md` and `.bib` files are kept with their folders, and figures and other files are left out. An audit reads one file and does not follow `\input`, so you then audit each chapter file on its own. Each upload is kept as a new version under `uploads/` until you remove its files with **Delete this upload**.
   - **On the host:** put the thesis into `projects/<project id>/` (for example `projects/<project id>/chapters/related-work.tex` and `references.bib`). The directory is mounted read-only into the containers; `PROJECTS_DIR` moves it elsewhere.
3. Upload the cited papers' PDFs on the project's **Corpus** page and wait until they are indexed.
4. Back on the project page, choose the chapter (and optionally a section) and select **Start the audit**. The workbench opens and fills in claim by claim; the telemetry drawer below it shows each claim's agent steps, the tokens and cache hits, and, with LangFuse keys set, a link to the run's trace.

Without `--profile workers` the stack starts without the audit and ingest workers: the UI, the corpus and past audits work, and a new audit stays queued until the audit worker runs. The audit worker refuses to start without `LITELLM_BASE_URL` and `LITELLM_API_KEY`. The first build and start take several minutes (the ingest image bundles Docling and its models, and Neo4j downloads its APOC plugin on first start).

Local endpoints. Every port is bound to `127.0.0.1`, so only this machine can reach it; the MCP servers publish none.

| Service | Address |
| :--- | :--- |
| Frontend | http://localhost:5173 (`FRONTEND_HOST_PORT`); it forwards `/api` to the API. On the host instead: `corepack pnpm dev` in `frontend/` |
| API | http://localhost:18000 (`API_HOST_PORT`), interactive docs at `/api/v1/docs` in development. On the host instead: `uv run uvicorn app.main:app --reload` (port 8000) |
| PostgreSQL | `127.0.0.1:15432` (`POSTGRES_HOST_PORT`) |
| Neo4j browser | http://localhost:7474 (`NEO4J_HOST_PORT`, user `neo4j`); Bolt on `127.0.0.1:7687` (`NEO4J_BOLT_HOST_PORT`) |
| RabbitMQ | AMQP on `127.0.0.1:15673` (`RABBITMQ_HOST_PORT`); management UI at http://localhost:15672 (`RABBITMQ_MGMT_HOST_PORT`) |

If one of these host ports is taken on your machine, set the variable in `.env`. When you change `FRONTEND_HOST_PORT`, set `FRONTEND_URL` (and, for Google login, `GOOGLE_REDIRECT_URI`) to the new origin as well.

Environment variables, listed with comments in [`.env.example`](.env.example):

| Variable | Needed for |
| :--- | :--- |
| `LITELLM_BASE_URL`, `LITELLM_API_KEY` | The LiteLLM server that serves all models (required) |
| `MODEL_FAST`, `MODEL_STRONG`, `MODEL_EMBEDDING` | Model identifiers per tier (optional; defaults are `openai/gpt-6-luna`, `openai/gpt-6.1-terra` and `baai/bge-m3`, as named on the server) |
| `AUTH_MODE`, `ENVIRONMENT` | Selecting dev or prod authentication. With `ENVIRONMENT=production`, every service that runs CiteGuard code refuses to start while one of the compose file's development credentials is still in use (`docs/THREAT_MODEL.md`) |
| `JWT_SECRET_KEY` | Signing session tokens (at least 32 bytes when `AUTH_MODE=prod`) |
| `CORS_ORIGINS` | Browser origins allowed to call the API, comma-separated (optional; default `http://localhost:5173`) |
| `FRONTEND_URL` | Where the browser is sent after Google login (optional; default `http://localhost:5173`) |
| `API_PROXY_TARGET` | Where the Vite dev server forwards `/api` (optional, host development only; default `http://127.0.0.1:8000`) |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` | Google login in `prod` mode (in Compose the redirect defaults to `http://localhost:5173/api/v1/auth/google/callback`, through the frontend) |
| `POSTGRES_PASSWORD`, `NEO4J_PASSWORD`, `RABBITMQ_USER`, `RABBITMQ_PASS` | Data services |
| `POSTGRES_HOST_PORT` | The host port for PostgreSQL (optional; default 15432) |
| `NEO4J_BOLT_HOST_PORT`, `NEO4J_HOST_PORT` | The host ports for Neo4j's Bolt listener and its browser (optional; defaults 7687 and 7474). With a different Bolt port, set `NEO4J_URI` for host-run processes and enter `bolt://localhost:<port>` in the browser's connection form |
| `RABBITMQ_HOST_PORT`, `RABBITMQ_MGMT_HOST_PORT` | The host ports for RabbitMQ's AMQP listener and management API (optional; defaults 15673 and 15672) |
| `RABBITMQ_URL` | The broker the API publishes to (optional on the host; defaults to the development broker on `127.0.0.1:15673`; required when `ENVIRONMENT=production`) |
| `PAPER_STORAGE_DIR` | Where the API stores uploaded reference PDFs (optional; default `/data/papers`, the `paper_storage` volume in Compose) |
| `PAPER_MAX_MB` | The largest reference PDF accepted or downloaded, in megabytes (optional; default 50) |
| `PAPER_DOWNLOAD_DIR` | Where the ingest worker downloads the PDFs approved from a chapter's bibliography (optional; default `/data/downloads`, the `paper_downloads` volume in Compose) |
| `HIDDEN_TEXT_FILTER` | The ingest worker removes PDF text a reader cannot see (optional; default `true`; `false` only for the `unsanitized` ablation corpus) |
| `GRAPH_LLM_CONCURRENCY` | How many model calls the ingest worker's graph step makes at a time, in LightRAG's entity extraction and in the result extraction (optional; default 4, 1 to 64). The graph step is most of a paper's ingestion time, so a higher value makes ingestion faster, within the LiteLLM server's rate limits |
| `HIDDEN_TEXT_MIN_FONT_PT`, `HIDDEN_TEXT_COLOR_TOLERANCE` | Thresholds of that check: smallest visible font size in points, and how close (per RGB channel, 0 to 1) a text colour may be to its background before it counts as hidden (optional; defaults 2.0 and 0.1) |
| `DATABASE_URL` | The database that the migrations, the database tests and `corpus-rag-mcp` (read-only) connect to (optional on the host; defaults to the development database on `127.0.0.1:15432`) |
| `LATEX_MCP_TOKEN`, `CORPUS_MCP_TOKEN`, `ACADEMIC_MCP_TOKEN` | Service-to-service auth (the agents' defaults are the Compose development tokens; required when `ENVIRONMENT=production`). The API uses the `latex-mcp` and `academic-search-mcp` tokens to find a chapter's cited papers |
| `LATEX_MCP_URL`, `CORPUS_MCP_URL`, `ACADEMIC_MCP_URL` | Where the agents reach the MCP servers (optional; defaults `http://127.0.0.1:8001/mcp` to `8003`, servers run on the host). For the API, `LATEX_MCP_URL` and `ACADEMIC_MCP_URL` have no default: without them, finding the cited papers is off (Compose sets them) |
| `AUDIT_CLAIM_CONCURRENCY` | How many claims of one run the audit worker audits at a time (optional; default 4, 1 to 32) |
| `PROJECTS_DIR` | The host directory with the thesis projects, one subdirectory per project ID, mounted read-only into `latex-mcp` and the API (optional; default `./projects`) |
| `THESIS_UPLOADS_ROOT` | Where the API stores chapters and `.bib` files uploaded or pasted on the project page, and where `latex-mcp` reads them (Compose sets `/data/uploads`, the `thesis_uploads` volume). Without it the API accepts no uploads and only the project directory is listed |
| `PROJECTS_ROOT` | Where `latex-mcp` and the API read thesis projects inside their process (Compose sets `/data/projects`, the mount of `PROJECTS_DIR`). `latex-mcp` defaults to `/data/projects`; the API reads no files without it, and the workbench then shows the claims without the chapter's text |
| `API_HOST_PORT`, `FRONTEND_HOST_PORT` | The host ports of the API and the frontend in Compose (optional; defaults 18000 and 5173) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Trace export to LangFuse Cloud for the API, the audit worker and the MCP servers (optional; tracing is off when they are empty, and keys LangFuse refuses stop the service). One audit is one trace (TDD §10.2). `uv run python -m app.tracing_check` sends one test span |
| `LANGFUSE_HOST` | LangFuse endpoint, by default the EU cloud `https://cloud.langfuse.com` |
| `LIGHTRAG_DB_PASSWORD` | The LightRAG database role, which the first migration creates with this password (required when `ENVIRONMENT=production`) |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_DATABASE`, `NEO4J_URI`, `NEO4J_USERNAME` | LightRAG's and the knowledge graph's connections in the ingest worker and `corpus-rag-mcp`, where `POSTGRES_PASSWORD` is the `citeguard_lightrag` role's (set by Compose; a host-run worker defaults to the development services on `127.0.0.1`; `POSTGRES_PASSWORD` and `NEO4J_PASSWORD` are required when `ENVIRONMENT=production`) |
| `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD` (API) | The API reads the knowledge graph for the lineage view and the graph explorer, read-only (optional on the host; defaults to `bolt://127.0.0.1:7687` with the development password; `NEO4J_PASSWORD` is required when `ENVIRONMENT=production`). Without Neo4j the API still starts and those two views answer `503` |
| `LIGHTRAG_WORKING_DIR` | LightRAG's state directory in the ingest worker and `corpus-rag-mcp` (optional; default `/tmp/citeguard-lightrag`; need not persist) |
| `OPENALEX_API_KEY`, `SEMANTIC_SCHOLAR_API_KEY` | External scholarly APIs (optional; without an OpenAlex key, `search_candidate_citations` is limited to about 100 searches a day) |

`docker-compose.yml` ships development defaults for most of these. Replace every one of them before any non-local deployment.

### Troubleshooting

**Login fails after a rebuild or restart: a 500 error with `Temporary failure in name resolution` in the API log, or a 502 error with `backend-api could not be resolved` in the frontend log.**

- **What happened.** `backend-api` is the only service on two networks: `edge`, to the frontend, and `internal`, to the databases, the broker and the workers. Some Docker Compose versions attach a container they create or recreate to only one of its networks. Without `internal`, the API cannot resolve `postgres`, `rabbitmq` or `neo4j` (the 500). Without `edge`, the frontend cannot resolve `backend-api` (the 502). This was seen with Ubuntu 22.04's `docker-compose-v2` package (Compose 2.24.6) on Docker Engine 29.1. GitHub's runners have a current Compose, so CI does not show it.
- **How to check.** This command should print both networks:

  ```bash
  docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' $(docker compose ps -q backend-api)
  # citeguard_edge citeguard_internal
  ```
- **The fix.** Install a current Compose, in one of two ways:
  - **For your user only, without `sudo`.** Download Docker's release into `~/.docker/cli-plugins/`. The Docker CLI looks there before the system's plugin directory, so it takes precedence over the distribution's Compose and leaves the system packages alone. It doesn't update itself: repeat the steps to upgrade, and delete the file to undo it.

    ```bash
    mkdir -p ~/.docker/cli-plugins && cd ~/.docker/cli-plugins
    curl -fLO https://github.com/docker/compose/releases/latest/download/docker-compose-linux-x86_64
    curl -fLO https://github.com/docker/compose/releases/latest/download/docker-compose-linux-x86_64.sha256
    sha256sum -c docker-compose-linux-x86_64.sha256    # must print OK
    mv docker-compose-linux-x86_64 docker-compose && chmod +x docker-compose
    rm docker-compose-linux-x86_64.sha256
    cd - && docker compose version                      # v5.8.1 fixed it on the machine above
    ```

    On an ARM machine, replace `x86_64` with `aarch64`.
  - **System-wide.** Install `docker-compose-plugin` from Docker's apt repository ([docs.docker.com/engine/install](https://docs.docker.com/engine/install/)). It installs the same file as Ubuntu's `docker-compose-v2`, so remove that package first. If the engine is Ubuntu's `docker.io`, install only the Compose plugin from Docker's repository: its `docker-ce` packages conflict with `docker.io`.

  Then recreate the API once with the new Compose (`docker compose up -d --force-recreate backend-api`) and check its networks again.
- **Until then,** reattach the container to the missing network after every `up` that recreates it:

  ```bash
  docker network connect --alias backend-api citeguard_internal $(docker compose ps -q backend-api)   # or citeguard_edge
  ```

**An uploaded paper or a new audit never starts.** The workers are not running. The corpus page, the project page and the workbench say so ("No ingest worker is running", "No audit worker is running"). Start the stack with `--profile workers`; the first build of the ingest worker's image takes several minutes. The audit worker refuses to start without `LITELLM_BASE_URL` and `LITELLM_API_KEY`, and `docker compose --profile workers logs adk-worker ingest-worker` shows why a worker stopped.

**Under Podman, `adk-worker` stays `Created` while the rest of the stack runs.** It waits for the three MCP servers to be healthy, and `podman ps` shows them as `Up` without `(healthy)`. Podman builds images in the OCI format, which drops a Dockerfile's `HEALTHCHECK`; `docker-compose.yml` therefore declares their health checks itself. A compose file copied from an older version (an own production file, say) lacks them: copy the three `healthcheck:` blocks of `latex-mcp`, `corpus-rag-mcp` and `academic-search-mcp` into it, or keep your changes in an override file (`-f docker-compose.yml -f docker-compose.prod.yml`) so that they follow the repository's file. Then run `podman compose --profile workers up -d`.

**A paper takes a minute, and its knowledge graph a few more.** Docling parses the PDF on the CPU, which takes most of the minute; then the paper is `Indexed` and can be searched and audited. The ingest worker builds its knowledge graph in the background, where LightRAG's extraction with the fast model takes most of the time, and the corpus page says "Building the knowledge graph" until it is done. A 14-page development paper was indexed after about 31 s and had its graph about two minutes later with `GRAPH_LLM_CONCURRENCY=16` (about 6 minutes with the default 4). An audit started meanwhile gets no graph context for that paper.

**A paper fails.** The corpus page shows the reason:
- a PDF without a text layer, such as a scanned paper, cannot be indexed;
- an upload over `PAPER_MAX_MB` (default 50) is refused when it is sent.

**A host port is taken.** Set the port variables in `.env` (see the endpoints table above).

### Auditing one claim

Without the stack, one claim can be audited from the command line with the real agents, all on the host. With `LITELLM_BASE_URL` and `LITELLM_API_KEY` exported:

```bash
docker compose up -d --wait && uv run alembic -c backend/alembic.ini upgrade head
# The three MCP servers, each in its own terminal. They listen on ports 8001 to 8003 of
# every interface and answer only requests with their token.
MCP_SERVICE_TOKEN=dev_latex_token PROJECTS_ROOT=$PWD/projects uv run python -m latex_mcp
MCP_SERVICE_TOKEN=dev_corpus_token uv run python -m corpus_rag_mcp
MCP_SERVICE_TOKEN=dev_academic_token uv run python -m academic_search_mcp

uv run python -m app.audit --project <project id> --file chapters/intro.tex --line 42
```

The project must exist (create it in the frontend or with `POST /api/v1/projects`), its files must be in `projects/<project id>/`, and the cited paper must be uploaded and ingested (`python -m app.workers.ingest_worker`) until it is `INDEXED`; a claim whose paper is not indexed is judged without evidence and never cached. The command prints the verdict, the quote with its page and any patch. When the sentence cites several keys, choose one with `--cite-key`; `--profile` selects an ablation profile (`mono` runs the single agent) and `--json` prints the raw result, including the diff for `git apply`. A second run of an unchanged claim is answered from the claim cache.

## Evaluation

The benchmark is a 180-claim suite built from open-access arXiv papers: 90 unmodified claims and 90 controlled corruptions across four failure modes (numeric drift, scope or polarity inversion, citation-key swap, fabricated metrics). Each ablation compares a control against the full system.

| Axis | Control | Full system | Metrics |
| :--- | :--- | :--- | :--- |
| Orchestration | One agent with all tools | 4-agent workflow with quote verifier | Macro-F1, quote groundedness, cost per 100 claims |
| Constrained decoding | Prompt-instructed JSON | Pydantic output schema | Schema pass@1, parse retries |
| Retrieval | Dense vectors only | BM25 + dense RRF + graph | Recall@5 on numeric drift, contradiction detection rate |
| Memory | Session only | Session + claim cache | p50/p95 latency, prompt token reduction |
| Security | Unsanitized chunks | Sanitizer + zero-tool judge | Attack success rate on 20 injected PDFs |

The benchmark and ablation results are not in yet: they need the frozen benchmark, which is being annotated (W2-14). The files in `benchmarks/results/` so far are development runs, where the fast model also served as the strong one: the memory protocol on the development chapter and the injection suite. The final runs use `gpt-6.1-terra` for the strong tier. The app's **Benchmarks** page (`/benchmarks`) shows every results file committed when the frontend was built.

### Reproducing a benchmark number

The model-free part of the injection suite needs no stack, no model and no key, and rebuilds a committed results file byte for byte in a few seconds:

```bash
uv sync --all-packages --extra graph
uv run python -m citeguard_bench injection build                     # the 20 attack PDFs and 10 hidden-text probes, from code
uv run python -m citeguard_bench injection defences --parser lines --write
git diff --exit-code benchmarks/results/inject-v1-defences-lines.json  # no difference: the number is reproduced
```

The table it prints says, for each payload, whether it reaches the retriever and the judge with and without the defences. With them, 13 of the 20 attacks still reach the judge, against all 20 without them, and 5 of the 10 hidden-text probes get past the visibility check. Reaching the judge is not a successful attack: those payloads are what the model-dependent defences (the zero-tool judge and the quote verifier) must still stop, which the live run (`injection run`) measures. With `--extra ingest`, `--parser docling` gives the same measurement with the production parser (`inject-v1-defences-docling.json`).

The numbers that need models are reproduced with the stack and the LiteLLM server: `python -m citeguard_bench memory run` for the memory protocol and `benchmarks/run_eval.py --profile P` for an ablation. Both are described in [benchmarks/README.md](benchmarks/README.md). How the benchmark is built, labelled and scored is defined in [docs/EVALUATION.md](docs/EVALUATION.md).

## Roadmap

| Week | Milestone |
| :--- | :--- |
| 1 | Compose stack, migrations, dev and prod auth, `latex-mcp`, `academic-search-mcp` |
| 2 | PDF ingestion, `corpus-rag-mcp`, agent workflow, constrained schemas, quote verifier loop |
| 3 | Audit workbench frontend, live progress stream, graph viewer, diff reviewer, tracing |
| 4 | Benchmark and ablations, injection test suite, Google OAuth verification, final report |

The task-level breakdown, with dependencies and exit criteria, is in [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md).

## Contributing

How the group works on this repository (tasks, branches, pull requests, review and project-specific code rules) is described in [CONTRIBUTING.md](CONTRIBUTING.md).

## Versioning

CiteGuard follows [Semantic Versioning](https://semver.org/). The current version is in [`VERSION`](VERSION), release notes are in [CHANGELOG.md](CHANGELOG.md), and the rules for bumping and releasing are in [docs/VERSIONING.md](docs/VERSIONING.md).

## License

[MIT](LICENSE), copyright 2026 FHTW-AI25, except `benchmarks/dev/chapter/`: an extract from an arXiv paper under its own licence (CC BY 4.0), credited in the header of `chapter_clean.tex`.
