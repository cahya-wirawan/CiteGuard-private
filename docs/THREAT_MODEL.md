# Threat model

This document records what CiteGuard defends, against what, and how each control was checked. The controls themselves are specified in [TDD §8](TDD.md) (authentication) and [TDD §10.1](TDD.md) (prompt injection, containers and network). The hardening check (W4-08) began this document; W4-09 completes it for the final report.

## What is protected

| Asset | Why it matters |
| :--- | :--- |
| The thesis sources | CiteGuard must never change them. It emits reviewable diffs only. |
| Uploaded reference papers and their chunks | They belong to one project and its owner. |
| Audit results and remembered exceptions | They are the user's work and the benchmark's evidence. |
| Accounts and sessions | A stolen session gives access to every project of its owner. |
| Service credentials | They include the database, broker, Neo4j and MCP tokens, the LiteLLM key and the LangFuse keys. |
| The LiteLLM budget | An attacker who can trigger agent runs spends it. |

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
  - OpenAlex and Semantic Scholar receive identifiers only, validated against DOI, arXiv and OpenAlex ID patterns.

## Threats and controls

| Threat | Controls | Checked by |
| :--- | :--- | :--- |
| A paper carries instructions for the model (indirect prompt injection) | Hidden-text filter at ingestion, `evidence_sanitizer`, zero-tool judge, deterministic quote grounding (TDD §10.1, items 1–3) | The injection suite: model-free in W3-10, with the models in W4-05 |
| An agent changes the thesis | `latex-mcp` and the API mount the projects read-only; `generate_latex_diff` returns a diff and writes nothing | The hardening check below; `latex-mcp` tests |
| A user reads another user's project | `OwnedProject` answers `404`. Every corpus query and graph query is scoped by project or workspace. | API, `corpus-rag-mcp` and graph tests |
| Someone outside the stack calls an MCP server | No published port, the internal network only, and a bearer token | The hardening check below |
| A compromised process gains root in its container | Every service runs as a non-root user | The hardening check below |
| A deployment keeps a development credential | With `ENVIRONMENT=production`, every service that runs CiteGuard code refuses to start | The hardening check below |
| Anyone registers on a deployment | `AUTH_MODE=dev` is refused with `ENVIRONMENT=production`. `prod` needs Google credentials and a 256-bit JWT secret. | Settings tests; `python -m app.auth.prod_check` (W4-06) |

## Hardening check (W4-08)

Checked on 5 December 2026 against the four items of TDD §10.1, item 4, on the running Compose stack built from the W4-08 branch. `tests/test_compose_hardening.py` checks the compose file and the Dockerfiles on every pull request. The Compose workflow repeats the running-stack checks whenever the stack or an image changes.

| Item | Found | Change | Verified by |
| :--- | :--- | :--- | :--- |
| **Non-root containers** | Our images run as `app` (UID 10001); the frontend's nginx-unprivileged base runs as 101. PostgreSQL (999) and RabbitMQ (100) start as root only to hand over to their own users. **Neo4j kept its init process (`tini`) and entrypoint as root**; only the Java server dropped to 7474. | `user: "7474:7474"` on `neo4j`. The image's files and the data volume already belong to 7474, and APOC still loads. | `docker top` on every running container: no UID 0. A test requires a `USER` in each of our final stages and `user:` on every third-party image that does not drop privileges. |
| **Read-only mounts** | The thesis projects are mounted `:ro` into `latex-mcp` and `backend-api`, and the paper storage `:ro` into `ingest-worker`. `backend-api` writes the paper storage, which is how uploads are stored. | None | The test checks every mount of `PROJECTS_DIR` and `paper_storage`. |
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
