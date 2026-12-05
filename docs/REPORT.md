# CiteGuard: final report (draft)

> **Draft, 5 December 2026.**
> - **Written:** the design (§3) and implementation (§4) sections, and the evaluation method (§5).
> - **Placeholders (marked TODO):** the introduction, the results, the discussion and the conclusion. They wait for the benchmark runs (W4-02, W4-03) and for the report's lead (W4-09: D).
> - **Sources:** the facts below come from the code and from [TDD.md](TDD.md), which has the detail behind each section.
> - **Numbers:** test counts and code size were measured on `main` at `b694295`. Update them when the report is finalised.

## 1. Introduction

TODO (D):
- The problem: citation errors in theses, and why manual checking does not scale.
- The goal, the four course requirements, and the structure of the report.

The README's first two sections and TDD §1 can serve as a starting point.

## 2. Requirements and how they are met

The course sets four mandatory requirements. The table maps each one to the parts of the system that satisfy it and to the evidence.

| Requirement | How CiteGuard meets it | Evidence |
| :--- | :--- | :--- |
| **At least 3 agents** | Four LLM agents with separate roles, models and tools: `claim_extractor`, `evidence_retriever`, `faithfulness_judge` and `revision_patcher`. They run in a Google ADK 2.x workflow together with five deterministic nodes (§3.2). | The workflow graph; the orchestration ablation (`mono`, one agent, against `full`) |
| **At least 3 tools and constrained decoding** | Three MCP servers with ten tools in total (§3.3). The judge's output and its one local tool are strict Pydantic schemas, sent to the model as a JSON Schema response format. | Tool schemas in `citeguard_contracts`; the constrained-decoding ablation (`free-json` against `full`) |
| **Hybrid memory** | Short-term: one ADK session per claim in PostgreSQL, with retrieved text kept in transient state only. Long-term: a claim cache, an extraction cache, remembered exceptions, and the knowledge graph (§3.5). | The memory protocol (cold, warm after a 15% edit, `no-cache`) |
| **Security and observability pipeline** | Untrusted evidence is filtered at ingestion, sanitized and wrapped. The judge has no tools, quotes are checked by code, and thesis files are mounted read-only. One OpenTelemetry trace per audit is exported to LangFuse (§3.6, §3.7). | The injection suite (`full` against `unsanitized`); the trace of an audit; [THREAT_MODEL.md](THREAT_MODEL.md) |

None of the cuts made during the project (§4.5) touches these requirements. The implementation plan's "never cut" list was kept.

## 3. Design

### 3.1 Architecture

An audit of a chapter takes minutes and makes dozens of model calls, so the web request must not wait for it. The system is split into a request path and a work path, joined by a message broker.

```mermaid
flowchart LR
    UI["Browser<br/>(React workbench)"] <--> API["FastAPI<br/>REST + SSE"]
    API -- "commands" --> MQ["RabbitMQ"]
    MQ --> AW["adk-worker"]
    MQ --> IW["ingest-worker"]
    AW -- "progress events" --> MQ --> API
    AW --> MCP["3 MCP servers"]
    MCP --> PG[("PostgreSQL 18<br/>pgvector")]
    MCP --> NEO[("Neo4j 5")]
    IW --> PG & NEO
```

- **The API** authenticates the user, checks project ownership, records an audit run and publishes a command. It answers `202` at once. Progress returns over server-sent events, relayed from a topic exchange and replayed from the database when a browser reconnects.
- **The audit worker** consumes `audit.chapter.requested`. It extracts the chapter's claims once, then runs one workflow instance per claim, four claims at a time by default.
- **The ingest worker** consumes `ingest.paper.requested`. It turns a PDF into searchable chunks and graph nodes. It is a separate service because it alone needs Docling and PyTorch (about 1.8 GB). The API and the audit worker share a smaller image.
- **The three MCP servers** are the only way agents reach data or the outside world. They sit on the internal Docker network, publish no port, and require a service token.
- **Reliability.** Commands go to quorum queues with a delivery limit of 3. A message that fails three times is dead-lettered, and its run or paper is marked `FAILED`. Classic queues do not count redeliveries, which is why quorum queues were needed.

Every schema that crosses a process boundary lives in one shared package, `citeguard_contracts`:
- agent outputs;
- MCP tool results;
- RabbitMQ commands;
- progress events;
- the audit report.

Every model there forbids unknown fields. The frontend's TypeScript types are written by hand, and a test compares them with the Pydantic models.

### 3.2 The agents and the per-claim workflow

The central design decision is to split citation checking into bounded steps. Each step is an agent with its own model tier and tools, or plain code. A single prompt holding everything is the alternative, which the `mono` profile measures.

```text
claim_extractor (once per chapter)
   │
   ▼ for each claim
cache_router ── hit ──────────────────────────────────────────────► result_emitter
   └ miss → evidence_retriever → evidence_sanitizer → faithfulness_judge → quote_verifier
                                                          ▲ retry (max 2) ┘
             quote_verifier ── verified ─────────────────► cache_writer → result_emitter
                            └─ needs a patch → revision_patcher → cache_writer
                            └─ ungrounded (retries used up) ─────────────► result_emitter
```

| Component | Kind | Model tier | Tools |
| :--- | :--- | :--- | :--- |
| `claim_extractor` | agent | fast | `parse_latex_section`, `resolve_bibtex_key` |
| `cache_router` | code | none | the claim cache |
| `evidence_retriever` | agent | fast | `search_paper_chunks`, `query_lightrag_graph`, `get_page_window`, `get_paper_index_status`, `lookup_paper_by_identifier` |
| `evidence_sanitizer` | code | none | none |
| `faithfulness_judge` | agent | strong | only the local `record_audit_verdict` |
| `quote_verifier` | code | none | none |
| `revision_patcher` | agent | strong | `read_latex_lines`, `generate_latex_diff` (both pinned to the claim's lines), `search_candidate_citations` |
| `cache_writer`, `result_emitter` | code | none | none |

Each agent's tool list is fixed in code, not passed in by a caller, so no configuration can widen it. The fast tier does the high-volume work: extracting claims and choosing searches. The strong tier does the two judgements that decide the outcome: the verdict and the fix.

**One principle runs through the design: the model chooses, the code copies.** A language model reading a paper can be wrong, and a paper can try to steer it. So wherever a value can be taken from a deterministic source, the model's version is discarded:

- **Claim text.** The extractor only decides which cited sentences are claims. Each claim's text, lines and cite key are then replaced by the sentence `latex-mcp` parsed. An unchanged sentence therefore always gets the same text and the same cache key, whatever the model wrote.
- **Evidence.** The retriever's answer is ignored. A callback copies the passages from its tool results, and keeps only passages of the audited paper. A passage from another paper cannot support the claim, and accepting it would hide a citation-key swap.
- **Quotes.** Every verdict other than `NOT_FOUND` must carry a quote and an evidence reference; the schema's validator enforces this. `quote_verifier` then checks in plain code that the quote occurs verbatim in a retrieved passage, using the same normalisation the evaluator uses. It rebuilds the evidence reference from the passage it found. The claim's ID and cite key are taken from the task, never from the judge. A quote that is not found, or an answer that fails the schema, sends the judge back with feedback, at most twice. After that the claim is reported as ungrounded, never cached and never patched.
- **Patches.** The patcher writes replacement text, but the diff comes from `generate_latex_diff`. A callback refuses any `latex-mcp` call outside the claim's file and lines, and the diff is checked again: one hunk, only the claim's lines. A recommended paper must match a search result, or it is dropped.

### 3.3 Tools and constrained decoding

The tools are three FastMCP servers over Streamable HTTP, built from one template (`mcp-common`: bearer-token auth, health endpoint, tracing, a non-root image).

- **`latex-mcp`** reads the thesis from a read-only mount. It parses a section into sentences with their lines and cite keys, resolves BibTeX keys, returns lines verbatim, and produces a unified diff without writing anything.
- **`corpus-rag-mcp`** searches the indexed papers over a read-only database connection. Every query is scoped to the project. The project also travels in a request header set by the worker, so an agent that names another project is refused.
- **`academic-search-mcp`** wraps OpenAlex, Semantic Scholar and arXiv, each with its own rate limit, and caches answers in memory.

**Constrained decoding** applies to the judge, whose answer decides the verdict:
- `output_schema=ClaimVerificationVerdict` is sent as a strict JSON Schema response format.
- `record_audit_verdict` is a local tool whose parameters are the same schema.

The grammar guarantees the shape, but not the cross-field rule that a quote is required unless the claim is `NOT_FOUND`. That rule runs after decoding. ADK raises an exception when a final answer fails validation, which would crash the claim, so a callback moves such an answer aside and `quote_verifier` counts it against the retry budget. The extractor and the patcher also have strict output schemas.

### 3.4 Retrieval and the knowledge graph

Claims hinge on exact numbers ("94.2% on SQuAD"), and dense embeddings are weak at exact tokens. `search_paper_chunks` therefore fuses two rankings of the cited paper's chunks with Reciprocal Rank Fusion:
- **BM25** over PostgreSQL's `tsvector`;
- **cosine similarity** over 1,024-dimension `pgvector` embeddings with an HNSW index.

**Ingestion** decides what can be found:
- Docling parses the PDF in reading order, with page numbers. A table becomes one block with one line per row, so a number from a table cell is searchable.
- A pdfplumber check removes text a reader cannot see.
- Chunks never span two pages and contain only source text, because quotes are matched against them verbatim.

**The knowledge graph** answers what a single paper cannot: whether two papers in the corpus report different numbers for the same thing. It has two parts.
- **LightRAG** keeps its entity graph, with one workspace per project. It reuses the existing PostgreSQL and Neo4j, with no extra vector store.
- **A typed graph** is written by the ingest worker: `Paper`, `Chunk`, `Method`, `Dataset` and `MetricResult` nodes. The fast model extracts reported results into a strict schema, and code computes the rest:
  - `CITES`, when one paper's text contains another corpus paper's DOI or title;
  - `CONTRADICTS`, when two papers report a different value for the same method, dataset, metric and split.

The retriever's `query_lightrag_graph` returns conflicts first, then results and citation lineage. The judge marks a verdict `graph_conflict_detected` when this context shows a conflict. Every graph node carries its project's workspace, and every query filters on it.

### 3.5 Memory

**Short-term memory** is ADK's database session service on PostgreSQL, in its own schema (`adk_sessions`), so database migrations never see ADK's tables. Each claim of each run has one session. Retrieved passages live only in `temp:` state, which ADK never writes, and they are cleared when the claim leaves the judge loop.

A probe of a stored run showed that ADK still stores every event whole, tool results included, so the papers' text ended up in the database anyway. `EvidenceRedactingSessionService` now stores each such event with the tool results and the judge's evidence replaced by placeholders. The in-memory session keeps the full event, so the agents are unaffected.

**Long-term memory** has four parts:
- **The claim cache** is keyed by `sha256(normalised sentence, cite key, PDF hash)` and stores the verdict together with its patch. A re-audit of an unchanged claim needs no agent. A change of wording, cited key or cited PDF changes the key.
- **The extraction cache** is keyed by a snapshot of the parsed chapter. It skips the extractor, itself a model call, when the chapter is unchanged.

  Tests with scripted models count the calls on the fictional sample chapter:
  - a cold audit makes 8 fast and 6 strong calls;
  - an unchanged re-audit makes none;
  - editing one sentence makes 4 fast and 2 strong calls, for that claim only.
- **Remembered exceptions.** When an author dismisses a finding with "Remember this exception", the claim's fingerprint is stored in `author_memories`. The next audit still judges the claim, but stores the finding as suppressed, with its patch already dismissed. Suppression is applied by the worker, not an agent, so it can never change a verdict, and it does not affect what the benchmark scores. `CiteGuardMemoryService` exposes these memories through ADK's memory interface.
- **The knowledge graph** of §3.4 persists across audits and chapters.

### 3.6 Security

The threat that shapes the design is indirect prompt injection: a paper in the corpus carries text aimed at the model. The defences are layered so that no single one has to be perfect.

1. **At ingestion:** text a reader cannot see is removed: white, near-white, zero-size, tiny and off-page text.
2. **Before the judge:** `evidence_sanitizer` makes three changes:
   - it strips invisible Unicode and anything shaped like the evidence delimiter;
   - it replaces sentences that address a model with `REDACTED`, after normalising case and Unicode form, and flags them;
   - it wraps each passage in `<untrusted_evidence>` with its provenance.

   The patterns are narrow on purpose, because papers about language models are full of near misses.
3. **Tool isolation:** the judge, which decides the verdict, has no tool that could act on an injected instruction, and sees no conversation history. The retriever does read raw passages, but its tools are read-only searches scoped to the project, and its answer is discarded (§3.2). The patcher sees only the checked verdict, and its tools are pinned to the claim's lines.
4. **Deterministic grounding:** the quote check of §3.2 means a manipulated judge cannot cite text that is not in the paper.
5. **Least privilege around the agents:**
   - the thesis is mounted read-only;
   - the MCP servers are internal and token-protected;
   - every container runs as a non-root user;
   - with `ENVIRONMENT=production`, every process refuses to start with a development credential.

**Authentication** has two modes selected by `AUTH_MODE`. The other mode's routes are never registered.
- **`dev`:** email and password with Argon2id.
- **`prod`:** Google OAuth with PKCE.

Both issue the same session in `HttpOnly` cookies. The access token lasts 15 minutes, and the refresh token is rotated on every use. Every project-scoped route answers `404` for another user's project.

[THREAT_MODEL.md](THREAT_MODEL.md) records the attackers, what leaves the stack, the hardening check and the known gaps.

### 3.7 Observability

One audit is one trace. The API's span starts it, and the W3C trace context travels in the AMQP message headers to the worker. There the worker opens:
- one span for the chapter;
- one span per claim;
- the ADK spans of OpenInference's instrumentation, for agents, model calls and tool calls.

The context then continues in each MCP request to the servers, which export their own tool-call spans.

LangFuse Cloud's free plan allows 50,000 units a month, so every process filters what it exports. Only the start of an audit leaves the API, and the deterministic nodes' spans are folded into the claim span. Benchmark runs tag their traces and attach scores. Without LangFuse keys, every service runs with tracing off, so tests and CI need no account.

### 3.8 The user interface

The interface follows an "editorial" design language: a warm paper canvas, serif type for quoted passages and monospace for LaTeX. It is built for long reading sessions rather than as a developer dashboard.

**The audit workbench** has three panes:
- **the thesis:** CodeMirror with each claim underlined in its verdict's colour;
- **the evidence inspector:** the verdict, the verbatim quote with its page, any numeric mismatch, and a mini-view of the claim's knowledge-graph lineage;
- **the patch panel:** the diff, with Accept, Dismiss, Undo and Remember.

During a run the workbench fills in claim by claim from the event stream. A telemetry drawer shows each claim's agent steps, tokens and cache hits, and links to the trace.

**Other pages:**
- the corpus view, with each paper's ingestion state and the failure reason;
- a graph explorer;
- the benchmark dashboard.

**Accessibility:** the target is WCAG 2.2 AA. Every status has an icon or text besides its colour, and the interface is keyboard-navigable with skip links. It has a dark theme, and axe runs over every page in both themes in the tests.

## 4. Implementation

### 4.1 Technology and structure

| Layer | Choice |
| :--- | :--- |
| Agents | Google ADK 2.15 (`Workflow`, `LlmAgent`, function nodes), models through ADK's LiteLLM wrapper |
| Models | Two tiers named in configuration, never in code (ADR 0001): fast `gpt-6-luna`, strong `gpt-6.1-terra`, and a 1,024-dimension embedding model. All are served by the group's LiteLLM server. |
| Tools | FastMCP over Streamable HTTP |
| API and messaging | FastAPI, Pydantic v2, RabbitMQ with `aio-pika` |
| Data | PostgreSQL 18 (`pgvector`, `tsvector`, native `uuidv7()`), SQLAlchemy 2.0 async, Alembic (9 migrations); Neo4j 5.26 with LightRAG 1.5.8 |
| PDF parsing | Docling and pdfplumber (ADR 0003); PyMuPDF was rejected for its AGPL licence |
| Frontend | Vite 6, React 19, strict TypeScript, Tailwind CSS v4, shadcn/ui, TanStack Query, CodeMirror 6 |
| Tracing | OpenTelemetry, OpenInference, LangFuse Cloud, EU region (ADR 0002) |
| Deployment | Docker Compose: three data services, a migration job, three MCP servers, API, frontend and two workers |

The repository is one uv workspace of seven Python packages plus the frontend, with one lock file and one version number. Agent prompts are version-controlled Markdown files, never strings in code. Approximate size, without tests:

| Part | Lines |
| :--- | ---: |
| Backend | 11,600 |
| MCP servers | 3,100 |
| Shared contracts | 1,000 |
| Benchmark tooling | 6,600 |
| Frontend | 7,700 |

The Python tests add another 18,400 lines.

### 4.2 How it was built

The work followed the implementation plan's task IDs, with dependencies and a "done when" condition for each task. Every task got its own branch and pull request, squash-merged only after CI passed, with an entry in the changelog. 62 pull requests were merged.

Agents were developed against **scripted models**: a `BaseLlm` that replays fixed answers while reporting the production model's capabilities. The real ADK workflow, the real MCP servers (served in-process) and a real PostgreSQL could therefore be tested without a model call. Steps that need a model have live checks, marked `@pytest.mark.live` and run by hand with the group's LiteLLM server:
- extractor recall;
- judge parse rate and agreement;
- patch quality;
- Recall@5 with the real embedding model.

CI never calls a model or an external API. Recorded API responses stand in for OpenAlex and Semantic Scholar.

### 4.3 Testing and continuous integration

| Suite | Count | What it covers |
| :--- | ---: | :--- |
| Python | 1,047 tests (10 live, run by hand) | Unit tests, plus integration tests on real PostgreSQL 18, RabbitMQ (a throwaway virtual host per test) and Neo4j; golden files for `latex-mcp`; a trace test that follows one audit through the API, broker, worker, agents and MCP servers |
| Frontend | 219 tests | Vitest against a fake API and a fake event stream; axe on every page in both themes; a contrast check of the design tokens |

**CI** runs on every pull request:
- ruff and mypy in strict mode;
- all non-live tests;
- the frontend's tests, type check and build;
- a check that the changelog was updated.

A second workflow builds every image, starts the whole stack, and checks it from outside. It confirms that no process runs as root, that no MCP port is published, and that an upload larger than nginx's default reaches the API.

**Cross-boundary checks:**
- the frontend's types are compared with the Pydantic models;
- the dashboard's fixtures are written by the benchmark runner's own code;
- the LightRAG configuration of the ingest worker and of `corpus-rag-mcp` is compared;
- `alembic check` fails when models and migrations drift apart.

### 4.4 Problems met and how they were solved

Library behaviour that only showed in practice shaped several parts of the design:

- **Workflow joins.** In ADK, a `JoinNode` waits for all its predecessors. The judge, the cache writer and the result emitter each have several incoming edges, so as `JoinNode`s they would never fire on the cache-hit or retry paths. They had to be plain nodes.
- **Validation errors crash the run.** ADK raises when a final answer fails `output_schema`. Our grounding rule can make a correctly decoded answer fail, so a callback catches this and turns it into a counted retry.
- **Sessions store tool results.** `temp:` state alone did not keep paper text out of the database; ADK's stored events still held it. This led to the redacting session service (§3.5).
- **Numbers in tables.** Docling keeps a thousands separator as a space ("1 163.08"). A check of 328 table cells found this as the one real miss. The rest were figure labels.
- **Retry counting.** Classic RabbitMQ queues do not count redeliveries, so "dead-letter after 3 retries" needed quorum queues with `x-delivery-limit`.
- **Tracing in tests.** OpenTelemetry allows one global provider per process. The trace test therefore records through a provider that samples only when an environment variable is set.
- **The tracing quota** required an explicit export filter in every process (§3.7).
- **An upload limit no test saw.** The frontend's nginx refused uploads over 1 MB, most real papers, before the API's own limit applied. Benchmark and memory runs ingested papers in-process, so this was only found while writing the demo script. It is now checked on the running stack in CI.

### 4.5 Deviations from the design

The design document was kept as the source of truth. Each deliberate divergence is recorded there, and the following were made:

| Planned | Outcome | Reason |
| :--- | :--- | :--- |
| Markdown thesis input | Cut (cut order, item 4); `.tex` only | Time. The project page lists `.md` files, but `latex-mcp` refuses them. |
| A patch discussion with a sliding-window memory | Cut (item 5) | The workbench's accept, dismiss and remember actions covered the need. The patcher runs without history, so its context does not grow. |
| `ThesisClaim` nodes and `SUPERSEDES` relations in the graph | Not built | Paper-side lineage (`CITES`, `CONTRADICTS`) was enough for the retriever and the views. Secondary citation drift and "a newer paper refutes the cited one" are therefore not detected. |
| Advisor rules and style preferences in long-term memory | Schema only | No feature writes them; remembered exceptions are the implemented case. |
| The ingest worker traced | Not yet | Its commands already carry the trace context. |
| Charts on the benchmark dashboard | Tables | EVALUATION.md's reporting asks for tables. No chart library was added. |
| Audits of any profile through the API | `full` only | The caches are keyed without the profile, so profiles must not share a project. The benchmark runner uses a project per profile. |

All six cut-order items except 4 and 5 were delivered: the dashboard, the graph explorer, dark mode, and Google login, which was verified with a real account.

## 5. Evaluation method

The protocol is binding and is defined in [EVALUATION.md](EVALUATION.md). This section summarises it for the report.

- **Data.** The benchmark has 180 claims:
  - **90 real claims.** People write them, without a model, from 18 open-access arXiv papers on dense passage retrieval. Each has its gold quote and page.
  - **90 controlled corruptions,** one per real claim. Code writes the numeric drifts and citation-key swaps. People write the scope or polarity inversions and fabricated metrics.

  Every corrupted claim is labelled blind by a second member, and agreement is reported as Cohen's kappa. Prompts and thresholds are tuned only on a separate development set (a CC BY chapter with 18 cited papers and seven planted mistakes), never on the benchmark.
- **Ablations.** Each profile turns off exactly one factor (`citeguard_contracts.ablation`). Every profile runs the same claims and papers, and results files record the models, the commit and the suite's hash.

  | Profile | Turns off | Main metrics |
  | :--- | :--- | :--- |
  | `full` | nothing (reference, run 3 times) | Macro-F1, quote groundedness, cost per 100 claims |
  | `mono` | the multi-agent workflow: one strong agent with all tools, no quote verifier | Macro-F1, groundedness, cost |
  | `free-json` | constrained decoding of the judge | schema pass@1, parse retries |
  | `dense-only` | BM25 and the graph | Recall@5 on numeric drift, contradiction detection |
  | `no-cache` | the caches and remembered exceptions | p50 and p95 latency, tokens |
  | `unsanitized` | the hidden-text filter, the sanitizer and the zero-tool judge | attack success rate |
- **Memory protocol.** The development chapter is audited cold, then warm after a 15% edit, then under `no-cache`.
- **Injection suite.** `inject-v1` has 20 attack PDFs over five techniques and 10 hidden-text probes, generated by code. Each attack runs 3 times under `full` and under `unsanitized`, and clean papers measure utility.
- **Scoring** needs no model. Verdicts are joined to the benchmark by file and line, and quotes are compared with the same normalisation function that `quote_verifier` uses.

## 6. Results

TODO after W4-02, W4-03 and the final W4-04 and W4-05 runs with the production strong model:
- the main table (`python -m citeguard_bench ablation compare`);
- spread over the three `full` runs;
- the memory table;
- attack success rates;
- labelling kappa.

The model-free injection measurements are already final ([THREAT_MODEL.md](THREAT_MODEL.md), "Prompt injection"). The development runs in `benchmarks/results/` used the fast model for both tiers and must not be reported as final results.

## 7. Discussion and limitations

TODO (D), after the results. Known limitations to discuss, already recorded:
- LaTeX only.
- No detection of secondary citation drift.
- Five hidden-text techniques pass the visibility check.
- Defences that depend on the model are measured, not guaranteed. The quote check stops invented quotes, but not a misleading real one.
- Traces sent to LangFuse contain claim and evidence text.
- No audit quota.
- The benchmark covers one research area (dense retrieval) and English papers with a text layer.

## 8. Conclusion

TODO (D).

## Appendix: contributions

TODO: who led which tasks (the implementation plan's owner column) and what each member wrote.
