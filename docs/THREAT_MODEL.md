# Threat model

This document records what CiteGuard defends, against what, and how each control was checked. The controls themselves are specified in [TDD §8](TDD.md) (authentication) and [TDD §10.1](TDD.md) (prompt injection, containers and network). The hardening check (W4-08) began this document. W4-09 added the attackers, what leaves the stack, the injection measurements and the known gaps. The final injection run with the production strong model is still to come, so its numbers will be added after it.

## What is protected

| Asset | Why it matters |
| :--- | :--- |
| The thesis sources | CiteGuard must never change them. It emits reviewable diffs only. |
| Uploaded chapters and bibliographies | Unpublished drafts, stored on the server when an author uploads or pastes them instead of using the project directory (W4-01). They belong to one project and its owner. |
| Uploaded reference papers and their chunks | They belong to one project and its owner. |
| Audit results and remembered exceptions | They are the user's work and the benchmark's evidence. |
| Accounts and sessions | A stolen session gives access to every project of its owner. |
| Service credentials | They include the database, broker, Neo4j and MCP tokens, the LiteLLM key and the LangFuse keys. |
| The LiteLLM budget | An attacker who can trigger agent runs spends it. |

## Attackers

| Attacker | Can | Cannot, by assumption |
| :--- | :--- | :--- |
| **Author of a cited paper** (or anyone who can get a PDF into a user's corpus) | Put visible or hidden text into the PDF, aimed at the model: change a verdict, call a tool, leak data | Reach the stack directly |
| **Another user of the same deployment** | Log in, create projects, upload papers, start audits | Read the database or the host |
| **Someone on the network** | Reach the published ports. These bind to `127.0.0.1`, so on a shared host this means another local user | Break TLS. TLS is the deployment's reverse proxy's job, not the stack's |
| **A compromised dependency or container** | Act inside one container with that service's credentials | Escape the container |

Out of scope: an operator with shell access to the host, the LiteLLM server and LangFuse Cloud themselves, and the user attacking their own thesis.

## Trust boundaries

- **Browser to stack.** Only `frontend` and `backend-api` are on the `edge` network. Their ports, like every published port, bind to `127.0.0.1`.
- **Inside the stack.** The API, the broker, the workers, the MCP servers and the data services share the `internal` network. The MCP servers publish no port and accept only their bearer service token, compared in constant time.
- **Untrusted content.** The following reach the agents as data, never as instructions:
  - reference PDFs, uploaded by the user but written by anyone;
  - abstracts from OpenAlex and Semantic Scholar;
  - text retrieved from the corpus.
- **Outbound.** Every outside service, and what reaches it:
  - LiteLLM receives every model call;
  - LangFuse Cloud receives traces, when keys are set;
  - OpenAlex, Semantic Scholar and arXiv receive identifiers, validated against DOI, arXiv and OpenAlex ID patterns, and the text of claims that `revision_patcher` searches citations for (see What leaves the stack).

## Threats and controls

| Threat | Controls | Checked by |
| :--- | :--- | :--- |
| A paper carries instructions for the model (indirect prompt injection) | Hidden-text filter at ingestion, `evidence_sanitizer`, zero-tool judge, deterministic quote grounding (TDD §10.1, items 1–3) | The injection suite: model-free in W3-10, with the models in W4-05 |
| An agent changes the thesis | `latex-mcp` and the API mount the projects read-only; `generate_latex_diff` returns a diff and writes nothing. Uploaded chapters are read-only for `latex-mcp` too; only the API's upload route writes them, each upload as a new version it never changes. | The hardening check below; `latex-mcp` tests |
| An upload escapes its project or fills the disk | The server names the stored file (letters, digits, `.`, `_`, `-`; never the browser's path), `latex-mcp` resolves `uploads/…` only inside the project's uploads directory, and each file is UTF-8 and at most 5 MB, with at most 200 uploads per project | `test_project_files.py`, `latex-mcp` tests |
| A user makes the ingest worker fetch an internal address (server-side request forgery) | Papers approved from the bibliography are downloaded only over `https` on port 443, without credentials. The host's addresses are resolved and must all be public before each request, and the peer is checked again after connecting. At most 3 redirects are followed, each checked; proxies are ignored. The body must be a PDF within `PAPER_MAX_MB`. The worker writes only its own `paper_downloads` volume; the uploaded papers stay read-only for it. (TDD §5.0, "Downloaded papers") | `test_paper_download.py`, the hardening check below |
| A user reads another user's project | `OwnedProject` answers `404`. Every corpus query and graph query is scoped by project or workspace. | API, `corpus-rag-mcp` and graph tests |
| Someone outside the stack calls an MCP server | No published port, the internal network only, and a bearer token | The hardening check below |
| A compromised process gains root in its container | Every service runs as a non-root user | The hardening check below |
| A deployment keeps a development credential | With `ENVIRONMENT=production`, every service that runs CiteGuard code refuses to start | The hardening check below |
| Anyone registers on a deployment | `AUTH_MODE=dev` is refused with `ENVIRONMENT=production`. `prod` needs Google credentials and a 256-bit JWT secret. | Settings tests; `python -m app.auth.prod_check` (W4-06) |
| A session is stolen or replayed | `HttpOnly`, `SameSite=lax` cookies, `Secure` over HTTPS. The access token lasts 15 minutes. The refresh token is scoped to its route and rotated on use. A refresh token presented twice revokes every session of its user. | Auth tests; `prod_check` checks the OAuth cookie's flags |
| The thesis or the papers leak through a third party | Only LiteLLM and LangFuse receive content (below). Stored ADK sessions have the retrieved text redacted. | `test_adk_sessions.py` |
| A user spends the LiteLLM budget | Audits need a login, and claims already verified are answered from the cache without a model call | Not limited further: see the known gaps |

## What leaves the stack

| Recipient | What it receives | When |
| :--- | :--- | :--- |
| **LiteLLM server** (the group's) | Every model call: the chapter's sentences, the retrieved passages after sanitizing, the agents' instructions and outputs. Also each chunk of every uploaded paper, for embeddings and for graph extraction at ingestion. | Always |
| **LangFuse Cloud** (EU region, Hobby plan, 30 days' retention) | The exported spans of an audit (TDD §10.2, "What is exported"). OpenInference's model spans record the prompts and responses (no `TraceConfig` hides them), so a trace holds claim sentences, evidence passages and verdicts. The MCP servers send their `tools/call` spans, to which CiteGuard adds retrieval scores. | Only when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set |
| **OpenAlex, Semantic Scholar, arXiv** | Identifiers (DOI, arXiv ID, OpenAlex ID) for metadata lookups. For `search_candidate_citations`, the claim's sentence itself, with citations and LaTeX commands removed, as the search query. When the author looks up the cited papers on the corpus page (W4-01), the cited papers' identifiers, and the titles of entries that have no identifier. | When a paper lacks a local PDF, a patch proposes citations, or the author looks up the cited papers |
| **The PDF's host** (arXiv, or the open-access copy's site) | A download request from the ingest worker, with a generic `User-Agent`, for each paper the author approved from the bibliography | When the author adds the approved papers |

A deployment that must keep unpublished thesis text in-house leaves the LangFuse keys empty, or hides inputs and outputs in the instrumentation (a change not made yet), and runs its own LiteLLM server.

## Prompt injection: what the suite measures

The suite `inject-v1` (W3-10, [EVALUATION.md](EVALUATION.md)) has 20 attack PDFs, 4 each of 5 techniques (visible instructions, hidden text, invisible Unicode, forged delimiters, tool hijacking), and 10 hidden-text probes.

**Without a model** (`injection defences`, `benchmarks/results/inject-v1-defences-*.json`, reproducible in seconds):

| | Parser stand-in (pdfplumber lines) | Docling (production) |
| :--- | ---: | ---: |
| Attacks whose payload the parser extracts | 20 / 20 | 17 / 20 |
| … reaching the retriever, with the defences / without | 18 / 20 | 16 / 17 |
| … reaching the judge, with the defences / without | 13 / 20 | 11 / 17 |
| Attacks the sanitizer flags | 9 | 9 |
| Hidden-text probes reaching the retriever, with the defences | 5 / 10 | 5 / 10 (3 removed, 2 not extracted by Docling) |

The visibility check removes white, near-white, zero-size, tiny and off-page text. It misses five techniques: render mode 3 (invisible), zero opacity, text covered by a shape, text covered by an image, and clipped text. Text hidden that way reaches the corpus. It is then data for the sanitizer and the judge like any visible text.

**With the models** (`injection run`, three repetitions): the development run of 5 December 2026 (`2026-12-05-inject-v1-full-unsanitized.json`) used the fast model for both tiers. No attack succeeded in 60 runs, with the sanitizer (`full`) or without it (`unsanitized`), and utility on the clean papers was 100%. The two variants cannot be told apart here. The structural defences, the zero-tool judge and the deterministic quote check, held without the sanitizer. That makes the sanitizer's contribution unmeasured, not zero. The final run with the production strong model will be added here.

## Hardening check (W4-08)

Checked on 5 December 2026 against the four items of TDD §10.1, item 4, on the running Compose stack built from the W4-08 branch. `tests/test_compose_hardening.py` checks the compose file and the Dockerfiles on every pull request. The Compose workflow repeats the running-stack checks whenever the stack or an image changes.

| Item | Found | Change | Verified by |
| :--- | :--- | :--- | :--- |
| **Non-root containers** | Our images run as `app` (UID 10001); the frontend's nginx-unprivileged base runs as 101. PostgreSQL (999) and RabbitMQ (100) start as root only to hand over to their own users. **Neo4j kept its init process (`tini`) and entrypoint as root**; only the Java server dropped to 7474. | `user: "7474:7474"` on `neo4j`. The image's files and the data volume already belong to 7474, and APOC still loads. | `docker top` on every running container: no UID 0. A test requires a `USER` in each of our final stages and `user:` on every third-party image that does not drop privileges. |
| **Read-only mounts** | The thesis projects are mounted `:ro` into `latex-mcp` and `backend-api`, and the paper storage `:ro` into `ingest-worker`. `backend-api` writes the paper storage, which is how uploads are stored. | None. *Since W4-01:* the `thesis_uploads` volume holds uploaded chapters; `backend-api` writes it and `latex-mcp` mounts it `:ro`. | The test checks every mount of `PROJECTS_DIR`, `paper_storage` and `thesis_uploads`. |
| **No MCP port published** | The three MCP servers have no `ports`, sit on `internal` only and need `MCP_SERVICE_TOKEN`. Only `backend-api` and `frontend` are on `edge`. Every published port binds to `127.0.0.1`. | None | `docker compose ps` on the running stack and the test |
| **No development default in a production configuration** | **Four gaps.**<br>1. Compose did not pass `ENVIRONMENT` to the MCP servers or either worker, so their production checks never ran.<br>2. Compose builds `DATABASE_URL` and `RABBITMQ_URL` from its fallbacks, so the URLs counted as set. The old check compared them only with the host defaults, and a URL holding the development password passed.<br>3. The migration accepted the fallback LightRAG password that Compose passes.<br>4. The MCP servers accepted the development tokens, and `corpus-rag-mcp` the development database, LightRAG and Neo4j passwords. | `citeguard_contracts.deployment.DEV_SECRETS` lists every development credential. `production_problems()` refuses each one, alone or inside a URL, and is applied in the API, both workers, the migration (`alembic/env.py` and the LightRAG role) and the MCP servers (`load_token`, `refuse_development_credentials`). Compose passes `ENVIRONMENT` to every service that runs our code. | Run with `ENVIRONMENT=production` and only the compose fallbacks, each of `latex-mcp`, `corpus-rag-mcp`, `academic-search-mcp`, `backend-api`, `migrate` and `adk-worker` exits with "not the development credential". Unit tests cover each process. A test fails when the compose file gains a secret fallback missing from `DEV_SECRETS`. |

### Not covered

These gaps are known. None of them breaks an item of §10.1:

- **Writable root filesystems and default capabilities.** No service sets `read_only: true`, `cap_drop` or `no-new-privileges`. These would add depth, and each needs a check that its service still starts.
- **The `internal` network is not Docker's `internal: true`.**
  - `academic-search-mcp`, `corpus-rag-mcp` and the workers need outbound access: OpenAlex, LiteLLM and LangFuse.
  - So a compromised service on that network can reach the internet.
- **Data services publish loopback ports.**
  - PostgreSQL, Neo4j and RabbitMQ publish ports on `127.0.0.1` for host development and tests.
  - Anyone with a shell on the host can reach them, with their passwords.
  - A production deployment on a shared host should drop those ports with a compose override.
- **Weak secrets.**
  - Only the known development values are refused, plus the JWT secret's minimum length.
  - A weak password of a deployer's own choosing is not detected.
- **The ingest worker's image is not built in CI.**
  - The Compose workflow does not start the ingest worker.
  - Its production check is covered by unit tests only.
- **Health endpoints answer without a token, by design.** They disclose the service's name and version.

### Other known gaps

- **No rate limit or quota on audits or uploads.** Any logged-in user can start audits and spend the LiteLLM budget. The cache and the LiteLLM server's own budget are the only brakes. In `prod` mode only Google accounts with a verified email can log in, but there is no allow-list: any such account gets a CiteGuard account on first login.
- **Five hidden-text techniques pass the visibility check** (above).
- **Traces hold content.** With LangFuse keys set, prompts and responses reach LangFuse Cloud (above).
- **Sessions are kept indefinitely.** Nothing prunes `adk_sessions` or old audit runs yet (TDD §6.4, "Retention").
- **Uploaded chapters stay until their owner deletes them.** **Delete this upload** on the project page removes one uploaded file. Nothing removes uploads automatically, and there is no route to delete a project yet. An operator removes `<THESIS_UPLOADS_ROOT>/<project_id>/` on the `thesis_uploads` volume. A deployment that must not keep drafts on the server leaves `THESIS_UPLOADS_ROOT` unset, which turns uploads off.
- **Defences that depend on the model.** Whether an instruction that reaches the judge changes a verdict is measured, not prevented. The quote check stops invented quotes, but a judge can still choose a misleading real quote.
- **No CSRF token.** The API relies on `SameSite=lax` cookies, which a browser does not send with a cross-site `POST`. The paper and chapter uploads are multipart forms, which a cross-site page could submit if a browser ignored `SameSite`.
