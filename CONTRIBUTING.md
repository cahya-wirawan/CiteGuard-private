# Contributing to CiteGuard

This guide is for the four members of the project group. It describes how we change the repository so that work from four parallel tracks fits together.

Related documents:

- [docs/TDD.md](docs/TDD.md): what we are building.
- [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md): the tasks, their order and their owners.
- [docs/EVALUATION.md](docs/EVALUATION.md): how results are measured.
- [docs/VERSIONING.md](docs/VERSIONING.md): version numbers, changelog and releases.

## The short version

1. Pick a task from the implementation plan and assign its GitHub issue to yourself.
2. Create a branch from `main` named after the task.
3. Make the change with tests, and add a changelog line if a user or deployer would notice it.
4. Open a pull request, get one approval, squash-merge.

## Tasks and issues

- Every task in the implementation plan has an ID such as `W2-04`. Each gets one GitHub issue titled `W2-04: corpus-rag-mcp chunk search`, in the milestone for its week.
- Work that is not in the plan (a bug, an idea) gets an issue first. If it is more than a small fix, it is added to the plan before anyone starts on it.
- Before starting a task, check its **Depends on** column. If a dependency is not merged, build against the shared contracts with a fake rather than waiting.
- The pinned **Task map** issue shows every task with its dependencies and marks which ones are ready to start. It is generated from the issues by `scripts/task_map.py`, so do not edit it by hand. It reads the "Depends on" section of each issue, and it counts a task as in progress once a branch starting with the task ID exists. If a dependency changes, edit the issue as well as the plan.
- The [project board](https://github.com/orgs/FHTW-AI25/projects/1) shows the same issues by status. Move your card to "In Progress" when you start a task. Use the board to see who is working on what, and the task map to see what a task waits for.
- A task is finished when its **Done when** condition is met and the [definition of done](docs/IMPLEMENTATION_PLAN.md#definition-of-done) holds.

## Branches

- `main` is always in a working state. Nobody pushes to it directly; every change arrives through a pull request.
- Branch names start with the task ID in lower case, followed by a few words: `w2-04-chunk-search`. For work without a task ID use `fix/…` or `docs/…`.
- Keep branches short-lived. Rebase on `main` at least daily. A branch open for more than three days is a sign the task should be split.

`main` is protected on GitHub. A pull request can be merged only with one approval from another member, no unresolved review conversations, and the `Python`, `Frontend` and `Changelog` CI jobs passing. A new push to the branch dismisses earlier approvals. Force pushes to `main` are blocked. Repository admins can bypass these rules; that is for emergencies, not for routine merges.

## Commits

Commit messages follow the style already in the history:

- Lower case, imperative mood, no trailing full stop: `add implementation plan`, `fix quote normalisation for ligatures`.
- At most 72 characters in the subject line.
- Use the body to explain *why* when it is not obvious from the diff.

Commits inside a branch can be as rough as you like, because pull requests are squash-merged.

## Pull requests

- **Title:** the task ID and a subject in commit style, for example `W2-04: add hybrid chunk search`. With squash merge this becomes the commit on `main`.
- **Description:** what changed, how you tested it, and anything the reviewer should look at closely. Link the issue with `Closes #12`.
- **Size:** aim for under 400 changed lines, not counting lock files and generated code. Split larger tasks into several pull requests behind the same issue.
- **Draft early.** Open a draft pull request as soon as there is something to look at, especially for anything that touches a shared contract.

Checklist before asking for review (GitHub pre-fills it from `.github/PULL_REQUEST_TEMPLATE.md`; keep the two in step):

- [ ] The task's "done when" condition is met.
- [ ] Tests cover the new behaviour and pass locally.
- [ ] Lint and format checks pass.
- [ ] `CHANGELOG.md` has a line under `Unreleased`, if the change is noticeable.
- [ ] The TDD is updated if the implementation deliberately differs from it.
- [ ] New environment variables are in `.env.example` and in the README table.

### Review

- One approval from another group member is required.
- Default reviewers follow the points where tracks meet: **A and C** review each other, **B and D** review each other. Ask a specific person if someone else knows the area better.
- Review within one working day. If you cannot, say so, so the author can ask someone else.
- Reviewers check that the change is correct, tested and matches the TDD. Style is the linter's job.
- The author merges, after approval and green CI, using **squash and merge**. Delete the branch afterwards.

### Changes that need more than one reviewer

Some changes affect everyone. Announce them in the group channel and get agreement from the owners of all affected tracks before merging:

- The shared contracts package: verdict and claim schemas, MCP tool signatures, progress events.
- Database migrations that change existing columns.
- RabbitMQ exchange, queue or routing key names.
- Anything in `docs/EVALUATION.md` or `benchmarks/data/` after the benchmark is frozen. This needs all four members.

## Changelog and versions

- Add a line under `## [Unreleased]` in `CHANGELOG.md` in the same pull request as any change a user or deployer would notice. Internal refactoring and tests do not need one.
- CI fails a pull request that does not touch `CHANGELOG.md`. If the change really needs no entry, add the label `skip-changelog` to the pull request and the check passes.
- Mark breaking changes with a leading `**Breaking:**`. What counts as breaking is listed in [docs/VERSIONING.md](docs/VERSIONING.md).
- Do not edit `VERSION` or released changelog sections by hand. Releases are cut by track A at the end of each milestone with `scripts/bump-version.sh`.

## Continuous integration

`.github/workflows/ci.yml` runs on every pull request and on every push to `main`. It has three jobs, and all three must pass before a pull request can be merged:

| Job | What it runs |
| :--- | :--- |
| **Python** | `uv sync --all-packages --locked --extra graph`, `ruff check`, `ruff format --check`, `mypy` (strict), `pytest -m "not live"` |
| **Frontend** | `pnpm install --frozen-lockfile`, `pnpm typecheck`, `pnpm test`, `pnpm build` |
| **Changelog** | Pull requests only: fails unless `CHANGELOG.md` changed or the `skip-changelog` label is set |

Run the same commands locally before pushing; the table in [Development setup](#development-setup) lists them. `--locked` and `--frozen-lockfile` fail when a manifest changed without its lock file, so commit `uv.lock` and `frontend/pnpm-lock.yaml` together with the manifest.

## Design changes and decisions

- **The TDD stays true.** If you implement something differently from the TDD on purpose, change the TDD in the same pull request. If you find the TDD is wrong, fix it.
- **Record decisions as ADRs.** A choice between real alternatives (a library, a storage layout, a protocol) gets a short record in `docs/adr/NNNN-title.md` with the context, the decision and the consequences. One page is enough. The template, the status meanings and the index are in [docs/adr/README.md](docs/adr/README.md).

## AI coding assistants

- `AGENTS.md` is the one shared instruction file for AI coding tools. `CLAUDE.md` only imports it. If your tool reads a different file name, add a file that points to `AGENTS.md` rather than copying its content.
- Change `AGENTS.md` through a pull request. It holds project facts and rules, not personal preferences or tricks for one model.
- Personal instructions and settings stay out of the repository: `CLAUDE.local.md` and `.claude/settings.local.json` are git-ignored.
- You are responsible for what you commit, whoever or whatever wrote it. Generated code gets the same tests and review as any other.

## Development setup

Prerequisites: Python 3.12, [`uv`](https://docs.astral.sh/uv/), Node 22 or later with `corepack`, and Docker with Compose.

The Python projects (`backend/` and the three MCP servers) form one uv workspace with a single `uv.lock` and a single `.venv` at the repository root. Run the Python commands from the root.

| Purpose | Command |
| :--- | :--- |
| Install all Python projects and tools | `uv sync --all-packages --extra graph` |
| Run all Python tests | `uv run pytest` |
| Run one test | `uv run pytest path/to/test_file.py::test_name` |
| Run the tests of one project | `uv run pytest backend` |
| Lint Python | `uv run ruff check` (add `--fix` to apply safe fixes) |
| Format Python | `uv run ruff format` |
| Type-check Python | `uv run mypy` |
| Apply the database migrations | `uv run alembic -c backend/alembic.ini upgrade head` |
| Check that models and migrations agree | `uv run alembic -c backend/alembic.ini check` |
| Run the API on the host | `uv run uvicorn app.main:app --reload` (port 8000, docs at `/api/v1/docs`) |
| Draft a migration from changed models | `uv run alembic -c backend/alembic.ini revision --autogenerate --rev-id 0003 -m "<what changes>"` |
| Add a dependency to one project | `uv add --package citeguard-backend <name>` |
| Add a development tool for everyone | `uv add --dev <name>` |
| Install frontend dependencies | `corepack pnpm install` in `frontend/` |
| Run frontend tests | `corepack pnpm test` in `frontend/` |
| Type-check the frontend | `corepack pnpm typecheck` in `frontend/` |
| Frontend development server | `corepack pnpm dev` in `frontend/` |
| Build the frontend | `corepack pnpm build` in `frontend/` |
| Start the data services | `docker compose up -d --wait` |
| Stop them | `docker compose down` (add `--volumes` to delete the data) |
| See their status and logs | `docker compose ps`, `docker compose logs <service>` |

These commands were run on the scaffold in task W1-01. Notes:

- **pnpm comes from corepack.** `corepack pnpm …` runs the pnpm version pinned in `frontend/package.json`, so everyone uses the same one. After `corepack enable pnpm` you can type plain `pnpm`.
- **Commit both lock files.** `uv.lock` and `frontend/pnpm-lock.yaml` change whenever a dependency changes, and the images are built from them.
- **Package names.** The workspace members are `citeguard-backend`, `citeguard-contracts`, `citeguard-mcp-common`, `latex-mcp`, `corpus-rag-mcp` and `academic-search-mcp`. Their top-level modules are `app`, `citeguard_contracts`, `citeguard_mcp`, `latex_mcp`, `corpus_rag_mcp` and `academic_search_mcp`. `citeguard-contracts` is the shared contracts package; the backend and every MCP server depend on it. `citeguard-mcp-common` is the MCP server template; every MCP server depends on it.
- **Tests that need a live model or external API** are marked `@pytest.mark.live`.
- **Environment variables.** Copy `.env.example` to `.env`. You need `LITELLM_BASE_URL` and your own `LITELLM_API_KEY` from the server's administrator.

The compose stack contains the data services only (PostgreSQL, Neo4j, RabbitMQ). Each later task adds its own service to `docker-compose.yml`, following TDD §11.3. PostgreSQL is reachable from the host at `127.0.0.1:15432`; if that port is taken, set `POSTGRES_HOST_PORT` in `.env`.

The migration commands need PostgreSQL (`docker compose up -d --wait postgres`). They connect to `DATABASE_URL`, and without it to the development database on `127.0.0.1:15432`. The migration tests create and drop their own database on that server, so they do not touch your data; if no server is reachable they are skipped locally, and they fail in CI.

## Code rules specific to this project

General good practice is assumed. These are the rules that are particular to CiteGuard.

### Tests

- Database tests run against a real PostgreSQL 18 with `pgvector`, not SQLite, because the schema relies on `uuidv7()`, `vector` and `tsvector`.
- Tests must not call a live model or an external scholarly API in CI. Use recorded responses. Tests that need a live call are marked so that CI skips them and are run by hand.
- Every route of the workflow graph has a test, including the retry and `UNGROUNDED` paths.
- Security properties are asserted in tests rather than assumed: the judge has no MCP tool, path traversal is rejected, a second user cannot read a project.

### Migrations

- One migration per pull request. Never edit a migration that is already on `main`; add a new one.
- Every migration has a working downgrade.
- A migration and `backend/app/db/models.py` change together. Draft the migration with `--autogenerate`, then read and tidy it: autogenerate does not see check constraints or server defaults. Revision ids are running numbers (`0003`, `0004`, …).
- Migrations do not import from `app`: a migration describes the schema at one point in time, and the models keep changing.
- If two branches add migrations at the same time, the second to merge rebases and re-points its `down_revision`.

### Agents and tools

- An agent's tool list is exactly the one in TDD §3.2. Adding a tool to an agent is a design change and needs a TDD update.
- Text from papers or external APIs is untrusted. It reaches the judge only through `evidence_sanitizer`.
- Prompts live in files under version control, not inline in code, so that changes are visible in review and can be hashed for evaluation runs.
- A component that an ablation switches off gets its switch when it is written.

### Evaluation

- Do not tune a prompt, threshold or normalisation rule against the frozen benchmark. Use the development set.
- The quote normalisation is one shared function, used by both `quote_verifier` and the evaluator.
- Benchmark PDFs are not committed; only the manifest with hashes is.
- Results files in `benchmarks/results/` are committed as produced and never edited.

### Secrets and data

- Never commit `.env`, API keys or OAuth client secrets. If one is committed by mistake, tell the group and rotate it immediately; removing it from history is not enough.
- Development default passwords in `docker-compose.yml` are for local use only.
- Do not commit thesis drafts or papers that we do not have the right to redistribute.

## When something is unclear

Ask in the group channel before guessing, especially about a shared contract. A five-minute question is cheaper than two tracks building against different assumptions.
