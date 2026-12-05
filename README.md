# CiteGuard

**Autonomous citation and claim faithfulness auditor for Master's thesis drafts.**

CiteGuard reads a thesis chapter (`.tex` or `.md`), extracts every cited claim, and checks each one against the paper it cites. It reports claims the source does not support, numbers that drifted from the original, and citations that point at the wrong paper, then proposes a fix as a reviewable patch.

> **Status: scaffold.** The design is complete and the repository scaffold exists (Python workspace, frontend project, tooling), together with the database schema and its migrations. No feature described below is implemented yet. See [docs/TDD.md](docs/TDD.md) for the full design and [Roadmap](#roadmap) for the build plan.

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
- [Evaluation](#evaluation)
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
| Secondary citation drift | Paper B is cited for a result that originated in Paper A and was distorted on the way. |
| Cross-paper contradiction | Two cited papers report conflicting numbers on the same benchmark, or a newer paper refutes the cited one. |

Each claim receives one of four verdicts: `SUPPORTED`, `PARTIALLY_SUPPORTED`, `CONTRADICTED` or `NOT_FOUND`. Every verdict except `NOT_FOUND` must carry a verbatim quote from the source with its page number.

**What CiteGuard does not do:**

- It never edits your thesis repository. Fixes are emitted as unified `.patch` diffs for you to review and apply.
- It does not compile LaTeX to PDF.

## How it works

1. You create a project and upload your reference PDFs and `.bib` file. An ingestion worker parses each PDF, indexes its chunks for lexical and vector search, and writes papers, methods, datasets and reported metrics into a knowledge graph.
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
    W["ADK worker<br/>(agent workflow)"]
    M1["latex-mcp :8001"]
    M2["corpus-rag-mcp :8002"]
    M3["academic-search-mcp :8003"]
    PG[("PostgreSQL 18<br/>pgvector + tsvector")]
    NEO[("Neo4j 5<br/>LightRAG graph")]
    LF["LangFuse Cloud"]

    UI <--> API
    API -- "publish job" --> MQ
    MQ -- "audit / ingest" --> W
    W -- "progress events" --> MQ
    MQ -- "SSE relay" --> API
    W --> M1
    W --> M2
    W --> M3
    M2 <--> PG
    M2 <--> NEO
    API <--> PG
    W <--> PG
    W -- "OpenTelemetry" --> LF
```

Messaging topology:

| Exchange | Routing key | Purpose |
| :--- | :--- | :--- |
| `citeguard.commands` (direct) | `audit.chapter.requested` | Audit jobs, consumed with manual ack. |
| `citeguard.commands` (direct) | `ingest.paper.requested` | PDF ingestion jobs. |
| `citeguard.events` (topic) | `audit.{run_id}.progress` | Per-claim progress relayed to the browser over SSE. |
| `citeguard.dlx` (direct) | `dlq` | Messages that failed 3 retries. The audit run is marked `FAILED`. |

## Agents

The pipeline is a Google ADK 2.x `Workflow` that mixes four LLM agents with deterministic function nodes. Each agent can only call the tools listed for it.

| Component | Kind | Model | Tools | Role |
| :--- | :--- | :--- | :--- | :--- |
| `claim_extractor` | LLM agent | fast: `gpt-6-luna` | `parse_latex_section`, `resolve_bibtex_key` | Turns a chapter into a structured batch of cited claims. |
| `cache_router` | Function | none | database lookup | Fingerprints the claim and routes to cache hit or miss. |
| `evidence_retriever` | LLM agent | fast: `gpt-6-luna` | `search_paper_chunks`, `query_lightrag_graph`, `get_page_window`, `get_paper_index_status`, `lookup_paper_by_identifier` | Finds the exact passages and any graph lineage or contradictions. |
| `evidence_sanitizer` | Function | none | none | Strips hidden text and injection attempts, wraps evidence in `<untrusted_evidence>` tags. |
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
- `get_page_window` returns neighbouring pages for claims that span a page break or a table, and `get_paper_index_status` says whether a paper is indexed.
- Every call is scoped by project and the database connection is read-only.
- `get_paper_index_status` reports whether a paper is indexed, processing or missing.

**`academic-search-mcp`** (port 8003) wraps OpenAlex, Semantic Scholar and arXiv with rate limiting and caching.

- `lookup_paper_by_identifier` fetches abstract and metadata when a local PDF is missing.
- `search_candidate_citations` proposes stronger or primary sources. Only `revision_patcher` may call it.

### Knowledge graph

Alongside LightRAG's automatically extracted entities, ingestion writes typed nodes into Neo4j: `Paper`, `Method`, `Dataset`, `MetricResult`, `Chunk` and `ThesisClaim`, linked by relations such as `CITES`, `REPORTED_METRIC`, `ON_DATASET`, `CONTRADICTS` and `SUPERSEDES`. This is what lets CiteGuard trace a number back to its primary source and spot conflicting results across the bibliography. Schema diagram: [TDD §5.2](docs/TDD.md).

## Memory

**Short-term** state lives in ADK's `DatabaseSessionService` on PostgreSQL. Retrieved chunks are held in temporary turn state and cleared once the quote is verified. Interactive discussion in the patch panel keeps the last 6 turns verbatim plus a rolling summary.

**Long-term** state is served by a custom `CiteGuardMemoryService`:

- `verified_claim_cache` stores verdicts keyed by `sha256(normalized claim, cite key, document hash)`. Re-auditing an edited chapter only pays for the claims that changed.
- `author_memories` stores advisor rules, style preferences and false-positive suppressions as embeddings.
- The Neo4j graph persists paper and claim lineage across chapters.

## Security model

Reference PDFs and external abstracts are treated as untrusted input, since a paper can contain hidden text aimed at the model.

1. **Sanitization.** Zero-width characters and hidden PDF text layers are removed, instruction-like strings are flagged, and evidence is wrapped in explicit data delimiters.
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

API requests, queue handoffs, agent steps and tool calls share one OpenTelemetry trace per audit, exported to LangFuse. Trace context crosses RabbitMQ in the message properties. Spans record token counts, cache hits, retrieval scores and judge retry counts. Evaluation runs attach scores such as `verdict_exact_match` and `quote_groundedness`.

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
| Frontend | Vite 6, React 19, TypeScript, Tailwind CSS v4, shadcn/ui, CodeMirror, TanStack Query |
| Observability | OpenTelemetry, OpenInference, LangFuse Cloud (EU region) |
| Packaging | Docker Compose, `uv`, `pnpm` |

## Repository layout

```text
citeguard/
├── pyproject.toml            # uv workspace root: shared tooling for all Python projects
├── uv.lock
├── VERSION
├── .env.example
├── backend/                  # FastAPI API, ADK worker, Alembic migrations
│   └── app/
│       ├── api/              # REST, SSE, auth strategies
│       ├── agents/           # Workflow, agents, function nodes, memory service
│       ├── db/               # SQLAlchemy models
│       └── workers/          # RabbitMQ consumers (audit, ingestion)
├── mcp-servers/
│   ├── latex-mcp/
│   ├── corpus-rag-mcp/
│   └── academic-search-mcp/
├── frontend/                 # React audit workbench
├── benchmarks/               # Benchmark data, its validator, the corruption generator, and later the ablation runner
├── docs/                     # TDD, implementation plan, evaluation protocol, ADRs
└── docker-compose.yml
```

The scaffold exists: the Python workspace, the Python packages and the frontend project are in place with their tooling. `backend/` has the database models, the migrations, authentication, the projects API, the reference paper upload and the RabbitMQ topology; the frontend has the login and project pages and the audit workbench, which renders recorded data for now (`/dev/workbench` in the development server). `docker-compose.yml` starts the data services only. `benchmarks/` has the data format, its validator and the corpus fetch script ([annotator guide](benchmarks/README.md)); the data itself is still empty. The other subdirectories of `backend/app/` do not exist yet.

## Development

Prerequisites: Python 3.12, [`uv`](https://docs.astral.sh/uv/), Node 22 or later with `corepack`, and Docker with Compose.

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
2. Put the thesis into `projects/<project id>/` on the host (for example `projects/<project id>/chapters/related-work.tex` and `references.bib`). The directory is mounted read-only into the containers; `PROJECTS_DIR` moves it elsewhere.
3. Upload the cited papers' PDFs on the project's **Corpus** page and wait until they are indexed.
4. Back on the project page, choose the chapter (and optionally a section) and select **Start the audit**. The workbench opens and fills in claim by claim; the telemetry drawer below it shows each claim's agent steps, the tokens and cache hits, and, with LangFuse keys set, a link to the run's trace.

Without `--profile workers` the stack starts without the audit and ingest workers: the UI, the corpus and past audits work, and a new audit stays queued until the audit worker runs. The audit worker refuses to start without `LITELLM_BASE_URL` and `LITELLM_API_KEY`. The first build and start take several minutes (the ingest image bundles Docling and its models, and Neo4j downloads its APOC plugin on first start).

Local endpoints. Every port is bound to `127.0.0.1`, so only this machine can reach it; the MCP servers publish none.

| Service | Address |
| :--- | :--- |
| Frontend | http://localhost:5173 (`FRONTEND_HOST_PORT`); it forwards `/api` to the API. On the host instead: `corepack pnpm dev` in `frontend/` |
| API | http://localhost:18000 (`API_HOST_PORT`), interactive docs at `/api/v1/docs` in development. On the host instead: `uv run uvicorn app.main:app --reload` (port 8000) |
| PostgreSQL | `127.0.0.1:15432` (`POSTGRES_HOST_PORT`) |
| Neo4j browser | http://localhost:7474 (user `neo4j`) |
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
| `RABBITMQ_HOST_PORT`, `RABBITMQ_MGMT_HOST_PORT` | The host ports for RabbitMQ's AMQP listener and management API (optional; defaults 15673 and 15672) |
| `RABBITMQ_URL` | The broker the API publishes to (optional on the host; defaults to the development broker on `127.0.0.1:15673`; required when `ENVIRONMENT=production`) |
| `PAPER_STORAGE_DIR` | Where the API stores uploaded reference PDFs (optional; default `/data/papers`, the `paper_storage` volume in Compose) |
| `PAPER_MAX_MB` | The largest reference PDF accepted, in megabytes (optional; default 50) |
| `HIDDEN_TEXT_FILTER` | The ingest worker removes PDF text a reader cannot see (optional; default `true`; `false` only for the `unsanitized` ablation corpus) |
| `HIDDEN_TEXT_MIN_FONT_PT`, `HIDDEN_TEXT_COLOR_TOLERANCE` | Thresholds of that check: smallest visible font size in points, and how close (per RGB channel, 0 to 1) a text colour may be to its background before it counts as hidden (optional; defaults 2.0 and 0.1) |
| `DATABASE_URL` | The database that the migrations, the database tests and `corpus-rag-mcp` (read-only) connect to (optional on the host; defaults to the development database on `127.0.0.1:15432`) |
| `LATEX_MCP_TOKEN`, `CORPUS_MCP_TOKEN`, `ACADEMIC_MCP_TOKEN` | Service-to-service auth (the agents' defaults are the Compose development tokens; required when `ENVIRONMENT=production`) |
| `LATEX_MCP_URL`, `CORPUS_MCP_URL`, `ACADEMIC_MCP_URL` | Where the agents reach the MCP servers (optional; defaults `http://127.0.0.1:8001/mcp` to `8003`, servers run on the host) |
| `AUDIT_CLAIM_CONCURRENCY` | How many claims of one run the audit worker audits at a time (optional; default 4, 1 to 32) |
| `PROJECTS_DIR` | The host directory with the thesis projects, one subdirectory per project ID, mounted read-only into `latex-mcp` and the API (optional; default `./projects`) |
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

No results exist yet. They will be published here once the benchmark has been run. The app's **Benchmarks** page (`/benchmarks`) shows the results files committed in `benchmarks/results/` when the frontend was built. How the benchmark is built, labelled and scored is defined in [docs/EVALUATION.md](docs/EVALUATION.md).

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
