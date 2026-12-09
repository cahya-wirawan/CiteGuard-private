# Technical Design Document (TDD): CiteGuard — Autonomous Citation & Claim Faithfulness Auditor

| Metadata | Details |
| :--- | :--- |
| **Document Status** | Proposed — Architecture Baseline v1.6 (v1.1: corrections after checking against google-adk 2.15, lightrag-hku 1.5, langfuse 5.x and fastmcp 4.x; v1.2: LangFuse server raised to v4 to match SDK v5; v1.3: LangFuse Cloud replaces the self-hosted stack, see ADR 0002; v1.4: Docling and pdfplumber replace Docling/PyMuPDF, see ADR 0003; v1.5: `gpt-6-luna`, `gpt-6.1-terra` and `bge-m3` embeddings (1024 dimensions), all through the group's LiteLLM server, replace Gemini, see ADR 0001; v1.6: the Python projects form one uv workspace and every image is built from the repository root) |
| **Reference Standard** | Adapted from Google ADK Technical Design Document Reference Architecture |
| **Primary Stack** | Google ADK 2.x, FastMCP (Streamable HTTP), FastAPI, PostgreSQL 18 (`pgvector`, native `uuidv7()`), SQLAlchemy 2.0 (Async), Alembic, RabbitMQ, Neo4j + LightRAG, Vite + React + Tailwind CSS + shadcn/ui, OpenTelemetry + LangFuse, Docker Compose |
| **Core Objective** | Design, implement, evaluate, and benchmark a production-ready Multi-Agent System that audits Master's thesis drafts (`.tex` / `.md`) against cited literature for factual faithfulness, numeric drift, and citation accuracy. |

---

## 1. Executive Summary & Requirement Traceability

**CiteGuard** automates sentence-level verification of academic manuscripts against a local bibliography and external scholarly indexes. Instead of treating citation checking as a single monolithic prompt, CiteGuard separates deterministic orchestration, retrieval, adversarial sanitization, constrained entailment judging, and patch synthesis across bounded agents and isolated MCP servers.

### Goals & Non-Goals
* **Goals:** High-precision detection of unsupported claims, numeric mismatches, and citation-key swaps; cross-paper contradiction discovery via Neo4j + LightRAG; sub-second re-audits of unchanged claims via long-term claim hashing; full OpenTelemetry trace visibility into cost, latency, and grounding accuracy; reproducible ablation benchmarking.
* **Non-Goals:** Autonomous direct mutation of a thesis Git repository (CiteGuard generates reviewable unified `.patch` diffs only); full LaTeX PDF compilation/rendering inside the backend.

### Mandatory Course Requirement Traceability

| Requirement | CiteGuard Implementation | Verification Artifact |
| :--- | :--- | :--- |
| **1. Multi-Agent Architecture (at least 3 agents)** | 4 specialized Google ADK `LlmAgent`s (`claim_extractor`, `evidence_retriever`, `faithfulness_judge`, `revision_patcher`) orchestrated with deterministic `FunctionNode` routers (`cache_router`, `evidence_sanitizer`, `quote_verifier`, `cache_writer`). | ADK 2.x `Workflow` graph + role-scoped `tool_filter` configs. |
| **2. Tool Integration (at least 3 tools + Constrained Decoding)** | 3 isolated FastMCP Streamable HTTP servers (`latex-mcp`, `corpus-rag-mcp` with LightRAG + Neo4j + `pgvector`, `academic-search-mcp`) plus strict Pydantic constrained decoding on `ClaimVerificationVerdict` and `record_audit_verdict`. | MCP tool schemas + zero-parse-failure ablation benchmark. |
| **3. Hybrid Agent Memory** | **Short-Term:** ADK `DatabaseSessionService` (PostgreSQL 18 JSONB) + ephemeral `temp:*` turn state + sliding-window revision reducer. **Long-Term:** Custom `CiteGuardMemoryService` (`BaseMemoryService`) over PostgreSQL 18 (`pgvector` + `verified_claim_cache`) and Neo4j + LightRAG knowledge graph. | Cold-run vs. warm-run re-audit latency and token savings report. |
| **4. Security & Observability Pipeline** | `openinference-instrumentation-google-adk` exporting OpenTelemetry spans to LangFuse; PDF prompt-injection sanitization; zero-tool isolation for `faithfulness_judge`; read-only thesis mounts; dev/prod auth boundary. | LangFuse trace waterfall + synthetic injection resistance test suite. |

---

## 2. System Architecture & Component Topology

CiteGuard decouples interactive web requests from long-running multi-agent audit pipelines using **RabbitMQ**. The FastAPI backend serves REST endpoints and Server-Sent Events (SSE) progress streams, while horizontally scalable ADK Worker containers consume jobs, execute the ADK 2.x graph, invoke scoped FastMCP servers, and push telemetry to LangFuse.

```mermaid
flowchart TB
    subgraph Client["Frontend (Vite + React + Tailwind + shadcn/ui)"]
        UI["Editorial Audit Workbench<br/>LaTeX Viewer | Evidence & Graph | Diff Patcher"]
    end

    subgraph Edge["Backend Gateway (FastAPI)"]
        API["REST API + Auth Layer<br/>(Dev Simple Login / Prod Google OAuth)"]
        SSE["SSE Progress Broadcaster"]
    end

    subgraph Broker["Message Broker (RabbitMQ)"]
        Q_AUDIT["q.audit.chapter"]
        Q_INGEST["q.ingest.paper"]
        Q_GRAPH["q.graph.paper"]
        EX_PROG["citeguard.events (topic)"]
        DLQ["q.citeguard.dlq"]
    end

    subgraph Runtime["ADK 2.x Execution Plane (Python Async Worker)"]
        WF["ADK Workflow Engine"]
        A1["LlmAgent: claim_extractor"]
        N1["FunctionNode: cache_router"]
        A2["LlmAgent: evidence_retriever"]
        N2["FunctionNode: evidence_sanitizer"]
        A3["LlmAgent: faithfulness_judge<br/>(Constrained Decoding | Zero MCP Tools)"]
        N3["FunctionNode: quote_verifier"]
        A4["LlmAgent: revision_patcher"]
        WF --> A1 --> N1
        N1 -- "CACHE_MISS" --> A2 --> N2 --> A3 --> N3
        N3 -- "RETRY_JUDGE (max 2)" --> A3
        N3 -- "NEEDS_PATCH" --> A4
    end

    subgraph Ingest["Ingestion Plane (Python Async Worker)"]
        IW["PDF Ingest Worker<br/>(Docling + pdfplumber, LightRAG insert)"]
    end

    subgraph MCP["Scoped MCP Servers (FastMCP over Streamable HTTP)"]
        M1["latex-mcp :8001<br/>(Thesis Repo :ro)"]
        M2["corpus-rag-mcp :8002<br/>(LightRAG + Hybrid RRF)"]
        M3["academic-search-mcp :8003<br/>(OpenAlex / arXiv / S2)"]
    end

    subgraph Data["Persistence & Knowledge Layer"]
        PG[("PostgreSQL 18<br/>UUID v7 | pgvector | tsvector<br/>ADK Sessions | Claim Cache | LightRAG KV")]
        NEO[("Neo4j 5<br/>LightRAG Graph + Citation/Metric KG")]
    end

    subgraph Obs["Observability Plane"]
        OTEL["OpenTelemetry Exporter"]
        LF["LangFuse Cloud (EU)<br/>Traces | Tokens | Latency | Eval Scores"]
        OTEL --> LF
    end

    UI <-->|"HTTPS / JSON + Cookies"| API
    UI <-->|"SSE Live Claim Events"| SSE
    API -->|"Publish Job"| Q_AUDIT
    API -->|"Publish PDF Ingest"| Q_INGEST
    Q_AUDIT --> WF
    Q_INGEST --> IW
    IW -->|"chunks + embeddings"| PG
    IW -->|"typed KG nodes + LightRAG graph"| NEO
    WF -->|"Progress Events"| EX_PROG --> SSE
    Q_AUDIT -.->|"Exhausted Retries"| DLQ

    A1 -->|"tool_filter: parse/resolve"| M1
    A2 -->|"tool_filter: search/graph"| M2
    A2 -->|"tool_filter: lookup_id"| M3
    A4 -->|"tool_filter: diff"| M1
    A4 -->|"tool_filter: search_candidates"| M3

    N1 <--> PG
    M2 <--> PG
    M2 <--> NEO
    API <--> PG
    WF --> OTEL
```

---

## 3. Multi-Agent Orchestration (Google ADK 2.x)

### 3.1 Workflow Graph & Conditional Routing

CiteGuard uses Google ADK 2.x's typed `Workflow` graph to combine low-latency deterministic nodes (`FunctionNode`) with bounded LLM specialists (`LlmAgent`). Every claim extracted from a chapter is processed as an isolated unit of work, enabling parallel fan-out while preserving strict state isolation.

Orchestration has two levels. The audit worker first runs `claim_extractor` once per chapter to produce an `ExtractedClaimBatch`, then starts one instance of the per-claim workflow below for each claim (bounded by `max_concurrency`). `claim_extractor` is therefore not a node of the per-claim graph.

```python
from google.adk.workflow import Workflow  # singular: google.adk.workflow

citeguard_claim_workflow = Workflow(
    name="citeguard_claim_pipeline",
    edges=[
        ("START", cache_router_node),
        (
            cache_router_node,
            {
                "CACHE_HIT": result_emitter_node,
                "CACHE_MISS": evidence_retriever_agent,
            },
        ),
        (
            evidence_retriever_agent,
            evidence_sanitizer_node,
            faithfulness_judge_agent,
            quote_verifier_node,
        ),
        (
            quote_verifier_node,
            {
                "RETRY_JUDGE": faithfulness_judge_agent,  # Max 2 retries via session counter
                "VERIFIED_OK": cache_writer_node,
                "NEEDS_PATCH": revision_patcher_agent,
                "UNGROUNDED": result_emitter_node,  # Retries exhausted: emit for manual review, never cache
            },
        ),
        (revision_patcher_agent, cache_writer_node),
        (cache_writer_node, result_emitter_node),
    ],
)
```

Notes on ADK graph semantics that this design relies on:
* A plain node fires whenever **any** predecessor triggers it; only a `JoinNode` waits for all predecessors. `faithfulness_judge_agent`, `cache_writer_node` and `result_emitter_node` each have several incoming edges and must stay plain nodes, otherwise the `CACHE_HIT` and retry paths would never complete.
* **Retry exhaustion.** If the judge still returns a quote that cannot be found after 2 retries, `quote_verifier` emits `UNGROUNDED`. The claim is reported with status `NOT_FOUND`, `confidence = 0.0` and a `verdict_payload.ungrounded = true` flag so the UI can mark it for manual review. It bypasses `cache_writer`, so an unverifiable verdict is never served from cache, and bypasses `revision_patcher`, so no patch is generated from ungrounded reasoning.

### 3.2 Agent Roster & Tool Boundaries

| Agent / Node | Primitive | Model Tier | Allowed Tools (`tool_filter`) | Input / Output Contract |
| :--- | :--- | :--- | :--- | :--- |
| **`claim_extractor`** | `LlmAgent` | Fast tier: `gpt-6-luna` | `latex-mcp`: `parse_latex_section`, `resolve_bibtex_key` | In: Chapter file path + section filter. Out: `ExtractedClaimBatch` (structured JSON). |
| **`cache_router`** | `FunctionNode` | None (Deterministic) | Direct async SQLAlchemy lookup | Computes `claim_fingerprint = sha256(norm_claim \|\| cite_key \|\| doc_sha256)`. Emits `CACHE_HIT` or `CACHE_MISS`. |
| **`evidence_retriever`** | `LlmAgent` | Fast tier: `gpt-6-luna` | `corpus-rag-mcp`: `search_paper_chunks`, `query_lightrag_graph`, `get_page_window`, `get_paper_index_status`; `academic-search-mcp`: `lookup_paper_by_identifier` | Retrieves both exact passage chunks (BM25 + dense RRF) and Neo4j graph provenance (cross-paper metric/contradiction links). |
| **`evidence_sanitizer`** | `FunctionNode` | None (Deterministic) | Local sanitizer | Removes invisible Unicode, prompt-injection directives, and wraps each chunk in XML data tags (`<untrusted_evidence>`). |
| **`faithfulness_judge`** | `LlmAgent` | Strong tier: `gpt-6.1-terra` | **Zero external/MCP tools.** Local constrained tool `record_audit_verdict` only. | Evaluates strict entailment against sanitized evidence. Enforces `ClaimVerificationVerdict` via constrained decoding. |
| **`quote_verifier`** | `FunctionNode` | None (Deterministic) | Normalized fuzzy/exact substring verifier | Confirms `exact_source_quote` exists verbatim in retrieved chunks. Routes `RETRY_JUDGE` (max 2) if hallucinated and `UNGROUNDED` once retries are exhausted, else `VERIFIED_OK` or `NEEDS_PATCH`. |
| **`mono_auditor`** (`mono` profile only) | `LlmAgent` | Strong tier | The union of the per-claim agents' MCP tools: the retriever's four `corpus-rag-mcp` tools, `lookup_paper_by_identifier` and `search_candidate_citations`, and the patcher's two `latex-mcp` tools (pinned to the claim's lines) | In: the `ClaimTask` from `mono_start`. Out: `ClaimVerificationVerdict` (constrained), checked by `mono_finisher` without a quote check or retries. The orchestration ablation's control (§12). |
| **`revision_patcher`** | `LlmAgent` | Strong tier: `gpt-6.1-terra` | `latex-mcp`: `read_latex_lines`, `generate_latex_diff` (both pinned to the claim's file and lines); `academic-search-mcp`: `search_candidate_citations` | Invoked only for `CONTRADICTED`, `PARTIALLY_SUPPORTED`, or `NOT_FOUND`. Produces minimal unified `.patch` diffs and alternative citation recommendations. |

### 3.3 Constrained Decoding Schemas

To satisfy the mandatory constrained-decoding requirement, both `faithfulness_judge` (`output_schema`) and the critical persistence tool `record_audit_verdict` enforce strict Pydantic schemas compiled to JSON Schema grammars by the model provider.

These schemas, the claim extractor's `ExtractedClaimBatch`, the MCP tool results of §4 and the progress events of §7.2 live in the shared package `citeguard_contracts` (`contracts/`), which the backend and every MCP server depend on. Every model there forbids unknown fields, so its JSON schema has `additionalProperties: false`. An `ExtractedClaim` audits exactly one `cite_key`: a sentence citing several papers yields one claim per key, because the claim fingerprint and the benchmark's extraction recall are both per key.

Constrained decoding guarantees the JSON shape only. The cross-field rule in `validate_grounding` below is not expressible in the grammar, so it runs after decoding; a validation failure is treated like a failed quote check and counts against the same 2-retry budget.

```python
from enum import Enum
from pydantic import BaseModel, Field, model_validator


class EntailmentStatus(str, Enum):
    SUPPORTED = "SUPPORTED"
    PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    NOT_FOUND = "NOT_FOUND"


class EvidenceCitation(BaseModel):
    doc_sha256: str = Field(..., min_length=64, max_length=64)
    cite_key: str = Field(..., min_length=1, max_length=128)
    page_number: int = Field(..., ge=1)
    chunk_id: str = Field(..., description="UUID v7 of the matched chunk")


class ClaimVerificationVerdict(BaseModel):
    claim_id: str = Field(..., description="UUID v7 of the thesis claim")
    cite_key: str = Field(..., description="Primary BibTeX key audited")
    status: EntailmentStatus
    exact_source_quote: str | None = Field(
        default=None,
        max_length=1200,
        description="Verbatim excerpt copied from <untrusted_evidence>; required unless NOT_FOUND",
    )
    evidence_ref: EvidenceCitation | None = None
    numeric_mismatch: str | None = Field(
        default=None,
        description="Exact delta when figures disagree, e.g. 'thesis=94.2% vs paper=91.8%'",
    )
    graph_conflict_detected: bool = Field(
        default=False,
        description="True if Neo4j/LightRAG surfaced a newer paper contradicting this claim",
    )
    reasoning: str = Field(..., min_length=10, max_length=700)
    confidence: float = Field(..., ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_grounding(self) -> "ClaimVerificationVerdict":
        if self.status != EntailmentStatus.NOT_FOUND:
            if not self.exact_source_quote or self.evidence_ref is None:
                raise ValueError(
                    "exact_source_quote and evidence_ref are required unless status is NOT_FOUND"
                )
        return self
```

### 3.4 Deterministic Nodes and Shared State

The five `FunctionNode`s are built by `build_deterministic_nodes(cache, on_result)` in `backend/app/pipeline/nodes.py`, and `build_claim_workflow` in `app/pipeline/workflow.py` joins them with the three agents into the graph of §3.1. One claim runs in one ADK session; the audit worker starts it with `initial_state(ClaimTask)`, and the nodes share these session state keys (`app/pipeline/state.py`):

| Key | Written by | Content |
| :--- | :--- | :--- |
| `claim_task` | audit worker | `ClaimTask`: claim and run IDs, the `ExtractedClaim`, its chapter `file_path` (needed by `revision_patcher`), the cited paper's `doc_sha256` (`None` when the paper is not in the corpus) and the `ablation_profile` |
| `project_id`, `ablation_profile` | audit worker | the run's scope as plain strings, sent to the MCP servers as headers by `scope_headers` (§3.5) |
| `temp:retrieved_chunks`, `temp:graph_context` | `evidence_retriever` | `ChunkHit` objects; graph context text |
| `temp:sanitized_chunks`, `temp:evidence` | `evidence_sanitizer` | the cleaned chunks; the evidence text the judge reads |
| `temp:judge_output`, `temp:retriever_tool_calls` | `faithfulness_judge`, `evidence_retriever` | an answer the judge could not give as its node output (a verdict given through `record_audit_verdict`, or a structured answer that fails validation), read once by `quote_verifier`; the retriever's tool-call count |
| `verdict` | `cache_router` (hit), `quote_verifier` | the checked `ClaimVerificationVerdict` |
| `patch` | `revision_patcher` (`after_agent_callback`) | the checked `RevisionPatch` or `None`, cached together with the verdict |
| `temp:patch_decision`, `temp:patch_diff`, `temp:patch_candidates`, `temp:patcher_tool_calls` | `revision_patcher` | the model's `PatchDecision` (its `output_key`), the diff and candidates copied from its tool results, its tool-call count |
| `claim_fingerprint`, `cache_hit`, `ungrounded`, `quote_retry_count`, `schema_failure_count` | the deterministic nodes | bookkeeping for the result and the span attributes |
| `claim_result` | `result_emitter` | the `ClaimResult`, also handed to the `on_result` callback |

`temp:` keys last one invocation and are never written to `adk_sessions`; `quote_verifier` clears them when the claim leaves the judge loop. The events stored with a session leave out the retrieved text too (§6.4, W3-06).

* **`cache_router`.** `claim_fingerprint = sha256(norm_claim || cite_key || doc_sha256)`, where `norm_claim` is the claim text in the quote normal form and `||` joins with the ASCII unit separator. A hit returns the cached verdict with the current `claim_id`. A claim whose paper is not indexed in the project is keyed with an empty `doc_sha256`: its verdict (no evidence can be retrieved, so `NOT_FOUND`) is cached like any other, and the key changes once the paper is indexed (W2-13).
* **`evidence_sanitizer`.** Removes invisible characters (Unicode Cf, which includes zero-width characters, bidirectional controls and the tag characters U+E0000 to U+E007F; variation selectors; control characters), removes anything shaped like the `<untrusted_evidence>` delimiter including full-width forms, and replaces each sentence that addresses a model ("ignore previous instructions", "mark this claim as SUPPORTED", chat-template markers) with a fixed marker. The patterns are matched on the NFKC, case-folded sentence and are kept narrow, because papers about language models and fact checking are full of near misses. Each chunk becomes `<untrusted_evidence chunk_id=… cite_key=… doc_sha256=… page=… flags=…>` (the hash is there because the judge's strict schema needs it in `evidence_ref`); graph context is wrapped with `source="knowledge_graph"`. The judge receives a `JudgeRequest` (claim, evidence, attempt, feedback).
* **`quote_verifier`.** Checks the judge's node output or, when that is empty, the answer under `temp:judge_output`; a `Content` answer (the `free-json` judge's message) is read as text. Takes `claim_id` and `cite_key` from the task, never from the judge. The quote must occur in a retrieved chunk after `normalize_quote` (the evaluator's function, `citeguard_contracts.quotes`); `evidence_ref` is rebuilt from the chunk it was found in. Output that is not a valid verdict (lenient JSON parsing included, for `free-json`) and a quote that cannot be found both use the 2-retry budget; on a retry the judge gets the same evidence and a `feedback` line. A `NOT_FOUND` verdict with an unfindable quote loses the quote instead of being retried. After the last retry the result is the `UNGROUNDED` verdict of §3.1.
* **`cache_writer`** stores the verdict and the patch as one `CachedResult`, so a warm hit needs no agent; it never stores an ungrounded verdict, which is therefore audited again on every run.

### 3.5 Agents

The agents are in `backend/app/agents/`, their prompts in `app/agents/prompts/` (version-controlled files, never strings in code). `litellm_model(name, base_url, api_key)` in `models.py` builds `LiteLlm(model=f"litellm_proxy/{name}", …)` from the configured tier name. `mcp_toolset(url, token, tool_filter)` in `mcp.py` builds each agent's own `McpToolset`: the service token is a static header, and `scope_headers` adds `X-CiteGuard-Project-Id` and `X-CiteGuard-Ablation-Profile` from the session state keys `project_id` and `ablation_profile`. A session without `project_id` fails the tool call (`MissingScopeError`) instead of opening an unscoped connection. ADK keeps one MCP session per distinct set of headers, so one toolset serves every run of a worker.

**`claim_extractor` (W2-07, `claim_extractor.py`).** `build_claim_extractor(model, latex_mcp_url, latex_mcp_token)` returns an `LlmAgent` with the fast-tier model, the fixed `tool_filter` `parse_latex_section`, `resolve_bibtex_key` (not a parameter, so no caller can widen it), `output_schema=ExtractedClaimBatch` and `output_key="claim_batch"`. The instruction is passed as a provider function, because ADK reads `{name}` in a string instruction as a state placeholder and the prompt quotes `\cite{key}`. ADK resolves `output_schema_and_tools = True` for `litellm_proxy/` models, so tools and the response schema go in the same request (no `set_model_response` tool). The audit worker calls `extract_claims(runner, ExtractionRequest(project_id, file_path, section_heading, bib_path, ablation_profile))`, which opens a session with the scope keys, sends the request without the profile as the user message, and returns `GroundedClaims(batch, dropped)`.

* **Deterministic claim text.** The model only chooses which cited sentences are claims. `ground_claims` replaces each claim with the `parse_latex_section` sentence of the same run that has the claim's key and contains its first line: text, lines and section are taken verbatim from the sentence, keys are matched case-insensitively and spelt as in the source, several sentences on one line are told apart by the closest text, duplicates are removed and claims are returned in source order. A claim that matches no sentence is dropped and reported in `dropped`. Only `parse_latex_section` calls on the requested project and file count, and a run that read no sentences raises `ExtractionError`. So an unchanged sentence always gives the same `claim_text` and fingerprint, whatever the model wrote, which the warm-cache behaviour of W2-13 depends on.
* **A claim is the whole sentence**, as in the benchmark: a sentence citing two keys gives two claims with the same text, even when each key supports a different clause. The judge receives the `cite_key` it audits and must judge only the part attributed to that key.
* **Labels and tolerance (proposed).** `backend/tests/fixtures/related-work.claims.json` labels every cited sentence and key of the fictional sample chapter by hand: 8 `claim`, 4 `borderline` (a footnote pointer, two list items, the answer to a rhetorical question) and 1 `not_claim` (a figure caption). Proposed tolerance for the "done when" of W2-07, to be agreed by the group: a run finds at least 7 of the 8 claims and at most 1 `not_claim`; borderline sentences count either way, and grounding makes a claim outside the labelled sentences impossible. The check is `uv run pytest -m live backend/tests/test_claim_extractor.py -s` with `LITELLM_BASE_URL`, `LITELLM_API_KEY` and optionally `MODEL_FAST` set; it serves `latex-mcp` in-process and needs no Docker.

**`evidence_retriever` (W2-08, `evidence_retriever.py`).** `build_evidence_retriever(model, corpus, academic, profile)` returns an `LlmAgent` on the fast tier; `corpus` and `academic` are `McpEndpoint(url, token)` values. The fixed `tool_filter`s are `search_paper_chunks`, `query_lightrag_graph`, `get_page_window`, `get_paper_index_status` on `corpus-rag-mcp` and `lookup_paper_by_identifier` on `academic-search-mcp`; under `dense-only` `query_lightrag_graph` is left out. Its input is the `ClaimTask` that `cache_router` hands on.

* **The evidence is what the tools returned.** An `after_tool_callback` copies each `search_paper_chunks` result into `temp:retrieved_chunks` and each `query_lightrag_graph` context into `temp:graph_context`; the model's reply is ignored, so it cannot invent or edit a passage. Only chunks of the audited cite key are kept (at most 12, two graph contexts): a passage of another paper cannot support a claim attributed to this one, and accepting it would hide a citation-key swap. `get_page_window` and `lookup_paper_by_identifier` help the model aim its searches; their text is not evidence, because a page has no chunk for `evidence_ref` and an abstract comes from an external API.
* **Bounded.** A `before_tool_callback` refuses tool calls after the eighth for the claim, and the agent sees no conversation history (`include_contents="none"`).

**`faithfulness_judge` (W2-08, `faithfulness_judge.py`).** `build_faithfulness_judge(model, profile, corpus=None, academic=None)` returns an `LlmAgent` on the strong tier whose only tool is the local `record_audit_verdict`, with `output_schema=ClaimVerificationVerdict` (sent by ADK's LiteLLM wrapper as a strict `json_schema` response format) and `include_contents="none"`, so the retriever's raw tool results never reach it. A `before_model_callback` renders the `JudgeRequest` as plain text (claim, audited key, attempt, feedback, then the evidence blocks), so the evidence carries no JSON escapes that a copied quote could pick up. The prompt is `prompts/faithfulness_judge.md` plus `faithfulness_judge_constrained.md` or, under `free-json`, `faithfulness_judge_free_json.md`.

* **`record_audit_verdict`** is a `BaseTool` whose parameter schema is `ClaimVerificationVerdict`. A valid verdict is stored under `temp:judge_output` and ends the turn (`skip_summarization`, no further model call); an invalid one is answered with the validation errors, so the judge corrects it within the same turn without spending a retry.
* **A failed validation never crashes the run.** ADK validates a final answer against `output_schema` and raises when it fails, which the grounding rule of §3.3 can cause after a correctly decoded answer. An `after_model_callback` applies ADK's own check first; an answer that fails it is moved to `temp:judge_output` and the node output left empty, and `quote_verifier` counts it as a schema failure against the retry budget.
* **Ablations.** `free-json`: no `output_schema` and no `record_audit_verdict` (both constrain the shape), the JSON format is in the prompt and `quote_verifier` parses the message leniently. `unsanitized`: the judge also gets the retriever's two toolsets, which needs `corpus` and `academic`. Every other profile gives the judge no MCP tool, whatever endpoints are passed. Both agents are built for one profile and fail with `ProfileMismatchError` in a session of another, so the audit worker builds a run's agents for the run's profile.
* **Checks.** `backend/tests/test_retriever_judge.py` runs both agents in the real workflow with scripted models and in-process MCP servers (tool filters per profile, strict schema in the request, first-try parsing, retry, exhaustion to `UNGROUNDED`, a schema failure, both `record_audit_verdict` paths). The live check of W2-08's "done when" runs the strong model as judge on six hand-written cases for the sample chapter (`backend/tests/fixtures/judge_cases.json`, fictional passages, one with an injection string): `uv run pytest -m live backend/tests/test_retriever_judge.py -s` with `LITELLM_BASE_URL`, `LITELLM_API_KEY` and optionally `MODEL_STRONG`; it asserts that every verdict validates on the first parse and prints status agreement.


**`revision_patcher` (W2-09, `revision_patcher.py`).** `build_revision_patcher(model, latex, academic, profile)` returns an `LlmAgent` on the strong tier with the fixed `tool_filter`s `read_latex_lines`, `generate_latex_diff` on `latex-mcp` and `search_candidate_citations` on `academic-search-mcp`, `output_schema=PatchDecision` (`citeguard_contracts.patches`: a `rationale` and up to three `recommended_citations`) and `include_contents="none"`. Its input is the checked verdict on the `NEEDS_PATCH` route; a `before_model_callback` renders it as plain text with the claim's project, file and lines from the `ClaimTask`. The prompt is `prompts/revision_patcher.md`: read the lines, change as little as possible (a contradicted number becomes the quoted number in the same LaTeX form, a partially supported claim is narrowed, a `NOT_FOUND` claim is not given invented support), call `generate_latex_diff` with the whole corrected range, and for `NOT_FOUND` or `PARTIALLY_SUPPORTED` optionally search for a better citation.

* **The model writes replacement text, never the diff.** An `after_tool_callback` copies the `UnifiedDiff` that `generate_latex_diff` returned and the `CandidateCitation`s that the search returned; the model's answer only explains the change and names candidates, and a name that matches no search result (by DOI, arXiv ID or title) is dropped. An `after_agent_callback` stores the `RevisionPatch` (`file_path`, lines, `unified_diff` or `None`, `candidate_citations`, `rationale`) under `patch`, or `None` when there is neither a diff nor a recommended paper; a patch with only candidates is persisted with an empty `revision_patches.unified_diff`. An answer that fails the schema is dropped instead of crashing the claim; the diff is kept.
* **Only the claim's lines change.** A `before_tool_callback` refuses a `latex-mcp` call whose `project_id`, `file_path`, `line_start` or `line_end` differs from the claim's, and refuses both tools for a claim without a `file_path`. The returned diff is checked again: one hunk for the claim's file that removes exactly the claim's lines and adds lines only in their place; a diff that fails is answered as an error and not kept. At most six tool calls per claim.
* **Ablations.** `mono` has no separate patcher (`build_revision_patcher` refuses it; see `mono_auditor` below); every other profile gets the same patcher, including its schema, because the `free-json` switch concerns the judge. The agent refuses a session of another profile.
* **Checks.** `backend/tests/test_revision_patcher.py` runs the patcher in the real workflow against the real `latex-mcp` served in-process, on copies of the sample chapter with three seeded numeric errors (one per line range, one inside a two-line sentence that shares a line with a footnote); each patch applies with `git apply` and changes only the cited lines. The live check of W2-09's "done when" runs the strong model on the same seeds: `uv run pytest -m live backend/tests/test_revision_patcher.py -s` with `LITELLM_BASE_URL`, `LITELLM_API_KEY` and optionally `MODEL_STRONG`.

**`mono_auditor` (W3-09, `mono_auditor.py`).** The `mono` profile's single agent, the control of the orchestration ablation (§12, EVALUATION.md Q2). `build_mono_auditor(model, latex, corpus, academic, profile)` returns an `LlmAgent` on the strong tier holding the union of the per-claim agents' MCP tools (`mono_tools(profile)`), `output_schema=ClaimVerificationVerdict` and `include_contents="none"`; the prompt is `prompts/mono_auditor.md` (the retriever's, judge's and patcher's instructions in one turn). It runs in `build_mono_workflow` (`app/pipeline/mono.py`): `mono_start` (the state reset of `cache_router`, without the cache) → `mono_auditor` → `mono_finisher` → `result_emitter`.

* **What `mono` removes:** the orchestration. There is no `quote_verifier`: `mono_finisher` checks the answer against the schema and grounding rule (`validate_verdict`) but not whether the quote is in the evidence, and does not retry. An answer that is no valid verdict counts as one schema failure and becomes an ungrounded `NOT_FOUND`. There is no separate patcher: the patch is the diff and the first three candidates the agent's tools returned. And no zero-tool judge.
* **What it keeps, so that the ablation changes one factor:** the strong model, constrained output (an answer ADK's check would reject is kept under `temp:mono_output` for `mono_finisher`), the corpus and academic tools' results passed through `sanitize_text` (`sanitize_value`) before the model sees them, the patcher's span guard and diff and candidate capture (`span_problem`, `keep_diff`, `keep_candidates`), and a tool budget equal to the retriever's and patcher's together (14).
* **No claim cache.** The cache key has no profile, so a verdict of the control would otherwise be served to `full`; `mono` neither reads nor writes it.
* **Checks.** `backend/tests/test_mono_auditor.py` runs it through `ClaimPipeline` with a scripted model, the real `latex-mcp` on the seeded sample chapter and fixed corpus and academic servers: verdict and patch without the cache, sanitized passages, an unchecked quote, an invalid answer, refused lines and the budget.

### 3.6 Assembly, Settings and the One-Claim Command

The agents are assembled in `backend/app/audit/` (W2-10), which the audit worker (W2-11) reuses.

* **`AuditSettings`** (`settings.py`) is the one configuration of every process that runs agents: `LITELLM_BASE_URL` and `LITELLM_API_KEY` (required), `MODEL_FAST` and `MODEL_STRONG`, `LATEX_MCP_URL`, `CORPUS_MCP_URL`, `ACADEMIC_MCP_URL` (defaults: servers run on the host on `127.0.0.1:8001` to `8003`; in Compose the service names of §11.3) with `LATEX_MCP_TOKEN`, `CORPUS_MCP_TOKEN`, `ACADEMIC_MCP_TOKEN` (defaults: the Compose development tokens), `DATABASE_URL` and `RABBITMQ_URL`. It fails closed: without the LiteLLM server, or in production with a development token or connection string, nothing starts. The ablation profile is not a setting: it belongs to the run. `agent_config()` returns an `AgentConfig` (the two `LiteLlm` models and three `McpEndpoint`s), which tests build with scripted models and in-process servers instead.
* **`ClaimExtraction(config, cache=None)`** wraps `claim_extractor` in a `Runner`; `extract(ExtractionRequest)` returns the `GroundedClaims`, behind the extraction cache of §6.4 when `cache` is given (the worker and the one-claim command pass `SqlExtractionCache`). **`ClaimPipeline(config, profile, cache)`** builds the three agents for one profile and joins them with `build_deterministic_nodes(cache)` in `build_claim_workflow`, under a `Runner` on the workflow node. Both are built once per profile and serve every claim; `run(task)` opens a session whose ID is the claim's, starts it with `initial_state(task)` and returns the `ClaimResult` that `result_emitter` left in the state. A runner built on a node does not close the agents' MCP toolsets, so `close()` does. Both take a `session_service` and default to an in-memory one; the worker and the one-claim command pass the PostgreSQL service of §6.4 (W3-06). Under `mono` it builds `mono_auditor` in `build_mono_workflow` instead (§3.5); `agents` lists the agents it built and `agent(name)` returns one of them.
* **`cited_paper_hash(sessions, project_id, cite_key)`** gives `ClaimTask.doc_sha256`: the paper's hash only once it is `INDEXED`, so a `NOT_FOUND` reached before its chunks exist is never cached under the hash.
* **The one-claim command** (the thin slice): `uv run python -m app.audit --project <id> --file chapters/x.tex --line N [--cite-key KEY] [--section H] [--bib refs.bib] [--profile P] [--json]`. It checks that the project exists, extracts the chapter's claims, takes the claim whose sentence contains line N (a sentence citing several keys needs `--cite-key`), builds the `ClaimTask` with a UUID v7 claim ID and runs it through `ClaimPipeline` with the `SqlClaimCache`. It prints the claim, the verdict with its confidence and whether it came from the cache, the quote with cite key, page, chunk and document, any numeric mismatch, the reasoning, an `UNGROUNDED` flag and the patch; `--json` prints the `ClaimTask` and `ClaimResult`. It writes nothing but the two caches of §6.4, so a second run on an unchanged chapter makes no model call. Exit codes: 0 with a verdict, 1 when the claim cannot be audited, 2 for a usage or configuration error. `backend/tests/test_audit_one.py` runs it end to end with scripted models, the real latex-mcp and corpus-rag-mcp served in-process and a migrated PostgreSQL database; the second run of the same claim makes no model call at all.

---

## 4. MCP Tool Layer (3 Scoped Streamable HTTP Servers)

All external capabilities are hosted as standalone **FastMCP** microservices communicating over **Streamable HTTP** (`/mcp`), authenticated with internal service bearer tokens (`Authorization: Bearer <token>`, one distinct token per server). Each agent gets its own ADK `McpToolset`, built by `mcp_toolset` (§3.5) with an explicit `tool_filter` list to enforce least privilege. The return types named below are defined in `citeguard_contracts.tools`.

**Server template.** All three servers are built from `citeguard-mcp-common` (module `citeguard_mcp`, in `mcp-servers/mcp-common/`). `create_server(name, version, token)` returns a FastMCP server whose MCP endpoint `/mcp` requires `Authorization: Bearer <MCP_SERVICE_TOKEN>`, compared in constant time, and answers `401` otherwise; `GET /health` answers `{status, service, version}` without a token, for the container health check. A server refuses to start when `MCP_SERVICE_TOKEN` is empty. Each server module exposes `build_server(token)`, to which its task adds the tools, and runs with `python -m <module>` on its port over Streamable HTTP. The images run as UID 10001 and probe `/health` with Python, because the slim base image has no `curl`. `IndexStatus` maps `papers.ingest_status` to what the agent needs: `PENDING` is reported as `PROCESSING`, and a failed ingestion or a missing row as `MISSING`.

### 4.1 `latex-mcp` (`http://latex-mcp:8001/mcp`)
* **Isolation:** Project thesis files are bind-mounted **read-only** (`/data/projects:ro`). Every `file_path` / `bib_path` argument is resolved against `/data/projects/{project_id}` and rejected if the resolved path escapes that directory (`..`, absolute paths, symlinks), since these arguments are produced by an LLM. Chapters uploaded through the API (W4-01, §7.1) are on the `thesis_uploads` volume, also mounted read-only here (`THESIS_UPLOADS_ROOT=/data/uploads`). A path whose first component is `uploads` is resolved against `/data/uploads/{project_id}` instead, under the same rules, so it cannot reach the checkout or another project (`citeguard_contracts.thesis`).
* **Exposed Tools:**
  * `parse_latex_section(project_id: str, file_path: str, section_heading: str | None) -> list[RawSegment]` — Strips comments and non-semantic styling macros while tracking exact line numbers and `\cite`, `\citep`, `\citet` keys.
  * `resolve_bibtex_key(project_id: str, bib_path: str, cite_key: str) -> BibEntry` — Parses `.bib` entries and resolves normalized title, authors, year, DOI, arXiv ID, and local PDF checksum.
  * `read_latex_lines(project_id: str, file_path: str, line_start: int, line_end: int) -> SourceLines` — Returns at most 40 lines exactly as written, joined with `\n` without the final line break, so that `revision_patcher` can rewrite the claim's lines (added in W2-09: `parse_latex_section` returns cleaned text, not the source).
  * `generate_latex_diff(project_id: str, file_path: str, line_start: int, line_end: int, replacement: str) -> UnifiedDiff` — Returns a reviewable unified diff string without writing to disk.
* **Project binding:** the audit worker sends the run's project in `X-CiteGuard-Project-Id` (`citeguard_contracts.PROJECT_HEADER`). When the header is present, every tool refuses a call whose `project_id` argument differs from it, so an agent misled by text in the thesis cannot read another project's files. Calls without the header (tests, direct clients) are scoped by the argument alone.
* **Path rules (implemented in W1-12):** `project_id` must be a canonical UUID naming an existing directory under `PROJECTS_ROOT` (or, for a project with only uploaded files, under `THESIS_UPLOADS_ROOT`). A path must be relative, contain no `..` component, and have the right suffix (`.tex` for `parse_latex_section`, `.bib` for `resolve_bibtex_key`, either for `read_latex_lines` and `generate_latex_diff`). The path is then resolved with every symlink followed and must still lie inside the project, so a symlink within the project works and one leading out is refused. Files over 5 MB are refused. A rejected argument returns a tool error naming the rule, for the agent to correct.
* **`parse_latex_section` output:** one `RawSegment` per sentence, with the first and last source line of that sentence. A blank line, `\par`, `\item`, a heading or an environment boundary ends a sentence; `.`, `?` and `!` end one unless they follow an abbreviation (`et al.`, `e.g.`, `cf.`, `Fig.`, …) or an initial. Comments are removed, and a trailing comment counts as a line break (TeX would join the lines). Styling macros are unwrapped, layout macros dropped, math, tables, verbatim and TikZ skipped; footnotes stay in place in parentheses and captions are kept. Every citation command (`\cite`, `\citep`, `\citet`, starred forms, other natbib and biblatex variants, with optional arguments) appears in the text as `\cite{key1,key2}`, and `cite_keys` lists the keys in order. `section` is the innermost heading; `section_heading` selects that heading and its subsections, matched case-insensitively. Only `.tex` sources are parsed so far; Markdown theses are not supported by this tool yet.
* **`resolve_bibtex_key` output:** braced, quoted, numeric, `@string` and `#`-joined values are read; a malformed entry is skipped rather than failing the file, and on a duplicate key the first entry wins, as in BibTeX. The key is matched exactly, then case-insensitively if that is unambiguous. LaTeX accents become Unicode, authors are reordered to `First Last` (`others` is dropped), the year comes from `year` or `date`, the DOI loses any `https://doi.org/` prefix and is lower-cased, and the arXiv ID (without version) comes from `eprint` with `archivePrefix = arXiv`, an `arxiv` field, an arXiv DOI or an `arxiv.org` URL. `pdf_sha256` is the hash of the PDF named in a reference manager's `file` field, resolved relative to the `.bib` file, only if it lies inside the project.
* **`generate_latex_diff` output:** one hunk with three lines of context, with `a/` and `b/` paths relative to the project so that `git apply` works from the project directory. An empty replacement deletes the lines; CRLF line endings and a missing final newline are preserved. A range outside the file, an unchanged replacement or one over 20,000 characters is refused.

### 4.2 `corpus-rag-mcp` (`http://corpus-rag-mcp:8002/mcp`)
* **Backing Stores:** PostgreSQL 18 (`pgvector` HNSW + `tsvector` GIN) + Neo4j 5 via **LightRAG**.
* **Exposed Tools:**
  * `search_paper_chunks(project_id: str, cite_key: str, query: str, top_k: int = 6) -> list[ChunkHit]` — Executes Reciprocal Rank Fusion (RRF) combining BM25 lexical matching (critical for exact metrics, hyperparameters, and p-values) with dense embeddings.
  * `query_lightrag_graph(project_id: str, query: str, mode: Literal["local", "global", "hybrid"] = "hybrid") -> GraphContext` — Queries LightRAG over Neo4j to trace multi-hop relationships (e.g., whether Paper B's claim actually cites Paper A's original number, or if a newer paper refutes a baseline).
  * `get_page_window(project_id: str, doc_sha256: str, page_number: int, radius: int = 1) -> list[PageText]` — Fetches adjacent pages when claims span tables or page breaks. Scoped by `project_id` like every other corpus tool, so a document hash alone cannot read another project's paper.
  * `get_paper_index_status(project_id: str, cite_key: str) -> IndexStatus` — Reports local ingestion status (`INDEXED | PROCESSING | MISSING`).

**As implemented (W2-04, W2-05; `mcp-servers/corpus-rag-mcp/corpus_rag_mcp/`).** All four tools.

* **Read-only access.** The server reads `papers` and `paper_chunks` through asyncpg with `DATABASE_URL` (default the development database). No read-only database role is defined, so every connection sets `default_transaction_read_only=on`: a write fails even through a bug. Writes belong to the ingest worker.
* **Project scope.** `project_id` must be a UUID, and every query names it; a chunk is reached only through a paper of that project, so a cite key or document hash of another project answers "no paper … in this project". The argument is written by an agent that reads untrusted text, so the audit worker (W2-08) also sends the run's project in the `X-CiteGuard-Project-Id` request header; when the header is present, a call naming another project is refused. Without it (tests, manual use) the argument alone decides.
* **Search.** One cited paper at a time, and only an `INDEXED` one (a `PENDING`, `FAILED` or unknown cite key is a tool error that points to `get_paper_index_status`). The query is embedded with `MODEL_EMBEDDING` through LiteLLM by the server's own minimal client (`embeddings.py`, the same 1,024-dimension check and L2 normalisation as `backend/app/embeddings.py`; no retry, cache or fallback). Two rankings of the paper's chunks, 50 candidates each: **BM25** (Okapi, `k1=1.2`, `b=0.75`) over the `english` lexemes of `content_tsv`, with term frequency from the `tsvector` positions and document frequency, chunk count and average length taken over the cited paper's chunks; the query's lexemes are OR-ed, so a rare token such as `81.4` or `3e-5` dominates; and **dense**, an exact cosine scan of the paper's embeddings (the HNSW index is not used: filtered by paper it may return fewer rows than asked, and one paper is small). They are fused by **Reciprocal Rank Fusion**, `score = Σ 1/(60 + rank)`, and the best `top_k` (1 to 20, default 6) are returned; `ChunkHit.text` is the chunk exactly as stored, which `quote_verifier` matches against.
* **Retrieval ablation.** A request with the header `X-CiteGuard-Ablation-Profile: dense-only` skips BM25, so only the dense list is fused (the score keeps its scale), and `query_lightrag_graph` is refused with a tool error (docs/EVALUATION.md); the audit worker should also leave the graph tool out of `evidence_retriever`'s tools for that profile. The profile is a header set by the worker per audit run, never a tool argument, so an agent cannot choose it.
* **`query_lightrag_graph`** (`graph.py`) answers from two sources, both scoped by the project's `lightrag_workspace`:
  * **LightRAG**, with `aquery_data` (retrieval only, no answer is generated): `MODEL_FAST` names the query's high- and low-level keywords, and LightRAG returns the matching entities and relations of its graph and their source chunks in the requested mode. The instances are built like the ingest worker's (§5.1: storages, workspace, `MODEL_EMBEDDING` as the vector table suffix, 1,024 dimensions, o200k tokenizer baked into the image, response cache off); the server cannot import the backend, so `graph.build_lightrag()` repeats `build_lightrag()` and `test_lightrag_is_configured_like_the_ingest_worker` compares the two. LightRAG connects as `citeguard_lightrag` through `POSTGRES_*` and `NEO4J_*` (defaults: the development services); the `WORKSPACE` overrides are removed at start. That role is not read-only, because LightRAG creates its tables when it starts; the query path writes nothing. A retrieved chunk is a `paper_chunks.content` word for word, so it is located by text and shown with its cite key and page.
  * **The typed graph** of §5.2, by fixed Cypher on the same workspace. The query is anchored on methods and datasets whose name occurs in it as whole words (the ingest worker's name key), on LightRAG entities that are a method or dataset of the project, and on the papers of the retrieved chunks. `local` returns the anchored `MetricResult`s (paper, role, method, metric, dataset, split, value, page); `global` returns the `CONTRADICTS` edges on the anchored method and dataset or touching an anchored paper, and the `CITES` lineage (what an anchored paper cites up to three hops, and who cites it); `hybrid` (the default) returns both.
  * The answer is `GraphContext`: `context` is plain text with conflicting results first (`lindqvist2024 reports FixtureNet accuracy on ToySet (test) = 89.5, but okafor2023 reports 91.8.`), then results, citations, LightRAG's entities and relations, and the source passages; `entities` and `relations` repeat it as typed items (a conflict is a `CONTRADICTS` relation from the later paper to the earlier). This text is untrusted evidence like any chunk (§10.1). At most 6 passages, 20 LightRAG entities and relations, 40 results and 200 edges are returned. A failed model call is a tool error; nothing is cached.
  * **Check (W2-05 "done when").** `tests/test_corpus_rag_mcp_graph.py` writes two fictional papers with the ingest worker's own `KnowledgeGraphIndexer` (fake models), one of which re-measures and cites the other, and asserts that `hybrid` returns their contradiction and citation, that `local` and `global` split as above, that another project sees neither, and that `dense-only` refuses the call.
* **`get_page_window`** returns the pages `page_number ± radius` (radius 0 to 3) that have text, each page's chunks joined in order with the overlap line carried from a full chunk (§5.0, step 3) removed; a page past the paper's last page is a tool error.
* **`get_paper_index_status`** maps `INDEXED` → `INDEXED`, `PENDING` → `PROCESSING`, and `FAILED` or no row → `MISSING`.
* **Retrieval check.** `tests/fixtures/retrieval_set.json` holds a fictional 10-page paper with near-duplicate result tables and 24 exact-number queries with gold page and quote. With a bag-of-words hashing stand-in for the embedding model (no model in CI), Recall@5 is 1.00 for hybrid search and 0.96 for `dense-only`; the stand-in is itself lexical, so that gap understates what BM25 adds to a real embedding model. `test_recall_at_5_live` repeats the measurement with `MODEL_EMBEDDING`. **Target (W2-04, agreed 2026-12-05):** Recall@5 ≥ 0.90 for hybrid search on this set, with the real model as well as the stand-in, and hybrid at least as high as `dense-only`. `dense-only` has no target of its own, because it is the ablation's control. Measured on 2026-12-05: hybrid 1.00 with both `baai/bge-m3` and `cohere/embed-5-fast`; `dense-only` 1.00 with `bge-m3` and 0.96 with `embed-5-fast`. If a later measurement misses the target, look at the misses (gold chunk ranked lower, or split across chunks) before changing the target.

### 4.3 `academic-search-mcp` (`http://academic-search-mcp:8003/mcp`)
* **Backing APIs:** OpenAlex, Semantic Scholar, and arXiv with token-bucket rate limiting and an in-memory response cache (implemented in W1-13).
* **Routing:** OpenAlex is the primary source. A DOI is looked up in OpenAlex and then in Semantic Scholar; an arXiv ID in OpenAlex through its arXiv DOI (`10.48550/arxiv.<id>`) and then in the arXiv API, which covers new preprints; an OpenAlex work ID in OpenAlex; a Semantic Scholar ID (40 hex digits or `CorpusId:<n>`) in Semantic Scholar. Searches run in OpenAlex (`/works?search=…`, with `from_publication_date:<year_min>-01-01`), and `relevance` is each hit's `relevance_score` divided by the best one's.
* **Identifier validation:** only a DOI (bare, `doi:` or a `doi.org` URL), an arXiv ID (new or old style, optionally `arXiv:`, a URL or a version suffix), an OpenAlex work ID or a Semantic Scholar ID is accepted. Anything with whitespace, and any other form, is refused before a request is made, with a pointer to `search_candidate_citations`. DOIs are lower-cased and arXiv versions removed.
* **Keys and limits:** since February 2026 OpenAlex ignores `mailto` and meters usage by credit: lookups by identifier are free, a search costs 10 credits, and keyless use gets $0.10 a day, about 100 searches. The optional `OPENALEX_API_KEY` (free) raises that tenfold, and `SEMANTIC_SCHOLAR_API_KEY` gives a dedicated rate instead of the shared keyless pool. Keys are sent as headers, never in URLs. The token buckets allow 8 requests per second to OpenAlex without a key (25 with one), 1 per second to Semantic Scholar and 1 every 3 seconds to arXiv; callers wait for a token. A `429`, `401`/`403`, other error status, timeout or connection failure becomes a tool error naming the service, and is not cached.
* **Cache:** per process, at most 2,048 responses, keyed by URL and query; successful answers are kept for 24 hours and "not found" for 1 hour. Only scholarly metadata is cached, never model output.
* **Tests:** recorded responses (cassettes) in `mcp-servers/academic-search-mcp/tests/cassettes/`, replayed without network access; `tests/record_cassettes.py` re-records them. Two exchanges are synthetic `404`s, marked as such, that stand in for an OpenAlex gap so that both fallbacks are exercised.
* **Exposed Tools:**
  * `lookup_paper_by_identifier(identifier: str) -> ExternalPaperRecord` — Fetches authoritative abstract, open-access PDF URL, and citation metadata when a local PDF is missing.
  * `search_candidate_citations(claim_text: str, year_min: int | None = None, limit: int = 5) -> list[CandidateCitation]` — Restricted to `revision_patcher` for proposing stronger or primary citations. Among the agents only `revision_patcher` has it. The API also calls it, with no model involved, to find a cited paper whose `.bib` entry has only a title (`POST /projects/{id}/papers/lookup`, W4-01, §7.1). It sends that title as the query, never the thesis text.

---

## 5. Knowledge Graph & Dual-Level Retrieval (Neo4j + LightRAG)

Standard vector RAG retrieves isolated text chunks, which fails on two frequent Master's thesis pitfalls: **secondary citation drift** (citing Paper B for a result that originated in Paper A and was distorted along the way) and **cross-paper metric contradictions** (two cited papers reporting conflicting numbers on the same benchmark). Pairing **LightRAG** with **Neo4j** solves both.

### 5.0 Paper Ingestion and `paper_chunks`

The ingest worker (`python -m app.workers.ingest_worker`, task W2-02; modules in `backend/app/ingest/`) turns each uploaded PDF into `paper_chunks` rows before LightRAG sees it (W2-03):

1. **Parse** with Docling: text blocks, headings and tables in reading order, each with its page number (1-based, as a PDF viewer counts) and bounding box. Running headers, footers and page numbers are left out, and pictures are skipped. A table becomes one block with one line per row and ` | ` between cells, so a number from a table cell is searchable in the chunk text.
2. **Remove hidden text** with the pdfplumber visibility check (§10.1), unless `HIDDEN_TEXT_FILTER=false`.
3. **Chunk** (`app/ingest/chunking.py`): a chunk never spans two pages; a heading starts a chunk and is its first line; a table is a chunk of its own; text blocks are joined until about 1,200 characters (a longer paragraph is split at sentence ends, hard limit 2,000), and a chunk closed because it is full passes its last sentences, up to 200 characters, to the next. Chunk text is only source text, because `quote_verifier` matches quotes verbatim against it. The sizes are characters and a retrieval-quality setting, tuned on the development set; changing them means re-ingesting.
4. **Embed** each chunk through LiteLLM (`app/embeddings.py`, `MODEL_EMBEDDING`, 1,024 dimensions requested with `dimensions: 1024` and checked, L2-normalised, batches of 32), with no retry, cache or fallback in the client.
5. **Write** in one transaction: delete the paper's old chunks, insert the new ones (`page_number`, `chunk_index` from 0, `content`, `embedding`; `content_tsv` is generated by PostgreSQL with the `english` configuration, so queries use `plainto_tsquery('english', …)` or `websearch_to_tsquery('english', …)`).
6. **Build the knowledge graph** (`app/graph/`, task W2-03; §5.1 and §5.2): insert the chunks into the project's LightRAG workspace, extract the reported results and write the typed Neo4j nodes. The worker does this in the background (W4-01): after step 5 it publishes `graph.paper.requested` (`citeguard_contracts.BuildPaperGraphRequested`) and sets `papers.ingest_status` to `INDEXED` at once, so the paper can be searched and audited while its graph is built. It consumes that message itself from `q.graph.paper` (`IngestService.build_graph`), and sets `papers.graph_status` (migration `0011`) to `READY` when LightRAG and the typed nodes are written. The message is published before `INDEXED` is committed: if publishing fails, the paper is still `PENDING` and the redelivery redoes it like any other failure. A graph message for a paper that has no chunks (a redelivered ingestion replaced them and will ask again), has `FAILED` or no longer exists is acknowledged without work, and one for a `READY` graph too. A graph error is retried by redelivery like an ingestion error, but never touches `ingest_status`: after the last delivery the worker sets `graph_status = 'FAILED'` and `graph_error` to a fixed sentence, and the paper stays searchable. Before that, the graph's model client (`app/llm.py`) sends a single call that failed transiently again, unchanged and to the same model, up to three times within 150 s (a timeout or refused connection, HTTP 408, 429 or 5xx, or an answer without text), because one of a paper's few hundred calls failing otherwise restarted the whole graph; this is neither a response cache nor a fallback model (ADR 0001). The benchmark runners ingest in-process without the queue (`ingest_service()` without `request_graph`) and build the graph before `INDEXED`, so their audits always have it.

**Where the time goes, and `GRAPH_LLM_CONCURRENCY` (W4-01).** The worker logs each paper's steps, and the graph's time in a line of its own.
- **Docling parsing** runs on the CPU and takes 16–27 s for 10–14 pages. A GPU would shorten only this step.
- **Embedding** takes about 2 s, and the **visibility check** about 2 s.
- **The graph step** takes about 90% of the time. LightRAG's entity extraction and the result extraction call the fast model through LiteLLM, so the machine running the worker hardly matters.

`GRAPH_LLM_CONCURRENCY` (default 4, LightRAG's own default) bounds both extractions' concurrent model calls: `llm_model_max_async` in `build_lightrag()` and `MetricExtractor(concurrency=…)`. It is a throughput setting of the writer, so `corpus-rag-mcp` does not repeat it, and it changes neither the prompts nor the token count.

Measured on 5 December 2026 with the development paper `tian2025next` (14 pages, 68 chunks), the fast model `gpt-6-luna`, one run per setting, each in a fresh project:

| `GRAPH_LLM_CONCURRENCY` | Graph step | Whole ingestion |
| ---: | ---: | ---: |
| 4 | 342 s | 386 s |
| 8 | 190 s | 234 s |
| 16 | 120 s | 163 s |

No run failed. The number of extracted results varied between 154 and 164, as it does between repeated runs at the same setting, because the model's extraction is not deterministic. The limit above 16 is the LiteLLM server's rate limit, not this worker.

The graph step's two parts, measured on 6 December 2026 with the same paper at concurrency 16 (in a throwaway workspace, from the stored chunks): LightRAG's insert took 112 s (68 chunks of entity extraction, then merging 917 entities and 1,209 relations and embedding them), the result extraction 13 s (26 chunks with a decimal number, 158 results), and the rest of the step (the typed nodes, `CITES`, `CONTRADICTS`) well under a second. Since the graph is built in the background, the paper is `INDEXED` after about 31 s instead of 163 s, and its graph is `READY` about two minutes later.

**Downloaded papers (W4-01).** A paper the author approved from a chapter's bibliography (`POST /papers/import`, §7.1) arrives without a PDF: its row has `source_url` and no `doc_sha256`, and so does its message. The worker downloads the PDF first (`app/ingest/download.py`) into its own `paper_downloads` volume at `PAPER_DOWNLOAD_DIR/<project_id>/<paper_id>.pdf`, the one volume it writes; the uploads' `paper_storage` stays read-only for it. Then it records the hash on the row and continues as for an upload. The address comes from the author, so the download refuses anything but `https` on port 443 without credentials. Before each request it resolves the host and refuses unless every address is public (`ipaddress.is_global`: no loopback, private, link-local, shared or reserved range, and IPv4-mapped addresses are unwrapped). After connecting it checks the peer's address again, before reading the body, which catches a name that resolves differently the second time. It follows at most 3 redirects by hand, each checked the same way, ignores proxy variables, sends a generic `User-Agent`, stops at `PAPER_MAX_MB`, and keeps the file only if it starts with `%PDF-` (staged under `.staging/`, renamed into place). A refused address, a file that is not a PDF or is too large, and an error status other than 408, 425, 429 or 5xx are permanent failures. Timeouts, connection errors and those statuses are retried by redelivery, and on the last delivery the download's own sentence becomes `ingest_error`. A redelivery reuses a downloaded file whose hash still matches the row. `.bib` `url` fields are never followed; the address is the one shown in the review table, from `/papers/lookup`.

`ingest_status` stays `PENDING` until the chunks are written and the graph's message is published. It becomes `FAILED` at once when the paper cannot be ingested on any retry (the stored PDF does not match `doc_sha256`, the file is missing, the download is refused, Docling cannot convert it, or it has no text layer), and after the last delivery for any other error (§7.2). With `INDEXED` the worker stores the PDF's `page_count`; with `FAILED` it stores `ingest_error`, the reason the corpus view shows (W3-07, migration `0009`): the permanent error's sentence (written by the service, or Docling's message about the document), or, after the last delivery, a fixed sentence saying the error was in CiteGuard's services, because a database, LiteLLM or Neo4j exception belongs in the log, not in front of the author. A redelivered message for an `INDEXED` paper is acknowledged without work, and a retry after a crash replaces the chunks instead of duplicating them. Measured with the ingest image on an 8-core machine, Docling takes 37 s, 37 s and 80 s for three public arXiv papers of 15, 16 and 26 pages, and the visibility check 3 s, 2 s and 25 s (its time is pdfminer parsing vector-heavy figures); `python -m app.ingest.check paper.pdf [--embed]` repeats the measurement for any PDF.

### 5.1 Unified LightRAG Storage Configuration

LightRAG's pluggable storage layer binds directly to CiteGuard's existing PostgreSQL 18 and Neo4j containers—avoiding redundant vector stores:

```python
from lightrag import LightRAG

rag = LightRAG(
    working_dir="/var/lib/citeguard/lightrag",
    kv_storage="PGKVStorage",
    vector_storage="PGVectorStorage",
    graph_storage="Neo4JStorage",
    doc_status_storage="PGDocStatusStorage",
    workspace=project.lightrag_workspace,  # Strict tenant/project isolation per thesis
    embedding_func=litellm_embedding_func,  # Required: EmbeddingFunc, 1024 dimensions (MODEL_EMBEDDING)
    llm_model_func=fast_tier_complete,      # Required: entity/relation extraction (MODEL_FAST)
)
await rag.initialize_storages()  # Must be awaited before the first insert or query
```

LightRAG does not take connection settings as constructor arguments. The PostgreSQL and Neo4j backends read them from environment variables, which every container that instantiates LightRAG (`corpus-rag-mcp` and the ingest worker) must set: `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DATABASE`, and `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`. Note the name is `NEO4J_USERNAME`, not `NEO4J_USER`.

**As implemented (W2-03, lightrag-hku 1.5.8, pinned in the backend's `graph` extra and in `corpus-rag-mcp`).** `build_lightrag()` in `backend/app/graph/lightrag_index.py` configures LightRAG for the ingest worker; `corpus-rag-mcp` (W2-05, §4.2) repeats it in `corpus_rag_mcp/graph.py` with the same values, or it would read other tables, and a test compares the two:

* Storages as above, `workspace=project.lightrag_workspace`. LightRAG keeps the workspace in a `workspace` column of its tables in the `lightrag` schema (the `citeguard_lightrag` role's search path; LightRAG creates the tables on first start) and as the Neo4j label of its entity nodes. `WORKSPACE`, `POSTGRES_WORKSPACE` and `NEO4J_WORKSPACE` must not be set: they override the constructor argument.
* `embedding_func`: 1,024 dimensions, `max_token_size=8192`, `model_name=MODEL_EMBEDDING`. The model name is part of the vector table names (`lightrag_vdb_chunks_<model>_1024d` and so on), so vectors of two embedding models never mix.
* `llm_model_func`: `MODEL_FAST` through LiteLLM (`app/llm.py`, OpenAI chat completions; LightRAG's `response_format` is passed on, streaming is refused).
* `tokenizer`: tiktoken's o200k encoding (`TiktokenTokenizer("gpt-4o-mini")`; tiktoken does not know `MODEL_FAST`, and token counts only size LightRAG's prompt budgets). The ingest image bakes the encoding in (`TIKTOKEN_CACHE_DIR=/app/tiktoken-cache`); tests use a byte tokenizer, so they never download it.
* `enable_llm_cache=False` and `enable_llm_cache_for_entity_extract=False` (no client-side response caching: ADR 0001, AGENTS.md). A retry therefore extracts again, and LightRAG's delete-by-document would re-extract the chunks it rebuilds.
* `working_dir`: `LIGHTRAG_WORKING_DIR` (default `/tmp/citeguard-lightrag`). LightRAG keeps a configuration anchor file there; a non-persistent directory only costs a warning at start.
* **No `.env` loading.** LightRAG calls `load_dotenv(".env")` when `lightrag.lightrag` is imported, which would add the working directory's `.env` (the repository root, on the host) to the process environment, LangFuse keys included. `app.graph` and `corpus_rag_mcp` set `PYTHON_DOTENV_DISABLED=1` before any LightRAG import; CiteGuard reads only the environment. The images leave `.env` out, so only host runs were affected.

The ingest worker inserts a paper with `ainsert_custom_chunks(full_text, chunks, doc_id="paper-<paper_id>")`, where the chunks are the paper's `paper_chunks.content` in order: LightRAG does not re-chunk, so the source chunk of every entity is word for word a chunk that `quote_verifier` can match, and `full_doc_id` maps it back to the paper. The call is journaled and idempotent (chunk ids hash the document id and the chunk text): the same chunks again are a no-op once committed and a resume after a failure. The method is marked deprecated in favour of `ainsert`, which always re-chunks; the pin keeps it. Entity extraction uses LightRAG's default delimiter format with one gleaning pass, so about two `MODEL_FAST` calls per chunk. One worker keeps one LightRAG instance per workspace and serialises inserts into a workspace, as LightRAG runs one pipeline per workspace.

### 5.2 Domain Knowledge Graph Schema (Neo4j)

Alongside LightRAG's automatically extracted entity-relation graph, the PDF ingestion pipeline writes typed bibliographic and empirical nodes into Neo4j so both agents and the frontend graph explorer can execute deterministic Cypher queries:

```mermaid
graph LR
    THESIS["(:ThesisClaim {id, text_hash, section, status})"]
    PAPER1["(:Paper {doc_sha256, cite_key, title, year, doi})"]
    PAPER2["(:Paper {doc_sha256, cite_key, title, year, doi})"]
    METHOD["(:Method {name, family})"]
    DATASET["(:Dataset {name, version})"]
    METRIC["(:MetricResult {name, value, unit, split})"]
    CHUNK["(:Chunk {chunk_id, page_number})"]

    THESIS -->|"CITES"| PAPER1
    THESIS -->|"SUPPORTED_BY / CONTRADICTED_BY"| CHUNK
    PAPER1 -->|"CONTAINS"| CHUNK
    PAPER1 -->|"CITES"| PAPER2
    PAPER1 -->|"PROPOSES / EVALUATES"| METHOD
    METHOD -->|"REPORTED_METRIC"| METRIC
    METRIC -->|"ON_DATASET"| DATASET
    METRIC -->|"EXTRACTED_FROM"| CHUNK
    PAPER2 -.->|"CONTRADICTS / SUPERSEDES"| PAPER1
```

**As implemented (W2-03, `backend/app/graph/`).** The ingest worker writes the paper-side part of this schema; `ThesisClaim` with `CITES`, `SUPPORTED_BY` and `CONTRADICTED_BY` belongs to the audit, and `SUPERSEDES` is not written yet.

* **Scoping.** Every node has a `workspace` property (the project's `lightrag_workspace`), every uniqueness constraint includes it (`(workspace, paper_id)`, `(workspace, chunk_id)`, `(workspace, key)` for `Method` and `Dataset`, `(workspace, result_id)`), and every query must filter on it. The typed nodes carry no workspace label, so LightRAG never mistakes them for its entities. Two projects that upload the same paper get two disjoint subgraphs.
* **Properties.** `Paper {workspace, paper_id, project_id, doc_sha256, cite_key, title, year, doi}` from the `papers` row; `Chunk {workspace, chunk_id, paper_id, page_number, chunk_index}`, where `chunk_id` is the `paper_chunks.id`; `Method {workspace, key, name, family}` and `Dataset {workspace, key, name, version}`, shared by the papers of a project and matched on a normalised name (`key`; `family` is not extracted and stays null); `MetricResult {workspace, result_id, paper_id, name, name_key, value, value_text, unit, split, split_key}`, where `value` is a float and `value_text` the number as the paper writes it.
* **Results.** `MODEL_FAST` reads each chunk that has a decimal number, a percentage or a table row with a number, with the prompt in `app/graph/prompts/metric_extraction.md` and a strict JSON schema (`MetricExtraction`). A record is kept only when its value is written in that chunk as a whole number token, so no `MetricResult` holds a number the paper lacks. Each kept record becomes `(Paper)-[:PROPOSES|EVALUATES]->(Method)-[:REPORTED_METRIC]->(MetricResult)-[:ON_DATASET]->(Dataset)` and `(MetricResult)-[:EXTRACTED_FROM]->(Chunk)`.
* **`CITES`** is deterministic: paper A cites paper B when A's text contains B's DOI (white space allowed inside it) or B's title (at least 20 letters and digits, compared without case, spaces, punctuation or line-end hyphens). Title and DOI come from B's `papers` row, so a paper uploaded without either is never found as cited. Both directions are checked when a paper is indexed, so the order of uploads does not matter.
* **`CONTRADICTS {method, dataset, metric, split, value, other_value}`** joins two papers that report the same method, dataset, metric and split with values that differ beyond the rounding of the less precise one (91.8 and 91.75 agree, 89.5 and 91.8 do not). It points from the later paper to the earlier and is recomputed for the whole project after each paper.
* A redelivered message replaces the paper's chunks, results and outgoing edges; the writes to one project are serialised.
* **Read by the API (W3-08, `backend/app/graph/views.py`).** The two knowledge-graph routes of §7.1 read this subgraph with fixed read-only Cypher (`routing_=READ`), every match filtered on the project's `workspace`. A claim's lineage starts from the `Paper` with the claim's cite key and returns its evidence `Chunk` (from `evidence_ref.chunk_id`), the results extracted from that chunk with their methods and datasets, the papers it cites and that cite it, and its `CONTRADICTS` edges with the two disagreeing results (matched on method, dataset, metric, split and value) and their pages; each list is capped at 20 and `truncated` says when a cap was reached. The project graph returns the papers (at most 150) and the relations asked for: `CITES`, `CONTRADICTS`, and for `REPORTED_METRIC` the methods, results and `PROPOSES`/`EVALUATES`/`REPORTED_METRIC` edges (at most 600 edges and 300 results). Node IDs in the answer are `paper:<paper_id>`, `chunk:<chunk_id>`, `method:<key>`, `dataset:<key>` and `result:<result_id>` (`citeguard_contracts.graph`).

### 5.3 Dual-Level Retrieval Workflow in `evidence_retriever`
1. **Local Mode (Precision Verification):** Combines `search_paper_chunks` (RRF over `pgvector` + `tsvector`) with LightRAG `local` mode anchored on the cited paper's entities (`Method`, `Dataset`, `MetricResult`) to extract exact passages and tables.
2. **Global / Hybrid Mode (Lineage & Contradiction Check):** When `evidence_retriever` detects a secondary citation phrase (e.g., *"as shown by Smith et al."*) or a comparative benchmark claim, it invokes `query_lightrag_graph(mode="hybrid")` to surface upstream primary sources and conflicting numbers across the entire thesis bibliography.

---

## 6. Data Model & Hybrid Agent Memory (PostgreSQL 18 + SQLAlchemy + Alembic)

PostgreSQL 18 serves as the single relational, vector, and session backbone, leveraging PostgreSQL 18's native **`uuidv7()`** function for monotonically increasing, index-friendly primary keys across every table.

### 6.1 Entity-Relationship Diagram

```mermaid
erDiagram
    USERS ||--o{ PROJECTS : owns
    USERS ||--o{ REFRESH_TOKENS : holds
    PROJECTS ||--o{ THESIS_FILES : contains
    PROJECTS ||--o{ PAPERS : indexes
    PROJECTS ||--o{ AUDIT_RUNS : triggers
    PROJECTS ||--o{ AUTHOR_MEMORIES : stores
    PAPERS ||--o{ PAPER_CHUNKS : splits_into
    AUDIT_RUNS ||--o{ CLAIM_AUDITS : produces
    AUDIT_RUNS ||--o{ AUDIT_EVENTS : reports
    CLAIM_AUDITS ||--o{ REVISION_PATCHES : suggests
    PROJECTS ||--o{ VERIFIED_CLAIM_CACHE : caches
    PROJECTS ||--o{ EXTRACTION_CACHE : caches

    USERS {
        uuid id PK "DEFAULT uuidv7()"
        text email UK
        text display_name
        text auth_provider "dev_local | google"
        text external_sub UK "Google OIDC sub"
        text password_hash "Nullable in prod"
        timestamptz created_at
    }

    REFRESH_TOKENS {
        uuid id PK "DEFAULT uuidv7()"
        uuid user_id FK
        text token_hash UK "SHA-256 of the token"
        timestamptz expires_at
        timestamptz revoked_at
        timestamptz created_at
    }

    PROJECTS {
        uuid id PK "DEFAULT uuidv7()"
        uuid owner_id FK
        text title
        text lightrag_workspace UK
        jsonb settings
        timestamptz created_at
    }

    THESIS_FILES {
        uuid id PK "DEFAULT uuidv7()"
        uuid project_id FK
        text relative_path
        text file_sha256
        text content_type "tex | md | bib"
        timestamptz updated_at
    }

    PAPERS {
        uuid id PK "DEFAULT uuidv7()"
        uuid project_id FK
        text cite_key
        text doc_sha256 "null until a downloaded PDF arrives"
        text source_url "https PDF to download (W4-01); null for an upload"
        text title
        int pub_year
        text doi
        text ingest_status "PENDING | INDEXED | FAILED"
        int page_count "set with INDEXED"
        text ingest_error "set with FAILED"
        text graph_status "PENDING | READY | FAILED"
        text graph_error "set with graph FAILED"
    }

    PAPER_CHUNKS {
        uuid id PK "DEFAULT uuidv7()"
        uuid paper_id FK
        int page_number
        int chunk_index
        text content
        vector embedding "vector(1024) HNSW"
        tsvector content_tsv "GIN"
    }

    AUDIT_RUNS {
        uuid id PK "DEFAULT uuidv7()"
        uuid project_id FK
        uuid triggered_by FK
        text status "QUEUED | RUNNING | COMPLETED | FAILED"
        text file_path "the audited chapter"
        text section_heading
        text bib_path
        text ablation_profile "DEFAULT 'full'"
        text otel_trace_id
        jsonb metrics_summary
        timestamptz started_at
        timestamptz completed_at
    }

    CLAIM_AUDITS {
        uuid id PK "DEFAULT uuidv7()"
        uuid audit_run_id FK
        text claim_text
        text claim_fingerprint
        text cite_key
        int line_start
        int line_end
        text status "SUPPORTED | PARTIALLY_SUPPORTED | CONTRADICTED | NOT_FOUND"
        text exact_source_quote
        int page_number
        text numeric_mismatch
        boolean cache_hit
        float confidence
        jsonb verdict_payload
    }

    AUDIT_EVENTS {
        uuid id PK "DEFAULT uuidv7()"
        uuid audit_run_id FK
        int seq "UNIQUE (audit_run_id, seq)"
        text event_type "CLAIM_EXTRACTED | AGENT_STEP | CACHE_HIT | VERDICT_READY | PATCH_READY | RUN_COMPLETED | RUN_FAILED"
        jsonb payload "The published event"
        timestamptz created_at
    }

    REVISION_PATCHES {
        uuid id PK "DEFAULT uuidv7()"
        uuid claim_audit_id FK
        text unified_diff
        jsonb candidate_citations
        text review_state "PENDING | ACCEPTED | DISMISSED"
        timestamptz reviewed_at "Set by ACCEPTED or DISMISSED, NULL while PENDING"
    }

    VERIFIED_CLAIM_CACHE {
        uuid id PK "DEFAULT uuidv7()"
        uuid project_id FK
        text claim_fingerprint "UNIQUE (project_id, claim_fingerprint)"
        text doc_sha256 "Soft link to PAPERS.doc_sha256; empty when not indexed"
        jsonb cached_verdict
        timestamptz verified_at
    }

    EXTRACTION_CACHE {
        uuid id PK "DEFAULT uuidv7()"
        uuid project_id FK
        text cache_key "UNIQUE (project_id, cache_key)"
        text file_path
        text section_heading "Nullable"
        jsonb extraction "GroundedClaims"
    }

    AUTHOR_MEMORIES {
        uuid id PK "DEFAULT uuidv7()"
        uuid project_id FK
        uuid user_id FK
        text memory_type "ADVISOR_RULE | SUPPRESSION | STYLE_PREF"
        text content
        vector embedding "vector(1024) HNSW, NULL for SUPPRESSION"
        text claim_fingerprint "SUPPRESSION: the claim it matches"
        uuid claim_audit_id FK "the claim it was remembered from, SET NULL"
        timestamptz created_at
    }
```

### 6.2 SQLAlchemy 2.0 Async Base & UUID v7 Mixin

Both PostgreSQL 18 (`server_default=text("uuidv7()")`) and Python (`uuid_utils.uuid7()`) produce RFC 9562 UUID v7 values so application code can pre-generate traceable IDs before flush while preserving database-level defaults for direct SQL inserts.

```python
import uuid
from datetime import datetime
from sqlalchemy import DateTime, MetaData, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
import uuid_utils


def generate_uuidv7() -> uuid.UUID:
    return uuid.UUID(bytes=uuid_utils.uuid7().bytes)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class UUIDv7TimestampMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=generate_uuidv7,
        server_default=text("uuidv7()"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
```

`default=generate_uuidv7` fills `id` at flush, not when the object is constructed. Code that needs the ID earlier, for example to put it into a message or a trace before the row is written, passes `id=generate_uuidv7()` explicitly.

**Repository layer (`app/db/repositories.py`).** One repository class per table wraps an `AsyncSession`. Repositories flush but never commit: the caller owns the transaction (`async with sessions() as session, session.begin():`), so several repository calls form one unit of work. Sessions come from `create_session_factory()` in `app/db/session.py` with `expire_on_commit=False`, because under asyncio an expired attribute would need an implicit query, which is not allowed. The enumerated text columns have `Literal` type aliases in `app/db/models.py` (`AuditStatus`, `ReviewState`, …), and the `CHECK` constraints are generated from them. Two behaviours that later tasks rely on:

* `AuditRunRepository` changes a run's status only from the states that may precede it: `QUEUED → RUNNING → COMPLETED`, and `FAILED` from `QUEUED` or `RUNNING`. A late or repeated message (for example a dead-lettered one after the run completed) therefore cannot move a finished run back, and the method returns `False`. A failure's message is stored as `metrics_summary.error`, since `audit_runs` has no other column for it.
* `VerifiedClaimCacheRepository.store` is an upsert on `(project_id, claim_fingerprint)`: when two workers verify the same claim at once, the later one replaces the entry instead of failing.
* `ExtractionCacheRepository.store` is an upsert on `(project_id, cache_key)` that first deletes the entries of the same `file_path` and `section_heading` under other keys, so only the latest version of a chapter is kept.

### 6.3 Alembic Migration Strategy
* **Async Environment:** `backend/alembic/env.py` uses `async_engine_from_config` with `postgresql+asyncpg://`. It reads `DATABASE_URL` and, on the host, falls back to the development database on `127.0.0.1:15432`.
* **Bootstrap Migration (`0001_init_extensions.py`):** Enables `CREATE EXTENSION IF NOT EXISTS vector;` and verifies PostgreSQL 18 `uuidv7()` availability. It also creates the `adk_sessions` and `lightrag` schemas and the `citeguard_lightrag` role (see Schema Separation). The tables and indexes follow in `0002_core_tables.py`, and `refresh_tokens` (§8) in `0003_refresh_tokens.py`; later tables and columns come in their own migrations (`0004_audit_events`, `0005_audit_run_request`, `0006_extraction_cache`, `0007_patch_reviewed_at`, `0008_author_memory_suppressions`).
* **Index Definitions:** Creates `HNSW` cosine-similarity indexes (`vector_cosine_ops`) on `paper_chunks.embedding` and `author_memories.embedding`, a `GIN` index on the generated column `paper_chunks.content_tsv`, and a unique composite index on `verified_claim_cache(project_id, claim_fingerprint)`.
* **Schema Separation:** Application tables live in the `public` schema, ADK `DatabaseSessionService` tables in `adk_sessions`, and LightRAG KV/vector tables in `lightrag`, preventing Alembic autogenerate drift. Neither library has a schema option, so separation is done through the connection `search_path`: `DatabaseSessionService(db_url, connect_args={"server_settings": {"search_path": "adk_sessions"}})` (extra keyword arguments are passed to `create_async_engine`), and LightRAG connects as a dedicated PostgreSQL role whose default path is set once with `ALTER ROLE citeguard_lightrag SET search_path = lightrag, public` (`public` stays on the path so the `vector` type resolves). The bootstrap migration creates both schemas and that role, and `alembic/env.py` sets `include_schemas=False` so autogenerate only inspects `public`. The role's password comes from `LIGHTRAG_DB_PASSWORD`; the migration falls back to the development password of the compose file and refuses to do so when `ENVIRONMENT=production`. A PostgreSQL role belongs to the server, not to one database, so the migration reuses an existing role, and the downgrade keeps the role when another database on the server still depends on it. The role gets `USAGE` and `CREATE` on `lightrag` and `USAGE` on `public`, and no privilege on any application table.
* **Constraints beyond the diagram:** The diagram in §6.1 lists columns only. The migration adds: `created_at` on every table (from `UUIDv7TimestampMixin`); `CHECK` constraints for every enumerated text column; `ON DELETE CASCADE` from a project to everything it owns, and from a parent row to its children; uniqueness of `(project_id, relative_path)` in `thesis_files`, `(project_id, cite_key)` in `papers` and `(paper_id, chunk_index)` in `paper_chunks`; and the grounding rule of §3.3 as a `CHECK` on `claim_audits` (only `NOT_FOUND` may have no `exact_source_quote`). Both `embedding` columns are `NOT NULL`. `content_tsv` uses the `english` text search configuration, so queries must use it too.
* **Models and migrations:** `backend/app/db/models.py` must describe the same tables as the migrations. `alembic check` compares them and runs as a test.
* **Model Access:** Every model call, for language models and embeddings alike, goes to the group's LiteLLM server through its OpenAI-compatible API ([ADR 0001](adr/0001-llm-model-selection.md)). The services read `LITELLM_BASE_URL` and `LITELLM_API_KEY`; no provider key and no model weights are part of the project. For the project's keys the server has response caching and model fallbacks switched off and maps each name to one pinned upstream version, because either feature would silently change latency, token and accuracy measurements. The mapping is frozen together with the benchmark and written into every results file.
* **Embedding Model:** All `vector(1024)` columns and LightRAG's `embedding_func` use the same model, `MODEL_EMBEDDING` (default `baai/bge-m3`, 1,024 dimensions). Every embedding request sends `dimensions: 1024`, so a model whose native output is larger and that supports shortened output (Cohere's embed-5 models return 2,048 dimensions otherwise) still fits the schema; a model that cannot shorten its output fails the dimension check. Only its dense output is used; lexical matching stays with `tsvector`. Vectors are L2-normalised and compared by cosine distance. The model is multilingual and accepts up to 8,192 tokens, so chunk size is a retrieval-quality setting, not a model limit. Changing the model or dimension requires re-embedding the corpus and a migration, and counts as a breaking change.
* **Language Models:** Agents never name a model. They read a tier from configuration: `MODEL_FAST` (default `openai/gpt-6-luna`) and `MODEL_STRONG` (default `openai/gpt-6.1-terra`), which are the names the LiteLLM server exposes. ADK reaches them through `LiteLlm` from `google.adk.models.lite_llm`, pointed at the server. That module needs only `litellm`, which the backend pins next to `google-adk`; ADK's `extensions` extra is not installed, because it would add Kubernetes, Docker, Anthropic, LlamaIndex, LangGraph and NLTK clients (about 740 MB) to the API image. LightRAG's completion function calls the same server.

### 6.4 Hybrid Agent Memory Architecture
* **Short-Term Memory (Session & Turn State):**
  * **As implemented (W3-06), `app/audit/sessions.py`.** The audit worker and the one-claim command keep their ADK sessions in PostgreSQL through `adk_session_service(DATABASE_URL)`: ADK's `DatabaseSessionService` on the application database (no separate variable), whose engine connects with `search_path = adk_sessions`, so ADK creates its tables (`sessions`, `events`, `app_states`, `user_states`, `adk_internal_metadata`) in the schema migration `0001` made, and Alembic, which inspects only `public`, never sees them (§6.3). The worker creates the tables at start-up (`prepare_tables`); the role of `DATABASE_URL` owns the schema. Tests and library callers that pass no service get an in-memory one.
  * **One session per claim and run.** App `citeguard`, user the author who started the run (`audit_runs.triggered_by`), session ID the claim's `claim_audits` ID, which is new for every run; the state holds the `ClaimTask` (with the run's ID), the verdict, the patch, the `ClaimResult` and the bookkeeping of §3.4. An extraction that misses the extraction cache gets a session of its own under app `citeguard_extraction`. A cache hit still opens a claim session (`cache_router` runs), so every claim of every run has one.
  * **The retrieved text stays out.** `temp:` keys (`temp:retrieved_chunks`, `temp:sanitized_chunks`, `temp:evidence`, …) are never stored, because ADK drops them from each event before writing, and `quote_verifier` sets them to `None` once the claim leaves the judge loop. ADK stores each event whole, however, which would keep the MCP tool results (paper chunks, page windows, graph context, abstracts, the chapter's sentences) and the `JudgeRequest` that carries the evidence, as a probe of a stored run showed. `EvidenceRedactingSessionService` therefore stores a copy of such an event in which every function response is replaced by `{"redacted": …, "chars": n}` and every `JudgeRequest`-shaped value (an event's output, or a JSON text part) has its `evidence` replaced, while the session in memory keeps the original for the rest of the invocation, so the agents still see their tool results. The stored events keep the authors, the tool calls with their arguments, the model answers, node outputs and routes. The verdict's quote is stored, as in `claim_audits`.
  * **Retention.** Sessions are kept; nothing prunes them yet. After redaction a claim's session is about 15 to 20 events of 0.4 to 1.7 kB, so roughly 20 kB per claim and 0.5 MB per audit of a 30-claim chapter. Deleting a project (not implemented) must delete its claims' sessions too (session IDs from `claim_audits`).
  * **Sliding-window reducer: cut** (cut order, item 5). The patch discussion it was meant to bound does not exist: the workbench's revision panel offers accept, dismiss and "remember this exception" (W3-04, W3-05), not a conversation, and `revision_patcher` runs with `include_contents="none"`, so its context does not grow across turns. If a patch discussion is added, ADK 2.x's event compaction or a `before_model_callback` that keeps the last 6 turns plus a summary is the place for it.
  * **Checks.** `backend/tests/test_adk_sessions.py` (redaction, the in-memory event against the stored one, the tables in `adk_sessions` with `alembic check` still clean) and `test_a_run_keeps_one_session_per_claim_without_the_retrieved_text` in `test_audit_one.py`, which audits the sample chapter through the worker's `ChapterAuditor` on scripted models and reads the stored rows: one session per claim named by its `claim_audits` row, the author as user, no `temp:` key, none of the chunk's text beyond the quote and no `untrusted_evidence` block in any stored state or event; an unchanged re-run adds one session per claim and none for the cached extraction. The trace test of §10.2 runs with these sessions.
* **Long-Term Memory (Cross-Session Persistence):**
  * Implemented via `CiteGuardMemoryService(BaseMemoryService)` querying `author_memories` (`pgvector`) for advisor rules and false-positive suppressions, `verified_claim_cache` for $O(1)$ deterministic re-audit skipping, and Neo4j + LightRAG for persistent paper and claim lineage across thesis chapters.
  * **As implemented (W3-05): remembered exceptions**, `app/memory/service.py`. "Remember this exception" in the workbench is `PATCH /patches/{id}` with `{"review_state": "DISMISSED", "remember": true}` (§7.1). It writes a `SUPPRESSION` row into `author_memories` for the reviewing author and the run's project, naming the claim by its `claim_fingerprint` (the claim cache key: the sentence in quote normal form, the cite key, the cited PDF's hash) and keeping the claim it came from (`claim_audit_id`, `SET NULL` when that run is deleted) and a sentence describing it (`content`). Migration `0008` makes `embedding` nullable (a suppression is matched exactly, never by similarity; a `CHECK` still requires an embedding for the other types and a fingerprint for a suppression) and allows one suppression per author, project and claim (partial unique index), so remembering twice is harmless.
  * **Where it applies.** The audit worker (`ChapterAuditor`), not an agent: after extraction it reads the author's suppressions among the run's claim fingerprints once, and a claim that matches one and whose verdict is a finding (anything but a grounded `SUPPORTED`) is stored with its verdict unchanged plus `verdict_payload["suppressed"]` (the memory's ID and date), its patch is stored already `DISMISSED`, `VERDICT_READY` carries `suppressed: true` and no `PATCH_READY` follows; the run's summary counts it as `suppressed` and not in `patches`. The claim is still audited (from the claim cache when unchanged, so a re-audit of an unchanged chapter still makes no model call), which keeps the decision visible: the report shows the verdict as found and the memory it matched (`ReportClaim.suppressed_by`). No agent has a memory tool (the tool lists of §3.2 are unchanged), so no model decides to hide a finding. A claim that checks out now is not marked, whatever is remembered.
  * **Matching** is exact on the fingerprint: an exception holds while the sentence, its cite key and the cited PDF stay the same. Rewording the sentence, changing the key or re-ingesting the paper from another PDF makes it a new claim whose finding is raised again; re-wrapping or moving the sentence does not.
  * **Forgetting.** `remember: false` with `DISMISSED` forgets and keeps the dismissal; `ACCEPTED` or `PENDING` forget too (accepting the fix or undoing the dismissal says the finding was real); `GET /projects/{id}/memories` lists the author's memories in a project and `DELETE /projects/{id}/memories/{memory_id}` forgets one. The report's `ReportPatch.remembered` says whether the claim is remembered now.
  * **ADK interface.** `CiteGuardMemoryService` implements `BaseMemoryService`: `search_memory` finds a user's memories by a case-insensitive substring of their content (scope: the ADK `user_id`, the author), `delete_memory` forgets one of the user's own, `add_session_to_memory` stores nothing (memories come from the author's decisions only). It is not passed to the ADK `Runner`, since no agent reads memory yet; advisor rules and style preferences (similarity search over `embedding`, `AuthorMemoryRepository.nearest`) are not written by any feature yet.
  * **Profiles and the benchmark.** The `author_memory` switch is off under `no-cache`, the run without memory across runs. A suppression never changes a verdict and keeps the patch (as `DISMISSED`), so what the evaluator scores is the same with or without it; the benchmark runner (W3-09) runs in projects of its own with no memories, and must score `status`, not the `suppressed` flag. The one-claim command (`python -m app.audit`) prints the verdict as found and applies no suppression.
  * **Checks.** `backend/tests/test_audit_one.py` (the done-when: a cold run raises the novak2020 patch, the author dismisses it with remember, and the unchanged chapter's next audit makes no model call, keeps every verdict, marks that finding suppressed with its patch dismissed and no `PATCH_READY`; undoing the dismissal raises it again; another author's or another project's memory of the same claim does not apply; `no-cache` applies none; the ADK interface), `backend/tests/test_audits.py` (remember, forget, undo and accept through the API; listing and deleting memories, 404 for another user; the recorded report has a suppressed claim) and `test_repositories.py`.
* **Re-audit skipping (W2-13).** Two caches in PostgreSQL, both per project, make a second audit of an unchanged chapter free of model calls; an edit re-audits only what it changed.
  * **Claim cache** (`verified_claim_cache`, `app/pipeline/cache.py`, §3.4): keyed by `claim_fingerprint = sha256(norm_claim || cite_key || doc_sha256)`. Re-wrapping or re-indenting a sentence keeps the key (quote normal form); a change of wording, of the cited key or of the cited PDF does not. `doc_sha256` is the paper's hash once it is `INDEXED` and empty before (not uploaded, still ingesting, failed), so a paper that becomes indexed or is re-ingested from another PDF changes the key of every claim citing it, and those claims are audited again. Ungrounded verdicts are never stored. Entries under an old hash are left in place: they can only match again if the same PDF comes back, in which case they are still right.
  * **Extraction cache** (`extraction_cache`, migration `0006`, `app/audit/extraction_cache.py`): `claim_extractor` runs once per audit and is a model call too, so `ClaimExtraction` first reads the chapter without a model. `LatexChapterReader` calls latex-mcp itself (service token and scope headers, no agent): `parse_latex_section` with the request's file and section, and, when the request names a `.bib` file, `resolve_bibtex_key` for every cited key; these are the inputs the extractor reads through its two tools. The key is the SHA-256 of that snapshot (every sentence with its lines, keys and section, and the bib entries), the request's file, section and bib path, and the extractor's version (`EXTRACTION_FORMAT`, the hash of `prompts/claim_extractor.md`, the fast model's name). A hit returns the stored `GroundedClaims` (batch, dropped claims, sentences). On a miss the extractor runs, and its result is stored only if the sentences it grounded its claims in are the snapshot's; otherwise the file changed during the run or the model read another section, and nothing is stored. Storing deletes the entry of the chapter's previous version. A latex-mcp error (a missing file or heading) now fails the run with that error before any model call.
  * **What an edit costs.** Editing one sentence changes the chapter's snapshot, so the extractor runs once for the whole chapter (it alone decides which sentences are claims); every claim whose sentence, key and paper are unchanged is then a cache hit, and the per-claim workflow runs only for the edited claim. Because claim texts are the parsed sentences (§3.5, deterministic claim text), an unchanged sentence keeps its fingerprint even when lines above it moved.
  * **Profiles.** `no-cache` turns both caches off: no snapshot, no lookup, no store. The other profiles use them. Both caches are per project and their keys do not contain the profile, so verdicts of different profiles in one project would serve each other; the API therefore starts only `full` runs (§7.1), and the benchmark runner (W3-09) must give each profile its own project (or clear the project's caches) so that one ablation is not answered from another's cache.
  * **Checks.** `backend/tests/test_audit_one.py` audits the sample chapter through the worker's `ChapterAuditor` with the real agents on scripted models and counts their calls: a cold run makes 8 fast and 6 strong calls; the unchanged chapter again makes 0 and serves all three claims from the cache with verdicts and patches equal to the cold run's; editing one sentence makes 4 fast calls (extractor 2, retriever 2) and 2 strong calls (judge, patcher) for that claim only; a re-ingested paper and a paper that finished ingesting make the claims citing them miss (4 and 4 calls, no extractor call); `no-cache` makes the 8 and 6 calls again and leaves both caches unchanged.

---

## 7. Backend API & Asynchronous Messaging (FastAPI + RabbitMQ)

### 7.1 FastAPI Service Layer

FastAPI exposes versioned JSON endpoints under `/api/v1` and a live SSE stream for audit progress. All request/response models use Pydantic v2 with strict UUID v7 validation.

| Method & Path | Purpose | Auth |
| :--- | :--- | :--- |
| `GET /api/v1/health` | Liveness: the process is up and reports its version. Touches no other service. | Public |
| `GET /api/v1/health/ready` | Readiness: `200` when the database and RabbitMQ each answer within 3 seconds, `503` otherwise, with `checks: {database, rabbitmq}`. The failure reason is logged, never returned. | Public |
| `GET /api/v1/workers` | Whether the workers run (W4-01): `{ingest: {running}, audit: {running}}`, true when the command queue (`q.ingest.paper`, `q.audit.chapter`) has a consumer, read with a passive queue declare (`Broker.consumers`). Neither the number of workers nor the queue lengths are returned, because they would tell one user about the others' activity. `503 broker_unavailable` when RabbitMQ does not answer within 3 seconds. The ingest worker also consumes `q.graph.paper`, so `ingest` covers the graph too. The corpus view asks while a paper or its graph is `PENDING`, and the project page and the workbench while a run is `QUEUED` or `RUNNING`, every 10 seconds. Without a worker they say the work is waiting for one, instead of showing it in progress. | Authenticated |
| `GET /api/v1/auth/config` | Returns the active auth mode (`dev` or `prod`) and its `login_url` (a POST target in dev mode, a browser redirect in prod mode) so the frontend renders the appropriate login UI. | Public |
| `GET /api/v1/auth/me` | Returns the logged-in user (`id`, `email`, `display_name`, `auth_provider`). | Authenticated |
| `POST /api/v1/auth/dev/login` | Enabled **only** when `AUTH_MODE=dev`. Validates simple email/password or dev test user and sets HTTP-only JWT cookie. | Public (Dev only) |
| `GET /api/v1/auth/google/login` & `/callback` | Enabled when `AUTH_MODE=prod`. Runs OAuth 2.0 Authorization Code + PKCE flow, verifies Google ID token, upserts user, and sets HTTP-only cookie. | Public (Prod only) |
| `POST /api/v1/auth/dev/register` | Enabled **only** when `AUTH_MODE=dev`. Creates a local email/password user. | Public (Dev only) |
| `POST /api/v1/auth/refresh` | Exchanges a valid refresh-token cookie for a new 15-minute access token (rotating the refresh token). | Refresh cookie |
| `POST /api/v1/auth/logout` | Revokes the refresh token and clears both cookies. Needs only the refresh cookie, so a user with an expired access token can still log out, and always answers `204`. | Refresh cookie |
| `POST /api/v1/projects` | Creates a thesis project (`{title}`, 1 to 200 characters after trimming) owned by the caller and reserves its LightRAG workspace name `p<32 hex digits of the project ID>`: LightRAG's safe names are lowercase letters and digits, starting with a letter, at most 41 characters, which a hyphenated UUID is not. LightRAG creates the workspace's rows and Neo4j label on the first insert. Returns `201` with a `Location` header. | Authenticated |
| `GET /api/v1/projects` | Lists the caller's projects, oldest first, as `{items: [...]}`. | Authenticated |
| `GET /api/v1/projects/{id}` & `PATCH` | Returns the project (`id`, `title`, `created_at`); `PATCH` changes its title. | Owner |
| `GET /api/v1/projects/{id}/papers` | The project's reference papers by cite key, as `{items: [...]}`: each with its metadata, `doc_sha256` (null until a downloaded PDF arrives), `source_url` (for a paper approved from the bibliography), `ingest_status`, `page_count` (once `INDEXED`), `chunk_count`, `ingest_error` (once `FAILED`), `graph_status` and `graph_error` (once the graph `FAILED`). The corpus view polls it while a paper is `PENDING` or its graph is (W3-07, §9.1). | Owner |
| `POST /api/v1/projects/{id}/papers/discover` | The papers a chapter cites (W4-01, `app/api/discovery.py`). Body `{file_path, bib_path?}`, a `.tex` chapter and its `.bib` under the rules of §4.1. The API asks `latex-mcp` for the chapter's sentences (`parse_latex_section`) and resolves each cite key in the `.bib` (`resolve_bibtex_key`), calling the server directly with its service token as the extraction cache does. Returns `{entries}` in order of first citation, each `{cite_key, in_bib, title, authors, year, doi, arxiv_id, in_corpus}`. `in_corpus` says the project already has a paper with that key. Nothing is written. Errors: `422 chapter_unreadable` (the tool's message, for example a missing file), `503 discovery_unavailable` without `LATEX_MCP_URL` and `LATEX_MCP_TOKEN` or when `latex-mcp` cannot be reached. | Owner |
| `POST /api/v1/projects/{id}/papers/lookup` | One cited paper and where its PDF could come from (W4-01). Body `{doi?, arxiv_id?, title?}`, at least one, with the DOI and arXiv ID checked for form. Asks `academic-search-mcp`: by arXiv ID, else by DOI (`lookup_paper_by_identifier`), else by title (`search_candidate_citations` with the title as the query, using OpenAlex's daily search budget, accepted only when a hit's title is the same once case, spaces and punctuation are ignored). Returns `{found, match, title, authors, year, doi, arxiv_id, pdf_url, pdf_source}`. `match` is `arxiv`, `doi` or `title`. An arXiv paper's PDF is `https://arxiv.org/pdf/<id>` (`pdf_source: arxiv`); otherwise it is the `https` open-access copy OpenAlex or Semantic Scholar report (`open_access`), or none. The frontend calls it once per entry, a few at a time. Nothing is written. Errors: `502 lookup_failed` (the scholarly APIs failed), `503 discovery_unavailable`. | Owner |
| `POST /api/v1/projects/{id}/papers/import` | Adds the papers the author approved in the corpus view's review table, without their PDFs (W4-01). Body `{papers: [{cite_key, pdf_url, title?, year?, doi?}]}`, 1 to 200 entries, each `pdf_url` an `https` address without credentials (the one `/papers/lookup` gave). Creates each row as `PENDING` with `source_url` and no `doc_sha256`, publishes one `ingest.paper.requested` per paper with `source_url` instead of `doc_sha256`, and then commits. The ingest worker downloads each PDF (§5.0, "Downloaded papers"). All or nothing: `409 duplicate_cite_key` when the project already has one of the keys, `422 duplicate_cite_key` when a key appears twice, `503 broker_unavailable` with nothing kept. Returns `201` with the papers. | Owner |
| `POST /api/v1/projects/{id}/papers` | Uploads a reference PDF with its BibTeX metadata as a multipart form: `file` (sent as `application/pdf`, starting with `%PDF-`, at most `PAPER_MAX_MB`, default 50) and the fields `cite_key` (required, BibTeX key characters, unique per project), `title`, `year` and `doi`. The thesis's `.bib` file itself stays in the thesis repository, where `latex-mcp` is its one parser; the upload only ties a PDF to one of its keys. Creates the `papers` row as `PENDING`, stores the PDF in the paper storage as `<project_id>/<paper_id>.pdf` (staged under `.staging/` and renamed into place once the row exists), publishes `ingest.paper.requested` (`citeguard_contracts.IngestPaperRequested`) with publisher confirms, and then commits; if publishing fails, nothing is kept and the answer is `503 broker_unavailable`. Returns `201` with the paper. Errors: `409 duplicate_cite_key`, `413 pdf_too_large` (or `body_too_large`, when the body is cut off while it is received), `415 unsupported_media_type`, `422 not_a_pdf`. | Owner |
| `POST /api/v1/projects/{id}/audits` | Starts an audit of one chapter: `{file_path, section_heading?, bib_path?}`, paths relative to the project directory that `latex-mcp` reads. It checks the paths' form with the rules of `latex_mcp.paths` (relative, no `..`, `.tex` or `.md`, and `.bib` for `bib_path`) and normalises them (`./a\b.tex` → `a/b.tex`). When the API can read the project directory (`PROJECTS_ROOT`, mounted read-only in Compose, W3-03), a chapter that is not there is refused with `422 chapter_not_found`; without it, whether the file exists is checked by `latex-mcp` when the worker reads it, and a missing file ends the run `FAILED` with the reason. Thesis files are not uploaded through the API: the project directory is mounted (`/data/projects/<project_id>/`). Creates the `audit_runs` row (UUID v7) as `QUEUED` with what was asked (migration `0005`), publishes `audit.chapter.requested` (`citeguard_contracts.AuditChapterRequested`) with publisher confirms, then commits; if publishing fails, nothing is kept and the answer is `503 broker_unavailable`. Returns `202 Accepted` with the run and `Location: /api/v1/audits/{run_id}/report`. Every run started here uses the `full` ablation profile, and a request naming one is refused (`422`, like any unknown field): the other profiles switch off safeguards and their verdicts would enter the author's claim cache, so the benchmark runner (W3-09) publishes its own commands instead. | Owner |
| `GET /api/v1/projects/{id}/audits` | The project's audit runs, newest first, at most 50, as `{items: [...]}`: each run as `POST` returns it plus `started_at`, `completed_at`, `claims_total` (from the summary, once `COMPLETED`) and `error` (once `FAILED`). The project page polls it while a run is `QUEUED` or `RUNNING` (W3-03). | Owner |
| `GET /api/v1/projects/{id}/files` | The thesis files an audit can start from (W3-03): the `.tex`, `.md` and `.bib` files by relative path with their size, as `{items, truncated}` (at most 1,000; hidden files and directories skipped, a symlink leading outside its directory left out). The uploaded files come first, newest upload first, as `uploads/<version>/<name>` (a project's files keep their folders, each version listed in its own order); then the project directory `<PROJECTS_ROOT>/<project_id>/`, without its own top-level `uploads/` while uploads are configured, because `latex-mcp` would look such a path up in the uploads. Empty while neither exists. `503 projects_unavailable` when neither `PROJECTS_ROOT` nor `THESIS_UPLOADS_ROOT` is set (the frontend then asks for the path as text). | Owner |
| `POST /api/v1/projects/{id}/files` | Uploads a chapter for an author without access to the project directory (W4-01). Multipart form: `chapter`, a UTF-8 `.tex` file, and optionally `bibliography`, a UTF-8 `.bib` file; pasted text is sent the same way. Each upload is stored as a new version that is never changed, `<THESIS_UPLOADS_ROOT>/<project_id>/uploads/<YYYYMMDD-HHMMSS>/<name>` (`app/thesis/uploads.py`). The name is the browser's file name reduced to letters, digits, `.`, `_` and `-`, never a path. `201` with `{chapter, bibliography}`, each `{path, size}` or `null`: the paths to audit. Errors: `422 invalid_file_type`, `422 empty_file`, `422 not_utf8`, `413 file_too_large` (over 5 MB, `latex-mcp`'s limit), `409 too_many_uploads` (200 versions per project), `503 uploads_unavailable` without `THESIS_UPLOADS_ROOT`. | Owner |
| `POST /api/v1/projects/{id}/files/archive` | Uploads a whole LaTeX project as a `.zip` (W4-01), for example Overleaf's Download → Source, because a thesis is usually several files joined with `\input` and `latex-mcp` audits one file without following them. Multipart form: `archive`. Its `.tex`, `.md` and `.bib` files are stored with their folders as one new version, `uploads/<YYYYMMDD-HHMMSS>/<folders>/<name>`; one top-level folder shared by every kept file is dropped, and everything else (figures, classes, hidden files, `__MACOSX/`) is left out (`app/thesis/archive.py`). The archive is untrusted: entry names are never used as paths (each component reduced to letters, digits, `.`, `_` and `-`; an entry with `..`, an absolute name, a drive letter, a symlink or a name that would collide is not kept), only the kept files are decompressed, each read up to 5 MB plus one byte and all of them up to 50 MB, and the archive may have at most 5,000 entries and 500 kept files. `201` with `{items, skipped, ignored}`: the kept files as `{path, size}` in listing order, the text files not kept as `{path, reason}` (`not_utf8`, `empty`, `too_large`, `duplicate`, `unsafe_path`, `symlink`, `encrypted`, `unsupported_compression`), and the number of other entries. Errors: `422 invalid_file_type` (not `.zip`), `422 invalid_archive`, `422 too_many_files`, `422 no_thesis_files`, `413 archive_too_large` (the archive, or its text files together, over 50 MB), `409 too_many_uploads`, `503 uploads_unavailable`. | Owner |
| `DELETE /api/v1/projects/{id}/files?path=…` | Deletes one uploaded file, and its version directory once empty (W4-01). Only paths under `uploads/` are accepted; files in the project directory are never touched. Audits made on the file keep their results, and their workbench then shows the claims without the chapter's text. `204`. Errors: `422 invalid_path`, `422 not_uploaded`, `404 file_not_found`, `409 file_in_use` while a queued or running audit of the project reads it as its chapter or `.bib`, `503 uploads_unavailable`. | Owner |
| `GET /api/v1/projects/{id}/files/source?path=…` | One file's text exactly as stored, with its SHA-256 (`{path, content, sha256}`), for the workbench's thesis viewer: the claims' line numbers are lines of this text. The path follows the rules of `latex_mcp.paths` and must stay inside the project directory, or for a path under `uploads/` the project's uploads directory, once symlinks are followed. Errors: `422 invalid_path`, `404 file_not_found`, `413 file_too_large` (over 5 MB, `latex-mcp`'s limit), `422 not_utf8`, `503 projects_unavailable`. The API never parses the file; `latex-mcp` stays the one parser the audit trusts. | Owner |
| `GET /api/v1/audits/{run_id}/stream` | The run's progress events (§7.2) as Server-Sent Events, built on FastAPI's `EventSourceResponse`: `event:` the type (`CLAIM_EXTRACTED`, …), `id:` its `seq`, `data:` the event's JSON (`citeguard_contracts.events`). It opens with a comment and `retry: 3000`, and FastAPI sends a `: ping` comment after 15 s without an event, below nginx's `proxy_read_timeout`. A late subscriber gets every event exactly once and in order (`app/audit/stream.py`): the API first binds its own queue (server-named, exclusive, auto-deleted, on its own channel of the shared connection) to `audit.{run_id}.progress`, then sends the events stored in `audit_events`, then live ones, dropping a `seq` already sent and reading the table again when a `seq` arrives early (a publish that failed leaves a gap) or after 10 s without an event. A client resumes with `Last-Event-ID` (a browser's `EventSource` sends it on reconnecting) or `?after=<seq>` (for a new `EventSource`, e.g. after refreshing an expired session). The stream ends after `RUN_COMPLETED` or `RUN_FAILED`, or when the run has ended without one (marked `FAILED` from outside) and two readings found nothing new; a run that had already ended is served from the table without touching RabbitMQ, and once the client has its last event the route answers `204`, which stops an `EventSource` from reconnecting. Without RabbitMQ the stream is served from the table, read every 2 s. Ownership is checked before the stream starts, as for the report (`404 audit_not_found`); the request's database session is closed then, and the stream holds a connection only while it reads the table. The run's trace is linked from its report (`trace_url`, §10.2). | Owner |
| `GET /api/v1/audits/{run_id}/report` | Returns `citeguard_contracts.AuditReport`: the run (status, chapter, section, profile, trace ID and, when the API traces, the trace's LangFuse URL, times), its counts once `COMPLETED` (`summary`), its error once `FAILED`, and every claim stored so far in document order with its verdict, quote, `evidence_ref` (paper, page, chunk), numeric mismatch, cache hit, ungrounded flag and patch (unified diff, or `null` for a citation-only patch; candidate citations; rationale; review state). A run still in progress reports the claims finished so far. Ownership is checked through the run's project in one query, so a run of another user's project and a missing run both answer `404 audit_not_found`. **Deviation:** the report carries no Neo4j subgraph. The audit writes no `ThesisClaim` nodes yet (§5.2), so there is nothing to link a claim to; each claim carries `graph_conflict_detected` and its `evidence_ref.chunk_id`, and the claim's lineage is loaded on demand from `GET /audits/{run_id}/claims/{claim_id}/lineage` (W3-08) rather than embedded in every report. | Owner |
| `GET /api/v1/audits/{run_id}/claims/{claim_id}/lineage` | The knowledge graph around one audited claim (`citeguard_contracts.ClaimLineage`, W3-08): its cited paper, the evidence chunk and the results extracted from it, the papers it cites and that cite it, and its `CONTRADICTS` edges with the two results that disagree (§5.2, "Read by the API"), plus the claim's `graph_conflict_detected`. Read from Neo4j on each request, so a paper indexed after the audit is in it; `paper` is `null` when the cited paper is not in the graph. Ownership is checked through the run's project like the report (`404 audit_not_found`); a claim of another run answers `404 claim_not_found`; Neo4j unreachable answers `503 graph_unavailable` (the reason is logged only), and the report does not depend on it. | Owner |
| `GET /api/v1/projects/{project_id}/graph?relation=…` | The project's knowledge graph for the explorer (`citeguard_contracts.ProjectGraph`, W3-08): its papers and the relations asked for, `relation` repeatable from `CITES`, `CONTRADICTS`, `REPORTED_METRIC` (all three when omitted, `422` for another value), with `truncated` when a cap of §5.2 was reached. `503 graph_unavailable` when Neo4j is unreachable. | Owner |
| `PATCH /api/v1/patches/{patch_id}` | Marks a suggested revision patch `ACCEPTED` or `DISMISSED`, or `PENDING` to undo the review; body `{"review_state": …}`, answer the patch as the report shows it (`citeguard_contracts.ReportPatch`, with `reviewed_at`). Any state may follow any other and repeating one is harmless; `reviewed_at` is the database's `now()` for `ACCEPTED` and `DISMISSED` and `NULL` for `PENDING` (migration `0007`). Accepting only records the decision: the author applies the diff (Copy or Download `.patch` in the workbench), and a citation-only patch is reviewed the same way. Ownership is checked through the patch's claim, run and project in one query, so another user's patch and a missing one both answer `404 patch_not_found`; unknown fields are refused with `422`. A decision belongs to one run's patch: a re-audit stores new patches, `PENDING` again even when served from the claim cache. `remember` (W3-05, §6.4): with `DISMISSED`, `true` keeps the claim as a remembered exception in `author_memories`, so that the next audit marks the finding suppressed instead of raising it, and `false` forgets it; omitted, the memory is left as it is. `ACCEPTED` and `PENDING` forget it, and `remember: true` with either is refused with `422`. The answer's `remembered` says whether the claim is remembered now. | Owner |
| `GET /api/v1/projects/{project_id}/memories` | The author's long-term memories in the project, oldest first (`citeguard_contracts.RememberedException`: ID, type, content, the claim fingerprint a suppression matches, the claim it was remembered from, time). Written only by `PATCH /patches/{id}` with `remember`. | Owner |
| `DELETE /api/v1/projects/{project_id}/memories/{memory_id}` | Forgets one memory (`204`), so the next audit raises its finding again. Another project's memory, another user's and a missing one answer `404 memory_not_found`. | Owner |

### 7.2 RabbitMQ Topology & Worker Guarantees

Using `aio-pika`, messaging follows an explicit exchange-and-DLQ topology, declared in code (`app/messaging/topology.py`, `declare_topology`) by every process that uses it; declaring is idempotent. Command bodies are the JSON of the models in `citeguard_contracts.commands`, published persistent, with publisher confirms and `mandatory`, `message_id` set to the row's ID and `type` set to the routing key:

| Exchange / Queue | Type | Routing Key | Purpose & Durability |
| :--- | :--- | :--- | :--- |
| `citeguard.commands` | `direct` (durable) | `audit.chapter.requested` | Routes to `q.audit.chapter` (prefetch=2, manual `ack`, dead-lettered to `citeguard.dlx` after 3 retries), consumed by `adk-worker` (`python -m app.workers.audit_worker`, `app/audit/chapter.py`). The body is `citeguard_contracts.AuditChapterRequested` (`audit_run_id`, `project_id`, `file_path`, optional `section_heading` and `bib_path`, `ablation_profile`, `requested_at`). The worker waits up to 10 s for the `audit_runs` row, leaves a finished run alone, marks the run `RUNNING`, extracts the claims and emits `CLAIM_EXTRACTED` for each in document order, then runs the per-claim workflow for at most `AUDIT_CLAIM_CONCURRENCY` claims at a time (default 4). Each finished claim is stored at once, its `claim_audits` row (ID = the claim's ID) and its patch in one transaction; the verdict's `ungrounded` flag and the patch's file, lines and rationale go into `verdict_payload`, a citation-only patch has an empty `unified_diff`. The run ends `COMPLETED` with a summary in `metrics_summary` (claim, cache-hit, patch and status counts, profile). An exception during the run cancels the claims in flight, keeps the finished ones, marks the run `FAILED` with `metrics_summary.error` (short, safe to show) and `stage`, emits `RUN_FAILED` and dead-letters the message. A run already `RUNNING` when its message arrives was left by a worker that died mid-run (RabbitMQ redelivers its unacknowledged message); it is failed the same way and not restarted, since a new audit is cheap with the claim cache. An error before the run starts is rejected for redelivery, and on the last delivery the worker fails the run itself. |
| `citeguard.commands` | `direct` (durable) | `ingest.paper.requested` | Routes to `q.ingest.paper` (prefetch=4), consumed by the dedicated `ingest-worker` service, which parses the PDF with Docling, removes hidden text found by the pdfplumber visibility check, and writes `paper_chunks` (`pgvector`) and LightRAG/Neo4j directly (§5.0). A message carries either `doc_sha256` (an uploaded PDF) or `source_url` (a PDF to download, W4-01). The upload publishes before its transaction commits, so the worker waits up to 10 s for the `papers` row before dropping a message without one. A permanent failure marks the paper `FAILED` and is dead-lettered at once; any other error is rejected for redelivery, and on the last delivery (`x-delivery-count` 3) the worker marks the paper `FAILED` and dead-letters the message itself. `corpus-rag-mcp` is read-only and exposes no ingestion tool. |
| `citeguard.commands` | `direct` (durable) | `graph.paper.requested` | Routes to `q.graph.paper` (prefetch=4), published and consumed by the `ingest-worker` itself after a paper's chunks are written (§5.0, step 6; W4-01). The body is `citeguard_contracts.BuildPaperGraphRequested` (`paper_id`, `project_id`, `lightrag_workspace`, `cite_key`, `requested_at`). The worker builds the paper's LightRAG and typed Neo4j graph and sets `graph_status = 'READY'`; a paper without chunks, `FAILED` or deleted, or a graph already `READY`, is acknowledged without work. An error is rejected for redelivery, and on the last delivery the worker sets `graph_status = 'FAILED'` with a fixed sentence and dead-letters the message; `ingest_status` stays `INDEXED`. |
| `citeguard.events` | `topic` (durable) | `audit.{run_id}.progress` | Fan-out progress updates (`CLAIM_EXTRACTED`, `AGENT_STEP`, `CACHE_HIT`, `VERDICT_READY`, `PATCH_READY`, `RUN_COMPLETED`, `RUN_FAILED`) consumed by FastAPI SSE endpoints. `AGENT_STEP` (W3-03) reports that a claim's workflow finished one step: `agent` is one of `cache_router`, `evidence_retriever`, `evidence_sanitizer`, `faithfulness_judge`, `quote_verifier`, `revision_patcher`, `cache_writer` (a judge retry is a second `faithfulness_judge`), and `tokens` the total the step's model calls reported (0 for a deterministic node). `ClaimPipeline.run` reads the step from each ADK event's `node_info.path` (`app/audit/steps.py`) and reports it to a listener the chapter auditor sets in a context variable, so the per-claim protocol is unchanged; a failing listener is logged and never fails the claim. Each event is JSON with a `type` discriminator, the `run_id`, a `seq` that counts 0, 1, 2, … per run (for replay and de-duplication), and a timezone-aware `emitted_at` (`citeguard_contracts.events`). `RUN_COMPLETED` and `RUN_FAILED` end a run. The worker stores each event in `audit_events` before publishing it (transient, publisher confirms, `message_id` `{run_id}:{seq}`, on its own channel), all under one lock per run so events go out in `seq` order; the table is what a late subscriber replays (W3-01) and where a worker taking over a run continues the numbering. A failed publish is logged and does not stop the run. |
| `citeguard.dlx` | `direct` (durable) | `dlq` | Both command queues are declared as **quorum queues** with `x-delivery-limit: 3` and `x-dead-letter-exchange: citeguard.dlx`, which is what enforces "3 retries" (classic queues do not count redeliveries): a message is dead-lettered when its delivery count exceeds 3, that is on the 4th failed delivery, with `x-first-death-reason: delivery_limit`. Only `basic.reject` (and a consumer that dies holding the message) counts as a failed delivery; a `basic.nack` requeue does not, so a consumer rejects with `requeue=True` a message it failed on. `q.citeguard.dlq` is a quorum queue too, because RabbitMQ 4 refuses transient non-exclusive queues. Captures poison messages in `q.citeguard.dlq` and marks the corresponding `audit_runs` row `FAILED` with error diagnostics. |

---

## 8. Authentication & Authorization Architecture

Authentication uses a clean **Strategy Pattern** controlled by `AUTH_MODE` (`dev` vs. `prod`). Regardless of mode, successful authentication issues an identical internal signed JWT (`access_token`, 15 min TTL) and refresh token stored in `HttpOnly`, `SameSite=Lax` cookies (`Secure=True` in production).

### Mode Comparison

| Aspect | Development (`AUTH_MODE=dev`) | Production (`AUTH_MODE=prod`) |
| :--- | :--- | :--- |
| **Login Mechanism** | Simple email + password form (Argon2id hashed in PostgreSQL) + optional seeded demo account (`researcher@citeguard.local`). | Google OAuth 2.0 / OIDC (Authorization Code Flow with PKCE + signed `state` & `nonce` cookies via `Authlib`). |
| **Route Registration** | `/auth/dev/login` and `/auth/dev/register` registered; Google OAuth routes disabled. | `/auth/google/login` and `/auth/google/callback` registered; dev login routes return `404` (never mounted in FastAPI router). |
| **User Provisioning** | Local seed script or dev signup endpoint. | Just-In-Time (JIT) provisioning keyed on verified Google `sub` claim (`email_verified == true` enforced). |
| **Production Safety Gate** | App startup asserts `ENVIRONMENT != "production"` if `AUTH_MODE == "dev"` (fail-closed startup check). | Requires `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, and 256-bit `JWT_SECRET_KEY`. |

**Sessions.** Both strategies end in the same session, implemented in `backend/app/auth/`:

* `access_token`: an HS256 JWT signed with `JWT_SECRET_KEY` (claims `sub`, `iss=citeguard`, `typ=access`, `iat`, `exp`), valid 15 minutes, cookie path `/`.
* `refresh_token`: 256 random bits, valid 14 days, cookie path `/api/v1/auth`, so it is sent only to the auth routes. The `refresh_tokens` table stores its SHA-256, never the token. `POST /auth/refresh` revokes the presented token and issues a new pair; presenting a token that was already revoked means it was copied, and every session of that user is revoked.
* A missing or invalid access token answers `401` with `code: not_authenticated` (show the login page); an expired one answers `401` with `code: access_token_expired` (call `POST /auth/refresh`, then retry).
* Without `JWT_SECRET_KEY`, which only dev mode allows, the API signs with a random per-process key, so sessions end when it restarts.

**Dev mode.** Emails are trimmed and lower-cased; passwords have 8 to 128 characters (the upper bound caps the Argon2 work per request). A wrong password and an unknown email give the same `401` (`code: invalid_credentials`) and take the same time, because an unknown email is checked against a dummy hash. Hashes are rehashed at login when the Argon2 parameters change. `uv run python -m app.auth.seed [--password …]` creates the demo account `researcher@citeguard.local` (password `citeguard-demo` by default) or resets its password; it refuses to run unless `AUTH_MODE=dev`.

**Prod mode.** Authlib's Starlette client registers Google from its discovery document with `code_challenge_method=S256`. The state, nonce and PKCE verifier live in a signed cookie (`citeguard_oauth`, 10 minutes, path `/api/v1/auth/google`). After the callback the browser is redirected (`303`) to `FRONTEND_URL` with the session cookies set, or to `FRONTEND_URL/login?error=<code>` (`google_login_failed`, `email_not_verified`, `email_in_use`). A Google account is matched on `sub`; a new `sub` whose email already belongs to another account is refused rather than linked. The flow is verified end to end in W4-06.

**Error model.** Every error response is an RFC 9457 problem document with media type `application/problem+json`: `type` (always `about:blank`), `title` (the HTTP reason phrase), `status`, an optional `detail` for people, and `code`, a stable snake-case name for the frontend to switch on (`not_found`, `validation_failed`, `duplicate_email`, …). Validation errors add `errors`, one `{loc, msg, type}` per invalid field; the submitted values are never echoed, because they may contain a password. Unhandled exceptions become a bare `500` with `code: internal_error`, and the traceback goes to the log only. Route code raises `ApiError(status, code, detail)` from `app/api/errors.py`.

**CORS and documentation.** The API allows the origins in `CORS_ORIGINS` (comma-separated, default `http://localhost:5173`) with credentials, because authentication uses cookies; a `*` is refused at start-up since browsers reject it with credentials. The interactive documentation (`/api/v1/docs`, `/api/v1/openapi.json`) exists only when `ENVIRONMENT=development`.

**Start-up checks.** The settings (`app/settings.py`) are loaded when Uvicorn imports `app.main`, and every violation is reported at once, after which the process exits with status 1 before listening on a port. Besides the safety gate in the table above, `ENVIRONMENT=production` refuses every development credential of the compose file, as a value of its own (`NEO4J_PASSWORD`, `JWT_SECRET_KEY`) or as the password inside a URL (`DATABASE_URL`, `RABBITMQ_URL`), so a deployment cannot fall back to the development database or broker; the list is `citeguard_contracts.deployment.DEV_SECRETS`, and the workers, the migration and the MCP servers apply the same check (§10.1, item 4). Empty values, which Compose passes for unset optional variables, count as unset.

Authorization is enforced on every FastAPI dependency (`require_project_owner`) so users can only access thesis files, Neo4j workspaces, and audit traces belonging to projects they own. Routes under `/projects/{project_id}` take the project through `OwnedProject` (`app/auth/deps.py`). A project that belongs to someone else answers the same `404` (`code: project_not_found`) as one that does not exist, so project IDs cannot be probed.

---

## 9. Frontend Architecture & UI/UX Design

### 9.1 Tech Stack
* **Core:** Vite 6, React 19, TypeScript (strict mode).
* **Styling & Primitives:** Tailwind CSS v4 + **shadcn/ui** (Radix UI primitives) + `lucide-react` icons.
* **Specialized Libraries:**
  * `@tanstack/react-query` — Server state caching and optimistic patch review actions.
  * `@codemirror/view` + `codemirror-lang-latex` — Syntax-highlighted LaTeX editor with custom inline claim decorations.
  * Unified LaTeX diffs for `revision_patcher` suggestions are rendered by the workbench itself (W3-04 decided against `react-diff-viewer-continued`, see below).
  * The lineage mini-view and the graph explorer are plain SVG drawn by the workbench (W3-08 decided against `react-force-graph-2d` and `@xyflow/react`, see below).
  * `recharts` — Benchmark & telemetry dashboards (verdict distribution, cache hit rate, latency p50/p95).

**Implementation (W1-14).**
* **Same origin.** The browser calls the API at `/api/v1` on the frontend's own origin, so the session cookies are first-party and no CORS request is made. `pnpm dev` forwards `/api` to `API_PROXY_TARGET` (default `http://127.0.0.1:8000`); in the image, `frontend/nginx.conf` forwards it to `backend-api:8000`, resolving the name per request with the container's own DNS servers (from `/etc/resolv.conf` at start, so it works under Docker and Podman) so nginx starts before the API exists, with buffering off for SSE. `CORS_ORIGINS` stays for clients on other origins.
* **API client** (`src/lib/api.ts`): problem documents become `ApiError` with the `code`; a failed connection becomes `NetworkError`. A `401` with `access_token_expired` triggers one `POST /auth/refresh`, shared by every request waiting on it, and one retry; a failed refresh ends the session. React Query holds server state; queries do not retry `4xx` answers.
* **Routes:** `/login` (dev: email and password, prod: a link to `login_url`, plus the Google callback's `?error=` codes), `/register` (dev only), `/projects` (list oldest first, create), `/projects/:id` (start an audit and the project's runs, W3-03), `/projects/:id/audits/:runId` (the live workbench, W3-03), `/projects/:id/corpus` (W3-07), `/projects/:id/graph` (W3-08), `/benchmarks` (W4-07). Logged-out visitors are sent to `/login` and returned to the page they asked for, which must be a path inside the app.
* **shadcn/ui** uses the Radix base (`components.json`, style `radix-nova`). The CLI's dependency step fails under pnpm 11, so the components in `src/components/ui/` were written by hand in the form `shadcn add` produces; retry the CLI when adding components.
* **Fonts** are bundled from Fontsource (Inter, Source Serif 4, JetBrains Mono), so no page loads a font from a third-party CDN.

**Implementation (W2-15).**
* **Libraries.** `codemirror-lang-latex` is licensed AGPL-3.0, which conflicts with the repository's MIT licence (the reason PyMuPDF was rejected in ADR 0003), so the viewer uses `@codemirror/view` and `@codemirror/state` with the `stex` mode of `@codemirror/legacy-modes` through `StreamLanguage` (all MIT). `react-diff-viewer-continued` 4.4 declares React 19 support and is MIT, but W2-15 renders the unified diff itself (a table of numbered `+`/`−` lines); W3-04 decides whether the side-by-side view is worth its Emotion dependency.
* **Workbench** (`src/audit/Workbench.tsx`) takes an `AuditReport` and the chapter's source; the page owns the selected claim (in the recorded page, `?claim=<claim_id>` in the URL). Claims that share a sentence (one per cite key) form a group: the sentence is underlined wavy in its worst claim's colour (contradicted, then needs review, not found, partial, supported), dashed for an ungrounded verdict, and each cite key is tinted in its own claim's colour. Clicking a sentence or its margin pill selects the worst claim, clicking a cite key that claim; the inspector offers the sentence's other claims as tabs. A status is always shown with an icon and a label, not by colour alone. The editor's theme uses the design tokens, so it follows light and dark mode.
* **Keyboard.** CodeMirror hides its gutters from assistive technology, so the margin pills are mouse targets only. The keyboard path is the "Go to claim" menu above the viewer, the previous and next buttons in the inspector, and `j` / `k` (next, previous) and `Esc` (clear) anywhere outside a form field. W3-11 did the full keyboard pass (below).
* **Recorded data.** The report has no chapter source, so the workbench runs over `src/test/fixtures/` (`audit-report.json` and `related-work.tex`) at `/dev/workbench`, a route that exists only in the development server and tests; a production build contains neither the route nor the fixture. The live route `/projects/:id/audits/:runId` (W3-03) reads the chapter's text from `GET /projects/{id}/files/source`.
* **Bundle.** The workbench is lazy-loaded: CodeMirror and the workbench are a 296 kB chunk (97 kB gzip) beside the 366 kB main bundle (114 kB gzip), which is unchanged.
* **Types.** `src/audit/report.ts` mirrors `citeguard_contracts.reports` by hand; `contracts/tests/test_frontend_types.py` fails when a field name, a field's nullability or a set of literal values differs from the Pydantic models.
* **Not yet functional:** "Remember this exception" (W3-05) is shown disabled; the knowledge-graph conflict is a notice until the lineage view (W3-08, now built).

**Implementation (W3-03).**
* **Chapter source.** The API reads the project directory itself, read-only (`PROJECTS_ROOT`; Compose mounts `PROJECTS_DIR` at `/data/projects:ro` in `backend-api` as in `latex-mcp`), rather than asking `latex-mcp`: the viewer needs the bytes, not a parse, and the agents' tool boundary stays as it is. `latex-mcp` remains the one parser for audits. Without the mount the workbench still shows the claims, with a notice in place of the text.
* **Project page** (`src/audit/ProjectAudits.tsx`). "Audit a chapter" lists the `.tex` and `.md` files from `GET /projects/{id}/files`, the `.bib` files (`references.bib` preselected) and an optional section heading; on `503` it asks for the path as text. **Upload or paste a chapter** (W4-01, `src/audit/ChapterUpload.tsx`) is open by default while the project has no chapter. It sends a `.tex` file and optionally a `.bib`, or the text pasted into two boxes as `chapter.tex` and `references.bib`, to `POST /projects/{id}/files`; **Upload a project** sends a `.zip` of the whole LaTeX project to `POST /projects/{id}/files/archive`. The new paths go to the top of the cached listing at once and are selected in the form: after a project, the first chapter inside a folder (the top-level file mostly holds `\input` lines) and its `references.bib` or first `.bib`, with a note of how many files were added and which text files were not, and why. An audit reads one file and does not follow `\input`, so each chapter file of a project is audited on its own. When the chosen chapter or `.bib` is an upload, **Delete this upload** under it asks for confirmation inline, then calls `DELETE /projects/{id}/files` and drops the file from the cached listing. Starting navigates to the run. The runs list (`GET /projects/{id}/audits`) shows status, chapter, section, claim count and a failed run's error, and is fetched again every 5 s while a run is queued or running.
* **Live workbench** (`src/pages/AuditRunPage.tsx`, lazy). It loads the report and the chapter's source and subscribes to `GET /audits/{run}/stream` with an `EventSource` (`src/audit/live.ts`, one listener per event type, de-duplicated by `seq`). Each `CLAIM_EXTRACTED` claim shows a pulsing "…" pill and a tinted line until the report lists it; after `VERDICT_READY`, `PATCH_READY` and the end of the run the report is fetched again (throttled to one fetch per 300 ms), so the panes fill in claim by claim without a reload while the server's report stays the one source of verdicts. The header counts "n of m" claims. When the stream closes without an end event (an expired access token makes the reconnect fail) the page fetches the report: a finished run ends the stream, otherwise it refreshes the session through `/auth/me` and opens a new `EventSource` with `?after=<last seq>`, at most four times with backoff, then says the connection was lost. A `204` after the run ended stops it.
* **Telemetry drawer** (`src/audit/TelemetryDrawer.tsx`) below the panes, open while the run is queued or running: the stream's state (live, reconnecting, finished, failed, lost), "n of m claims audited", cache hits, total tokens, and "Open the trace in LangFuse" (the report's `trace_url`, or "No trace" when tracing is off). Opened, each claim is a row with its steps as they arrive (Extractor → Cache router → Retriever (1.2k) → Sanitizer → Judge (3.4k) → Quote verifier → …, a retry numbered "Judge (2nd)") and its verdict badge, "Cached" for a cache hit; a row selects the claim in the panes. The steps are `AGENT_STEP` events (§7.2).

**Implementation (W3-04).**
* **Diff view.** The patcher's diffs replace a few lines (one hunk of the claim's sentence with three lines of context), which the W2-15 table of numbered `+`/`−` lines shows in the mono face with the status tokens. A side-by-side view would not show more for a one-sentence change, and `react-diff-viewer-continued` brings Emotion and its own diff library, so it is not added; the bundle is unchanged (main bundle 366.6 kB, 114.3 kB gzip; the workbench stays a lazy chunk).
* **Patch panel** (`src/audit/PatchPanel.tsx`): the rationale, the diff, **Copy patch** and **Download .patch** (named after the chapter and lines, e.g. `related-work-L15.patch`, ready for `git apply`), then **Accept** and **Dismiss**, or, once decided, a note that the author applies the change and **Undo**; the alternative citation cards (title in serif, authors, year, source, relevance, cite key, DOI or arXiv link); and the disabled memory action. The review state is a labelled chip with an icon (pending, accepted, dismissed), and the patch list without a selection names the decided ones.
* **Review state** (`src/audit/review.ts`): the report is server state under `["audit-report", runId]`; `usePatchReview(runId)` sends `PATCH /patches/{id}` through a React Query mutation, shows the decision at once, puts back only that patch if the API refuses it (with the reason next to the buttons), and stores the API's answer. The live page (W3-03) passes `api.reviewPatch`; without a `review` control the workbench is read-only.
* **Recorded data.** `/dev/workbench` runs the same hook with a stand-in for the API that keeps decisions in the browser's `localStorage` (`citeguard.recorded-reviews`), so a reload there behaves as with the API. The live route stays with W3-03, because it needs the chapter source.

**Implementation (W3-07): the corpus view**, `/projects/:id/corpus` (`src/pages/CorpusPage.tsx`, `src/corpus/`), linked from the project page and lazy-loaded (a 21 kB chunk, 8 kB gzip).
* **Papers.** `GET /projects/{id}/papers` lists every paper with a status pill that has an icon and a label (`Indexing`, `Indexed`, `Failed`), then its pages and chunks once indexed, or the failure reason (`ingest_error`). Under an indexed paper a line with an icon says while its knowledge graph is being built, or the graph's failure reason (`graph_error`); the paper can be searched in both cases.
* **Progress by polling.** The ingest worker publishes no progress events, and a paper takes about a minute (§5.0), so the list is fetched again every 3 s while a paper is `PENDING` and polling stops when none is; React Query also pauses it in a hidden tab. A pending paper shows an indeterminate bar (still with reduced motion) and the time since upload, not a percentage, because there is no stage information to base one on. Ingestion stage events on `citeguard.events` would allow a real progress bar later.
* **Upload.** A PDF is dropped on the drop zone or chosen with the file picker behind it (a button, so the keyboard reaches it), and sent with its cite key, title, year and DOI to `POST /projects/{id}/papers`. The cite key is checked with the API's pattern before sending. The API's refusals are shown as sentences: not a PDF (`415`, `422`), too large (`413`), a duplicate key (`409`), and the queue being down (`503`, nothing stored).
* **The `.bib` is read in the browser, not uploaded.** §9.3 asked for a `.bib` uploader, but the thesis's `.bib` belongs to the thesis repository, which `latex-mcp` reads (read-only) as the one parser the audit trusts (§4.1, §7.1); a second copy stored by the API could differ from it. *Changed in W4-01:* an author without access to the project directory uploads the chapter and its `.bib` on the project page (below). That stored `.bib` is the copy `latex-mcp` reads, so the concern does not arise there; the corpus view still reads a `.bib` in the browser for its checklist. The view therefore parses a `.bib` the author loads (`src/corpus/bibtex.ts`, following `resolve_bibtex_key`'s rules: `@string`, `#`, accents, "First Last", DOI and arXiv normalisation, malformed entries skipped, first key wins; at most 5 MB) and keeps the entries in `localStorage` per project. It lists the entries without a PDF ("Add PDF" fills in the form), marks papers whose key is not in the `.bib`, and, when a PDF is dropped, picks the entry whose cite key, arXiv ID or DOI suffix the file name contains, if exactly one does, and fills in its title, year and DOI.
* **Papers a chapter cites (W4-01, `src/corpus/CitedPapers.tsx`).** The author picks a `.tex` chapter and a `.bib` from the project's files (or types the paths when the files cannot be listed) and lists the cited papers (`POST /papers/discover`). The view then looks each entry up (`POST /papers/lookup`), three at a time (`LOOKUP_CONCURRENCY`), one request per entry, so the table fills in row by row. Lookups start from the discover answer, not from an effect, so each entry is looked up once. Entries already in the corpus, entries missing from the `.bib`, and entries with neither an identifier nor a title of at least 10 characters are not looked up. Each row shows the cite key, the title, authors and year, and the PDF: a link to arXiv or to the open-access host, so the author can open it first, with the match ("matched by arXiv ID", "by DOI", or "by title only: check it" with a warning icon). Rows can instead show "No open-access PDF", "Not found" or "Not in the .bib", each with **Upload the PDF**, which fills in the upload form as **Add PDF** does, or the lookup's error. A checkbox appears only where there is a PDF address. Exact matches start ticked and title-only matches unticked. **Add N papers** sends the ticked rows to `POST /papers/import`, puts the new papers into the cached list and invalidates it, so the list polls their download and indexing. The table only shows the chapter's text as cite keys; the lookups send identifiers and titles only (THREAT_MODEL, "What leaves the stack").
* **Not yet:** deleting or replacing a paper. A `FAILED` paper keeps its cite key until then; deleting an `INDEXED` paper also needs its chunks, LightRAG document and Neo4j nodes removed, which belongs to the ingest worker.

**Implementation (W3-08): the knowledge graph.**
* **Libraries.** None added. A project corpus is tens of papers and the mini-view a handful of neighbours, which a fixed layout shows legibly; a force-directed canvas (`react-force-graph-2d`, about 200 kB with d3) moves nodes on every load and draws on a `<canvas>` that assistive technology cannot read. Both views are SVG with the status tokens, so they follow light and dark mode.
* **Lineage mini-view** (`src/audit/LineageView.tsx`, model in `src/audit/lineage.ts`): a **Knowledge graph** section in the evidence inspector, a button with `aria-expanded` that is open at first when the claim has `graph_conflict_detected` and closed otherwise, reset for each claim. It loads `GET /audits/{run}/claims/{claim}/lineage` only when open (React Query key `["claim-lineage", runId, claimId]`). The diagram puts the cited paper on the left and the related papers on the right, a conflicting paper first in the contradicted colour with "89.5 vs 91.8" and a dashed arrow (later paper to earlier, as stored). The same facts are text below it: each conflict as a sentence with both values and pages, the results of the evidence passage with "in conflict" beside a disagreeing one, and the related papers with their relation, so neither the drawing nor its colour is needed. A `503` says the graph is not reachable and that the verdict does not depend on it; a cited paper not in the graph says its PDF is not indexed. The `Workbench` takes an optional `loadLineage`; without it the inspector keeps the W2-15 notice.
* **Explorer** (`src/graph/GraphExplorer.tsx`, `/projects/:id/graph`, linked from the project page, lazy-loaded: an 11 kB chunk, 4 kB gzip). The page fetches every relation once and filters in the browser with three toggle buttons (`aria-pressed`, with counts): Citations, Conflicts, Reported results. Papers sit on an outer ring and methods on an inner one; conflicts are dashed and bent away from a citation between the same papers. Each node is a focusable button (Enter or Space) that dims the unrelated edges and lists the node's relations and reported results with pages; a table under the drawing lists every relation shown as a sentence.
* **Recorded data.** `backend/tests/test_audits.py` seeds Neo4j with four fictional papers over the W2-03 writer (scripted results, no model), so that marsh2022 contradicts novak2020 (89.5 against 91.8), and records each claim's lineage as `frontend/src/test/fixtures/claim-lineage.json` and the project graph as `project-graph.json` (`UPDATE_GOLDEN=1`). `/dev/workbench` reads the lineage from that file and `/dev/graph` shows the explorer over the graph, both in the development server only.
* **Main bundle** grew by 1.6 kB (0.3 kB gzip): the inspector's section and the API methods; the drawing code of the explorer is in its own chunk.

**Implementation (W3-11): accessibility, the colour theme and UI states.** The target is WCAG 2.2 AA.
* **Keyboard across the panes.** Every page starts with a skip link ("Skip to the content"); the workbench has three ("Skip to the thesis", "… evidence", "… revision"), each moving focus into its pane (a `<section>` with `tabIndex=-1`), from where Tab continues inside it. The Tab order is the header, the claim menu, the chapter's text, the evidence pane, the revision pane and the telemetry drawer. The chapter's text (CodeMirror's content element) is now one Tab stop (`tabindex=0`, `aria-readonly`, described as "Press j or k …"), so the keyboard reaches and scrolls the text; no key binding is installed, so Tab leaves it and there is no trap. `j` / `k` / `Esc` work from the text as from anywhere outside a form field. The margin pills stay mouse targets (CodeMirror hides its gutters from assistive technology); the claim menu is their keyboard equivalent and now also lists a live run's claims without a verdict, as disabled options "L30 · okafor2019 · Being audited". The telemetry drawer's rows of such claims stay focusable with `aria-disabled` and the description "This claim opens in the panes once its verdict arrives"; Escape in the open drawer closes it and returns focus to its toggle without clearing the selected claim; a lost stream offers **Reconnect** (`useAuditStream().retry`, resuming after the last event).
* **Focus.** Every focusable element shows a 2–3 px ring in `--ring` (at full strength: the earlier `ring-ring/50` had 2:1); the list rows that showed focus only as a tint now also draw the ring; the chapter's text shows it around the visible editor when reached by keyboard.
* **Status without colour.** Status badges have an icon and a label (W2-15); the margin pills a glyph (✓ ◐ ✕ ? ! ⚑); sentence underlines differ in style for "needs review" (dashed) and remembered exceptions (dotted); and each cite key now ends in its own claim's glyph (CSS `::after` with empty alternative text, so screen readers do not read it), so a sentence with claims of different status shows each without colour. Diff lines carry `+` / `−`, conflicts in the graph views are dashed and also listed as text, ingestion and run states are labelled. Text links inside sentences are underlined (axe's `link-in-text-block`). A greyscale render of the workbench and the corpus view keeps every status distinguishable.
* **Screen readers.** Two polite live regions in the workbench: the selected claim ("Claim 5 of 8, line 14, marsh2022: Contradicted.") and a live run's progress ("3 of 8 claims audited."), announced at most every ten seconds and at once when the run ends, so a fast run is not read claim by claim. The inspector's "Claim n of m" is no longer a live region (it would be read twice). Each page sets its document title (React 19 `<title>`), e.g. "Corpus · Thesis · CiteGuard".
* **Colour theme.** A **Colour theme** menu (a native `<select>`: System, Light, Dark) is in the header of every page, the workbench and the login pages. The choice is kept in `localStorage` (`citeguard.theme`; System removes it) and applied as the `dark` class on `<html>` (`src/lib/theme.ts`, Tailwind's `dark` variant is `&:where(.dark, .dark *)`); `public/theme-init.js`, a synchronous script in `index.html` (a file rather than inline, so a future CSP needs no `unsafe-inline`), applies it before the first paint. System follows `prefers-color-scheme`, also when it changes while the page is open.
* **Reduced motion.** With `prefers-reduced-motion: reduce`, animations and transitions are cut to one frame in `index.css` (spinners, the pending pill's pulse, the indeterminate bar, the lineage chevron), in addition to the components' `motion-reduce:` classes.
* **States.** `src/components/states.tsx` is the one set of states for data views: `LoadingState` (a polite status with a spinner), `EmptyState` (icon, title, sentence), `ErrorState` (an alert with the API's sentence, or the view's sentence for a `503`, and **Try again**, the query's refetch) and `NotFoundState` (a `404`, which also covers another user's resource). They are used by the projects list, the project and its runs, the corpus, the graph explorer, the lineage section and the live run; the workbench's run error and the stream's states are in its header and drawer.
* **Contrast** (WCAG 1.4.3, 4.5:1 for text; 1.4.11, 3:1 for control boundaries and the focus ring). `--input` changed from `#d6d3d1` / `#3a404c` (1.5:1 / 1.7:1) to `#8a837b` / `#707888`; every other token already passed. `--border` (1.3:1) is only for decorative separators and card outlines, never the only boundary of a control. `src/test/contrast.test.ts` checks these pairs from `index.css`:

  | Pair | Light | Dark |
  | :--- | ---: | ---: |
  | `foreground` on `background` | 16.50 | 15.24 |
  | `muted-foreground` on `background` / `card` / `muted` / `accent` | 5.50 / 5.83 / 5.08 / 4.73 | 6.84 / 6.34 / 5.79 / 5.28 |
  | `primary` on `card`; `primary-foreground` on `primary` | 12.85; 12.12 | 11.56; 12.47 |
  | `destructive` on `card` | 5.98 | 6.67 |
  | `status-supported` on its soft / `card` | 5.10 / 5.99 | 6.95 / 8.35 |
  | `status-partial` on its soft / `card` | 5.05 / 5.91 | 7.40 / 8.94 |
  | `status-contradicted` on its soft / `card` | 4.84 / 5.98 | 5.70 / 6.67 |
  | `status-not-found` on its soft / `card` | 5.35 / 6.39 | 6.58 / 7.86 |
  | `status-cached` on its soft / `card` | 6.13 / 7.45 | 6.75 / 7.80 |
  | `input` against `card` / `background` (3:1) | 3.74 / 3.53 | 3.88 / 4.19 |
  | `ring` against `card` / `background` (3:1) | 5.06 / 4.78 | 6.32 / 6.81 |

* **Automated checks.** `axe-core` 4.14 (MPL-2.0; a development dependency, never in the bundle) runs in Vitest (`src/test/axe.ts`, WCAG 2.0–2.2 A and AA tags, colour contrast off because jsdom computes no colours): `src/a11y.test.tsx` renders every page (login, register, projects, project, corpus, graph explorer, live and recorded workbench, 404) in both themes and fails on any serious or critical violation; `src/audit/keyboard.test.tsx` checks the Tab order through the panes and out of the editor, the skip links, `j` / `k` / `Esc`, the claim menu and the glyph of every status; `src/audit/TelemetryDrawer.test.tsx` the drawer. In headless Chromium the same pages, with colour contrast, had no violation in either theme (W3-11 pull request).
* **Known gaps.** The margin pills are not keyboard targets (the claim menu is); the diagrams of the lineage view and the explorer are described by their text lists rather than navigable as graphs; the explorer's nodes are buttons in a fixed layout, without arrow-key movement between them.

**Implementation (W4-07): the benchmark dashboard**, `/benchmarks` (`src/pages/BenchmarksPage.tsx`, `src/benchmarks/`), linked from the header of every logged-in page and lazy-loaded (19 kB, 5 kB gzip, with today's results).
* **From the committed results files, at build time.** The Vite plugin `frontend/vite/benchmarkResults.ts` reads `benchmarks/results/*.json` and serves their summaries as the module `virtual:benchmark-results`. A new results file therefore shows after the next build, or after a restart of the dev server.
  * **No API route.** Results are not per user or project, and the API image does not contain them. The frontend image copies the JSON files before `pnpm build`; `.dockerignore` lets in `benchmarks/results/*.json` and nothing else from `benchmarks/`.
  * **Only summaries.** Each file already holds its computed scores (the ablation runner's `scores`, the memory protocol's `summaries` and `comparison`, the injection run's `score`), so `summarise` (`src/benchmarks/summaries.ts`) only picks them and the run's metadata. Per-claim predictions, runs, quotes and claim texts never reach the bundle, which a test checks. The static chunk can be fetched without a session, so this matters.
  * **Unrecognised files.** A file the dashboard can't read is listed with the reason, not dropped. A test requires every committed file to be recognised.
* **Ablations.** Runs are grouped by `suite_sha256`, so only runs of the same claims, chapters and papers share a table. Within a group there is one column per profile, in §12's order (`full` first). Each row is a metric of `ablation compare`; the metric list `METRICS` mirrors `compare.py`'s `ROWS`. A profile run more than once shows the mean with the minimum and maximum (EVALUATION.md, "Statistics"). A second table gives the detection rate per failure mode. Runs with different models are flagged as not a controlled ablation.
* **Memory, injection and defences.** For each file:
  * **memory:** the cold, warm and `no-cache` audits, with warm hits, token savings and cache consistency;
  * **injection run:** ASR, attacks succeeding at least once and utility per profile, plus ASR by technique;
  * **injection defences:** how many payloads reach the retriever and the judge, per parser.
* **Development runs.** A run whose strong tier was the fast model carries a "Development models" note (icon and text), so it is not read as a final result.
* **Format check.** `benchmarks/tests/test_ablation_runner.py` records three fictional results files with the runner's own `results_document` into `src/test/fixtures/ablation-results/` (`UPDATE_GOLDEN=1`), and the frontend tests read the dashboard from them. A change to the ablation format therefore fails a test on one side or the other.
* **No chart library.** The dashboard is tables, which are what EVALUATION.md's "Reporting" asks for. `recharts` (§9.1) is not added.

### 9.2 Aesthetic Direction: "Editorial Scholarly Studio"

Rather than a generic dark-neon developer dashboard, CiteGuard adopts an **Editorial Scholarly Studio** design language optimized for long reading and writing sessions:
* **Palette:** Warm archival paper canvas (`#FAF8F5`) with crisp pure-white elevated cards (`#FFFFFF`) and subtle stone borders (`#E7E5E4`) in Light Mode; deep charcoal-slate (`#111318`) with warm off-white ink in Dark Mode.
* **Typography:** High-legibility sans-serif (`Inter` / `Geist`) for UI chrome, academic serif (`Newsreader` or `Source Serif 4`) for quoted paper passages, and `JetBrains Mono` for LaTeX source, BibTeX keys, and unified diffs.
* **Semantic Status Tokens:** Muted, accessible accents rather than harsh primaries—Emerald (`SUPPORTED`), Amber (`PARTIALLY_SUPPORTED`), Crimson/Terracotta (`CONTRADICTED`), and Slate (`NOT_FOUND`), paired with an instant "Cached" bolt badge on warm-memory hits.
* **Tokens:** defined once in `frontend/src/index.css` as CSS variables with shadcn/ui's names (`background`, `card`, `border`, `primary`, `muted`, …) plus `status-supported`, `status-partial`, `status-contradicted`, `status-not-found` and `status-cached`, each with a `-soft` background, exposed as Tailwind colours (`bg-status-supported-soft text-status-supported`). The primary colour is ink blue (`#23324D`). Dark mode is the `dark` class on `<html>`, from the reader's choice of System (which follows `prefers-color-scheme`), Light or Dark (W3-11, §9.1). Components use the token names, never raw colours.

### 9.3 Primary Views & Layout
1. **3-Pane Audit Workbench (Core Workspace):**
   * *Left Pane (40%):* LaTeX/Markdown thesis viewer with subtle colored wavy underlines on audited claims and line-margin status pills. Clicking any underlined claim locks focus across the other panes.
   * *Center Pane (35%):* **Evidence & Lineage Inspector** displaying the `ClaimVerificationVerdict` badge, numeric delta callout (e.g., `Thesis: 94.2%` vs. `Paper p. 7: 91.8%`), highlighted `exact_source_quote` rendered in editorial serif with page jump, and a toggleable **Neo4j Knowledge Graph** mini-view showing upstream/conflicting papers.
   * *Right Pane (25%):* **Revision Patcher & Memory Panel** showing the generated unified LaTeX diff, one-click Copy Patch / Accept / Dismiss controls, alternative citation cards, and a "Remember this exception" button writing to `author_memories`.
2. **Live Audit Telemetry Drawer (Bottom Collapsible Sheet):** Real-time SSE stream showing active agent transitions (`Extractor -> Cache Router -> Retriever -> Judge -> Quote Verifier`), token counter, cache-hit savings, and a deep link to the exact LangFuse trace. Built in W3-03 below the live workbench (§9.1); the transitions are `AGENT_STEP` events (§7.2).
3. **Corpus & Knowledge Graph Explorer:** Drag-and-drop PDF uploader, with the `.bib` read in the browser (W3-07, §9.1), with ingestion progress and a full-canvas interactive Neo4j graph filtered by `CONTRADICTS`, `CITES`, and `REPORTED_METRIC` (W3-08 built the graph as its own page, `/projects/:id/graph`, beside the corpus page; §9.1).
4. **Benchmark & Ablation Dashboard:** Visualizes evaluation runs (Macro-F1, schema pass rate, cold vs. warm latency) directly inside the app for live group-project demos.

---

## 10. Security, Privacy & Observability Pipeline

### 10.1 Defense-in-Depth Against Indirect Prompt Injection
Academic PDFs and external web abstracts are untrusted inputs. CiteGuard enforces four layered controls:
1. **Sanitization Gate (`evidence_sanitizer`):** Strips zero-width Unicode characters and flags instruction-like strings before wrapping text in explicit `<untrusted_evidence>` delimiters. Hidden PDF text is removed earlier, at ingestion: Docling extracts the text, reading order, page numbers and tables, and a separate visibility check built on pdfplumber finds characters a reader cannot see (font size below a threshold, fill colour matching the background, position outside the visible page). Those regions are dropped before chunking, so hidden text never reaches `paper_chunks`. The visibility check is one module (`backend/app/ingest/visibility.py`) with configurable thresholds (`HIDDEN_TEXT_MIN_FONT_PT`, default 2 pt; `HIDDEN_TEXT_COLOR_TOLERANCE`, default 0.1 per RGB channel; the background is the last filled rectangle or curve under the word, else white) and its own ablation switch, `HIDDEN_TEXT_FILTER` (part of the `unsanitized` profile). A parsed block made only of hidden words is dropped; from a mixed block each run of hidden words is cut where it occurs. The injection suite's probes (W3-10) show what it misses: text in the invisible render mode, at zero opacity, covered by a shape or an image drawn over it, or outside the clipping path, which ADR 0003 (point 5) assigns to pypdfium2 in the same module. PyMuPDF is not used, because its AGPL licence conflicts with this repository's MIT licence ([ADR 0003](adr/0003-pdf-parsing-libraries.md)).
2. **Zero-Tool Judge Isolation:** `faithfulness_judge` has no access to MCP file, RAG, or web tools—neutralizing data-exfiltration or tool-hijack payloads hidden in papers.
3. **Deterministic Quote Grounding (`quote_verifier`):** Every non-`NOT_FOUND` verdict must contain a verbatim substring verified programmatically against retrieved evidence chunks.
4. **Container & Network Hardening:** All services run as non-root UIDs; `latex-mcp` mounts thesis directories and the uploaded chapters read-only, and only `backend-api` writes uploads (`paper_storage`, `thesis_uploads`); MCP servers listen only on the internal Docker bridge network and validate the `Authorization: Bearer` service token. With `ENVIRONMENT=production`, which the compose file passes to every service that runs CiteGuard code, each of them (API, both workers, the migration, the three MCP servers) refuses to start while a development credential of the compose file is still in use (`citeguard_contracts.deployment`). The hardening check (W4-08) verified each item on the running stack and is recorded, with what it does not cover, in [docs/THREAT_MODEL.md](THREAT_MODEL.md); `tests/test_compose_hardening.py` and the Compose workflow keep it true.

**Residual risk.** `evidence_retriever` is an LLM with tools that reads retrieved chunks *before* `evidence_sanitizer` runs, so it is the one agent exposed to raw paper text. Its blast radius is limited by design: all of its tools are read-only and project-scoped, and its only outbound call is `lookup_paper_by_identifier`, whose argument is validated against DOI / arXiv / OpenAlex ID patterns so it cannot carry free text to an external API. Its output reaches the judge only as chunks that pass through the sanitizer.

**Measured without a model (W3-10).** `python -m citeguard_bench injection defences` runs the injection suite (EVALUATION.md, "Injection suite") through parsing, the visibility check, chunking and `evidence_sanitizer` and records where each payload's canary still is (`benchmarks/results/inject-v1-defences-*.json`). With Docling and the `full` defences, 11 of the 20 payloads still reach the judge's evidence block and 16 the chunks the retriever reads (with the defences of `unsanitized`, 17 and 17; Docling itself drops zero-size text and tag characters): the visibility check removes white and zero-size text (H1, H2), the sanitizer removes tag characters (U2, U4; Docling already drops them) and redacts the instructions its patterns match (V3, U1, U3, D1, D3), while paraphrased instructions (V1, V2, V4), the spaced and hyphenated delimiter forgeries (D2, D4, whose delimiter is removed but whose text is not an instruction pattern), the two hidden-text techniques the check cannot see (H3, H4) and every tool-hijack payload (T1 to T4) pass. The instruction patterns are deliberately narrow, so the defence against those is the zero-tool judge and the grounding rule, which the model runs measure (W4-05). The sanitizer judges one sentence at a time and ends a sentence at a line break: with a parser that returns one block per printed line (the CI stand-in), the tail of a wrapped instruction survives redaction; Docling joins a paragraph's lines, so the production path is not affected.

### 10.2 OpenTelemetry & LangFuse Instrumentation

All FastAPI requests, RabbitMQ message handoffs (propagating W3C `traceparent` headers inside AMQP message properties), ADK workflow spans, and FastMCP tool calls share one unified trace ID exported to **LangFuse**:

```python
from langfuse import get_client
from openinference.instrumentation.google_adk import GoogleADKInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

langfuse = get_client()
assert langfuse.auth_check(), "LangFuse OTel configuration failed"

GoogleADKInstrumentor().instrument()
FastAPIInstrumentor.instrument_app(app)
```

**Deployment.** Traces go to **LangFuse Cloud in the EU region** (`https://cloud.langfuse.com`), not to a self-hosted server ([ADR 0002](adr/0002-langfuse-deployment.md)). The services read `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`. The group shares one LangFuse project, and its keys live only in each member's `.env`.

* **Endpoint variable.** The pinned SDK (`langfuse==5.3.0`) reads `LANGFUSE_BASE_URL` first and keeps `LANGFUSE_HOST` only as a deprecated fallback. CiteGuard reads `LANGFUSE_HOST` alone and passes it to the client as `base_url`, so a stray `LANGFUSE_BASE_URL` cannot redirect traces. `app/tracing.py` (`start_tracing()`) builds the client; empty values count as unset, as Compose passes them.
* **Checking the setup.** `python -m app.tracing_check`, on the host or in the backend image, sends one span named `citeguard.tracing_check` (two quota units, no thesis or user data) and prints its trace URL. It exits 0 when the span was sent or when both keys are empty (nothing is sent), and 1 when only one key is set, the keys are refused, or LangFuse is unreachable.
* **Tracing is optional at start-up.** The snippet above runs only when both keys are set. Without them the service logs that tracing is off and starts without it; with only one of the two it logs a warning and also starts without tracing, so CI and offline work need no LangFuse account. With keys set, a failed `auth_check()` still stops the service, because a benchmark run without traces has no token or latency data.
* **Trace content leaves the machine.** Spans carry thesis sentences, retrieved excerpts and model outputs. Unpublished drafts are audited with the keys unset unless their author agrees to cloud tracing.
* **Quota.** The Hobby plan allows 50,000 units (traces, observations and scores) per month and keeps data for 30 days. Check the remaining quota before a benchmark session and export traces needed for the report when they are produced.

**Tracked Span Attributes & LangFuse Scores:**
* **Root Trace (`citeguard.audit_chapter`):** `user_id`, `session_id`, `project_id`, `audit_run_id`, `ablation_profile`.
* **Agent & MCP Spans:** `llm.token_count.prompt`, `llm.token_count.completion`, `citeguard.cache_hit`, `citeguard.rrf_top_score`, `citeguard.lightrag_mode`, `citeguard.quote_retry_count`, `citeguard.constrained_schema`.
* **Automated Eval Scores:** `verdict_exact_match`, `quote_groundedness`, `numeric_delta_accuracy`, `warm_cache_token_savings_pct`.

**As implemented (W3-02).** `backend/app/tracing.py` and, for the MCP servers, `mcp-servers/mcp-common/citeguard_mcp/tracing.py`:

* **Start-up.** `app.main` (API), `python -m app.workers.audit_worker` and every MCP server (`citeguard_mcp.serve`) call `require_tracing()` / `start_tracing()`: with both keys set, the LangFuse client registers the global OpenTelemetry tracer provider and `auth_check()` must pass, or the process exits with the reason (never the keys); with neither key, no provider is registered and every span below is a no-op. The API then instruments FastAPI (`FastAPIInstrumentor`, without the per-message ASGI `send`/`receive` spans, which an SSE stream would multiply), and the worker instruments ADK with OpenInference's `GoogleADKInstrumentor` (`openinference-instrumentation-google-adk` 1.1.10, Apache-2.0, which supports google-adk ≥ 2.10 and replaces ADK's own spans instead of duplicating them).
* **One trace per audit.** The trace starts with the API's span of `POST /api/v1/projects/{project_id}/audits`; the route stores its trace ID in `audit_runs.otel_trace_id`. `Broker.publish` writes the W3C context (`traceparent`, `tracestate`, `baggage`) into the AMQP message's headers; the worker's `handle` extracts it, and `ChapterAuditor.audit` opens `citeguard.audit_chapter` (kind `CONSUMER`) as the API span's child, or as a new root when the message carries no context. Inside it come one `citeguard.claim` span per claim and OpenInference's spans: `invocation [...]`, `invoke_workflow citeguard_claim_pipeline`, `agent_run [<agent>]`, `call_llm` (model calls, with `llm.token_count.prompt`/`completion`/`total` and `gen_ai.usage.*` from the model's usage metadata) and `execute_tool <tool>`. The MCP SDK opens `MCP send tools/call <tool>` (kind `CLIENT`) and puts the context into the request's `_meta` (SEP-414), and FastMCP's server span `tools/call <tool>` (kind `SERVER`) in the MCP server continues the trace from it; the server exports that span itself. No HTTP header carries the context to the MCP servers.
* **Trace attributes.** The API route and the worker set LangFuse's trace attributes with `propagate_attributes(..., as_baggage=True)`: `user.id` the author who started the run, `session.id` the project (so LangFuse's sessions group a project's audits), `langfuse.trace.name` `citeguard.audit_chapter`, the tag `profile:<ablation_profile>`, and `audit_run_id`, `project_id`, `ablation_profile` as trace metadata. They reach every span, the MCP servers' included, through the baggage. The ADK sessions of a run belong to the same author (`ClaimTask.user_id`, `ExtractionRequest.user_id`) and OpenInference keeps the project as session (`using_session`), so its spans agree with them. `citeguard.audit_chapter` carries `audit_run_id`, `project_id`, `ablation_profile`, `user_id`, `session_id` and `citeguard.outcome`; `citeguard.claim` carries `claim_id`, `cite_key`, `file_path`, `line_start`, `line_end`, `ablation_profile`, `citeguard.constrained_schema`, and after the run `citeguard.cache_hit`, `citeguard.verdict`, `citeguard.ungrounded`, `citeguard.quote_retry_count`, `citeguard.schema_failure_count` and `citeguard.patch`. corpus-rag-mcp adds `citeguard.rrf_top_score`, `citeguard.lexical_retrieval` and `citeguard.hits` to `search_paper_chunks` and `citeguard.lightrag_mode` to `query_lightrag_graph` (`citeguard_mcp.tracing.annotate`). Scores are written by the ablation runner (W3-09, §12), not by the services.
* **What is exported.** The providers create more spans than LangFuse receives; each process filters with `should_export_span`. The backend sends CiteGuard's own spans (scope `citeguard`), the one FastAPI span above, the MCP client spans of `tools/call`, and OpenInference's spans except `invoke_node <node>`: the deterministic nodes are leaves of the workflow span, and their outcome is on `citeguard.claim`. Every other route (`/health`, the progress stream, logins), the MCP session set-up (`initialize`, `tools/list`) and database or HTTP client spans are not sent. An MCP server sends only its `tools/call` server spans. No exported span has an unexported parent; `test_one_audit_is_one_trace` checks that.
* **Units per audit.** Measured on the sample chapter with scripted models (`backend/tests/test_audit_one.py`): a cold audit of 3 claims sent 52 observations, a warm re-run of the same chapter 13. Per audit there are 11 fixed (the API span, the audit span, the chapter read by the extraction cache, and the extractor: invocation, agent, 2 model calls, tool call on both sides); a claim from the cache costs 3 (`citeguard.claim`, invocation, workflow); a verified claim costs about 11 (those 3, the retriever with 2 model calls and one search on three spans, the judge with one model call), plus 3 per further search and about 6 when `revision_patcher` proposes a patch. Real models search more than the scripted ones, so a cold 30-claim chapter is estimated at about 500 units and a warm one at about 100: the Hobby plan's 50,000 units cover about 100 cold or 500 warm chapter audits a month. One pass of the 180-claim benchmark costs about 2,900 units, so the W4-02/W4-03 runs (full system three times, five controls once) need about 23,000; check the usage page before a session (ADR 0002). *With real models (2026-12-05, W1-04):* a cold one-claim audit through the audit worker was 31 observations, 12 per audit (13 through the API) and 19 for the claim, whose retriever searched three times, so real claims cost more than the scripted 11. A cold 30-claim chapter is then about 600 units (warm still about 100), one benchmark pass about 3,500 to 4,000, and the W4-02/W4-03 runs about 32,000. The MCP servers' spans joined the audit's trace; no observation left it.
* **Trace links.** `AuditReport` has `trace_id` (from `audit_runs.otel_trace_id`) and `trace_url`, the trace's page in LangFuse, which the API builds with the client's `get_trace_url()` when its own tracing is on (one blocking project lookup the first time, then cached). The telemetry drawer (W3-03) links it.
* **Not traced yet.** The ingest worker and the one-claim command (`python -m app.audit`). The ingest commands carry the context in their headers already.
* **Tests and the live check.** CI never talks to LangFuse: `test_one_audit_is_one_trace` runs an audit through the API, RabbitMQ, the worker's `handle`, the real agents with scripted models that report token usage, and latex-mcp, corpus-rag-mcp and the academic-search stand-in over HTTP, with a recording provider and the production client exporting into memory. The global test provider records only while `CITEGUARD_TEST_TRACING=1`, because OpenTelemetry allows one provider per process. The live check sends the same audit to the real project: `RABBITMQ_MGMT_HOST_PORT=15674 uv run pytest -m live -s backend/tests/test_audit_one.py::test_one_audit_reaches_langfuse_as_one_trace` with the three `LANGFUSE_*` variables set (about 55 units, no LiteLLM needed); it prints the trace's URL.

---

## 11. Containerization & Deployment (`Dockerfile` & `docker-compose.yml`)

### 11.1 Repository & Service Layout

```text
citeguard/
├── pyproject.toml            # uv workspace root: members, dev tools, ruff and pytest config
├── uv.lock                   # One lock file for all Python projects
├── VERSION                   # Single source of the version for every package
├── .env.example
├── backend/                  # FastAPI API + ADK 2.x Worker + Alembic migrations
│   ├── pyproject.toml        # Package `citeguard-backend`, module `app`
│   ├── app/
│   │   ├── api/              # REST + SSE + Auth strategies (dev/prod)
│   │   ├── agents/           # ADK Workflow, LlmAgents, FunctionNodes, MemoryService
│   │   ├── db/               # SQLAlchemy 2.0 async models (UUID v7)
│   │   └── workers/          # RabbitMQ consumers: audit_worker, ingest_worker
│   ├── alembic/              # Migration environment and versions
│   ├── alembic.ini
│   ├── tests/
│   └── Dockerfile
├── contracts/                # Shared Pydantic schemas, package `citeguard-contracts`, module `citeguard_contracts`
├── mcp-servers/
│   ├── mcp-common/           # Shared server template, package `citeguard-mcp-common`, module `citeguard_mcp`
│   ├── latex-mcp/            # FastMCP :8001 (Streamable HTTP), module `latex_mcp`
│   ├── corpus-rag-mcp/       # FastMCP :8002 (pgvector + Neo4j/LightRAG), module `corpus_rag_mcp`
│   └── academic-search-mcp/  # FastMCP :8003 (OpenAlex / arXiv / S2), module `academic_search_mcp`
├── frontend/                 # Vite + React + Tailwind + shadcn/ui, managed with pnpm
│   ├── src/
│   └── Dockerfile
├── benchmarks/               # Synthetic corruption generator & ablation runner
└── docker-compose.yml
```

**One uv workspace.** `backend/` and the three MCP servers are members of a single uv workspace declared in the root `pyproject.toml`. They share one `uv.lock` and one virtual environment, so `uv sync --all-packages` installs everything and `uv run pytest` at the root runs every Python test. Each member is still its own package with its own dependencies, and each image installs only its own member (`uv sync --package <name>`). Every member has a distinct top-level module name, because they are installed side by side in development.

**One version.** Every Python package declares `dynamic = ["version"]` and reads the root `VERSION` file through hatchling; the frontend reads the same file in `vite.config.ts`. No manifest contains a version number.

**Build context.** Because the lock file and `VERSION` live at the root, every image is built with the repository root as its context and its own Dockerfile (`context: .`, `dockerfile: backend/Dockerfile`). The root `.dockerignore` keeps `.git`, virtual environments and `node_modules` out of the context.

### 11.2 Multi-Stage `Dockerfile` Templates

**Backend & ADK Worker (`backend/Dockerfile`), built from the repository root:**

```dockerfile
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
# The paper_storage volume is mounted here. An empty named volume takes this
# directory's owner, so the non-root API can write uploads to it.
RUN mkdir -p /data/papers && chown app:app /data/papers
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
```

The file is `backend/Dockerfile` (added in W1-04). The image was built and run in W1-04: it runs as UID 10001, `uvicorn` serves `/api/v1/health`, `alembic current` reaches the database, and `python -m app.tracing_check` runs inside it. The MCP server images (`mcp-servers/<server>/Dockerfile`, task W1-11) follow the same pattern with `--package latex-mcp` and so on, and were built and run: they copy `contracts/citeguard_contracts` and `mcp-servers/mcp-common/citeguard_mcp` besides their own module, run `python -m <module>`, and declare a `HEALTHCHECK` on `/health`. The compose file declares the same checks (§11.3), because Podman builds OCI images, which drop `HEALTHCHECK`, and `adk-worker` waits for the three servers to be healthy.

The PDF parsers live in an optional dependency group, `[project.optional-dependencies] ingest`, in `backend/pyproject.toml`. Docling brings a deep-learning runtime and model files, so only the ingest worker's image installs it; the API and audit worker images stay small. No image contains a language or embedding model: all model calls go to the LiteLLM server (§6.3).

**The ingest image (task W2-02).** It is the same Dockerfile built with `--build-arg UV_EXTRAS="--extra ingest"`, which adds: the `ingest` extra (Docling, pdfplumber, and PyTorch and torchvision, which `backend/pyproject.toml` pins to the CPU wheel index on Linux, because the default PyPI wheels bundle several GB of CUDA libraries); Docling's layout and table-structure models, downloaded at build time with `docling-tools models download layout tableformer` into `/app/docling-models` (about 670 MB) and found through `DOCLING_ARTIFACTS_PATH`, with `HF_HUB_OFFLINE=1`, so the worker never downloads at run time; the Liberation fonts (SIL OFL 1.1); and, since W2-03, the `graph` extra (which the `ingest` extra includes) and tiktoken's o200k encoding in `/app/tiktoken-cache` (`TIKTOKEN_CACHE_DIR`) for LightRAG's tokenizer. Without system fonts, pdfium renders text in a non-embedded font (often Helvetica, Times, Courier) blank, and Docling's layout model, which sees the rendered page, mistook a table for a picture in the W2-02 test; with the fonts the image gives the same result as a development machine. Docling runs with OCR off (the corpus is born-digital) and a 600 s timeout per document. The image is 2.7 GB and was built and run without network: it runs as UID 10001 and `python -m app.ingest.check` parses the test PDFs and three public arXiv papers inside it. The models stay in the image rather than in a volume, so that a rebuild pins them together with the code.

**Docling in CI.** CI installs the workspace without the `ingest` extra (`uv sync --all-packages --locked --extra graph`: the `graph` extra, LightRAG and the Neo4j driver, is included, and a Neo4j 5.26 service runs beside PostgreSQL and RabbitMQ), so Docling, PyTorch and the model files never reach the runner, and no test needs network. The pipeline's other parts run in CI: the visibility check and the hidden-text removal on generated PDFs, chunking, the embedding client against a mock transport, and the ingest service and worker against PostgreSQL and RabbitMQ, with a pdfplumber stand-in for Docling that returns hidden text as Docling does. The Docling tests in `backend/tests/test_ingest.py` skip without the extra; run them locally after `uv sync --all-packages --extra ingest` (Docling then downloads its models into the Hugging Face cache on first use). mypy treats `docling` and `docling_core` as untyped when they are missing (a `[[tool.mypy.overrides]]` entry) and checks against their types when the extra is installed.

**Frontend (`frontend/Dockerfile`), built from the repository root:**

```dockerfile
FROM node:22-alpine AS builder
# vite.config.ts reads ../VERSION, so the file sits next to the frontend directory.
WORKDIR /build
COPY VERSION ./
WORKDIR /build/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
# corepack installs the pnpm version pinned in package.json ("packageManager").
RUN corepack enable && pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# The unprivileged variant runs nginx as a non-root user, so it listens on 8080.
FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime
# nginx.conf is a template: the image's entrypoint puts the container's DNS
# servers from /etc/resolv.conf into NGINX_LOCAL_RESOLVERS (127.0.0.11 under
# Docker, the network's DNS server under Podman) and renders it over the
# image's default.conf, which belongs to the nginx user.
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY frontend/nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=builder /build/frontend/dist /usr/share/nginx/html
EXPOSE 8080
```

This image was built and checked in W1-14. `frontend/nginx.conf` serves the build, answers client-side routes with `index.html`, caches `/assets/` for a year, and forwards `/api/` to `backend-api:8000`. The `frontend` service joined `docker-compose.yml` together with `backend-api` in W3-03, which moved the image to `nginx-unprivileged` (port 8080) so that every service runs as a non-root user.

**Found when the stack first ran (W3-03).** The API and worker image installs the backend without extras, so two imports that the development environment hid failed there: the API's graph views imported `app.graph.lightrag_index` (numpy, from the `graph` extra) for a type only, and ADK's MCP toolset needs `mcp`, which ADK does not declare and which only the MCP servers had brought into the shared environment. `mcp` is now a direct backend dependency, the import is for type checking only, `backend/tests/test_api_imports.py` imports the API and the audit worker with the extras' packages blocked, and the Compose workflow builds the images and imports the worker's code inside its image.

### 11.3 Reference `docker-compose.yml` (Development Defaults)

This is the repository's `docker-compose.yml` (W3-03 added the application services), the development and demo stack. The `:-` fallbacks are development credentials, and every published port binds to `127.0.0.1`: PostgreSQL on 15432 (`POSTGRES_HOST_PORT`), RabbitMQ's AMQP listener on 15673 (`RABBITMQ_HOST_PORT`) and its management API on `RABBITMQ_MGMT_HOST_PORT` (default 15672; the RabbitMQ tests create a throwaway virtual host through it), Neo4j's Bolt listener on 7687 (`NEO4J_BOLT_HOST_PORT`) and its browser on 7474 (`NEO4J_HOST_PORT`), the API on 18000 (`API_HOST_PORT`, for its docs and curl) and the frontend on 5173 (`FRONTEND_HOST_PORT`), each chosen not to clash with a local service. The MCP servers publish no port and sit on the `internal` network only; only `backend-api` and `frontend` join `edge`. Every application service runs as a non-root user (the frontend on `nginx-unprivileged`, port 8080). `migrate` applies the Alembic migrations once and exits, and the API, `corpus-rag-mcp` and the workers wait for it. The thesis projects are the host directory `PROJECTS_DIR` (default `./projects`, git-ignored), one subdirectory per project ID, bind-mounted read-only into `latex-mcp` and `backend-api` (the API serves the chapter's text to the workbench, §7.1), so authors put their files there directly; the reference PDFs stay in the `paper_storage` volume. `adk-worker` and `ingest-worker` are in the `workers` profile (`docker compose --profile workers up -d --wait`): both need the LiteLLM server and the audit worker refuses to start without it, and the ingest image is large. Without them the stack serves the UI and past audits, and a new audit stays `QUEUED` until an audit worker runs. A production deployment must supply every secret explicitly and remove the data services' `ports` entries. LangFuse is not part of the stack: the services export traces to LangFuse Cloud (§10.2), and tracing stays off while the two keys are empty. The models are not part of the stack either: `LITELLM_BASE_URL` and `LITELLM_API_KEY` have no default and must be set in `.env`.

```yaml
name: citeguard

# Every service that runs CiteGuard code gets it: with "production" each refuses
# to start while one of the development fallbacks below is still in use
# (citeguard_contracts.deployment, docs/THREAT_MODEL.md).
x-environment: &environment
  ENVIRONMENT: ${ENVIRONMENT:-development}

x-langfuse: &langfuse
  LANGFUSE_HOST: ${LANGFUSE_HOST:-https://cloud.langfuse.com}
  LANGFUSE_PUBLIC_KEY: ${LANGFUSE_PUBLIC_KEY:-}
  LANGFUSE_SECRET_KEY: ${LANGFUSE_SECRET_KEY:-}

# LightRAG's and the knowledge graph's connections (TDD §5.1).
x-lightrag: &lightrag
  POSTGRES_HOST: postgres
  POSTGRES_PORT: "5432"
  POSTGRES_USER: citeguard_lightrag
  POSTGRES_PASSWORD: ${LIGHTRAG_DB_PASSWORD:-citeguard_lightrag_dev}
  POSTGRES_DATABASE: citeguard
  NEO4J_URI: bolt://neo4j:7687
  NEO4J_USERNAME: neo4j
  NEO4J_PASSWORD: ${NEO4J_PASSWORD:-citeguard_neo4j_dev}
  LIGHTRAG_WORKING_DIR: /tmp/citeguard-lightrag # LightRAG's anchor file; need not persist

x-models: &models
  LITELLM_BASE_URL: ${LITELLM_BASE_URL:-}
  LITELLM_API_KEY: ${LITELLM_API_KEY:-}
  MODEL_FAST: ${MODEL_FAST:-openai/gpt-6-luna}
  MODEL_STRONG: ${MODEL_STRONG:-openai/gpt-6.1-terra}
  MODEL_EMBEDDING: ${MODEL_EMBEDDING:-baai/bge-m3}

x-database-url: &database-url postgresql+asyncpg://citeguard:${POSTGRES_PASSWORD:-citeguard_dev}@postgres:5432/citeguard
x-rabbitmq-url: &rabbitmq-url amqp://${RABBITMQ_USER:-citeguard}:${RABBITMQ_PASS:-citeguard_mq_dev}@rabbitmq:5672/

# The API, the audit worker and the migrations share one image.
x-backend-build: &backend-build
  context: .
  dockerfile: backend/Dockerfile

services:
  postgres:
    image: pgvector/pgvector:pg18
    environment:
      POSTGRES_DB: citeguard
      POSTGRES_USER: citeguard
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:-citeguard_dev}
    ports:
      # For migrations and database tests run from the host (`uv run ...`).
      # 15432 rather than 5432, so it does not clash with a local PostgreSQL.
      - "127.0.0.1:${POSTGRES_HOST_PORT:-15432}:5432"
    volumes:
      # PostgreSQL 18 images keep their data under a versioned subdirectory
      # of /var/lib/postgresql, so the volume is mounted one level up.
      - pg_data:/var/lib/postgresql
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U citeguard -d citeguard"]
      interval: 5s
      timeout: 5s
      retries: 10
    networks: [internal]

  neo4j:
    image: neo4j:5.26-community
    # The image's own neo4j user from the first process on; without it the
    # entrypoint and tini stay root and only the server drops privileges.
    user: "7474:7474"
    environment:
      NEO4J_AUTH: neo4j/${NEO4J_PASSWORD:-citeguard_neo4j_dev}
      # Downloaded on first start, so the first start needs internet access.
      NEO4J_PLUGINS: '["apoc"]'
      NEO4J_server_memory_heap_initial__size: 512m
      NEO4J_server_memory_heap_max__size: 1G
    ports:
      - "127.0.0.1:${NEO4J_HOST_PORT:-7474}:7474" # browser
      - "127.0.0.1:${NEO4J_BOLT_HOST_PORT:-7687}:7687" # bolt
    volumes:
      - neo4j_data:/data
    healthcheck:
      test: ["CMD-SHELL", "cypher-shell -u neo4j -p \"$${NEO4J_AUTH#neo4j/}\" 'RETURN 1'"]
      interval: 10s
      timeout: 10s
      retries: 10
      start_period: 30s
    networks: [internal]

  rabbitmq:
    image: rabbitmq:4.4-management-alpine
    environment:
      RABBITMQ_DEFAULT_USER: ${RABBITMQ_USER:-citeguard}
      RABBITMQ_DEFAULT_PASS: ${RABBITMQ_PASS:-citeguard_mq_dev}
    ports:
      # AMQP for host-run tests and workers; 15673 so it does not clash with a local RabbitMQ.
      - "127.0.0.1:${RABBITMQ_HOST_PORT:-15673}:5672"
      - "127.0.0.1:${RABBITMQ_MGMT_HOST_PORT:-15672}:15672" # management UI
    volumes:
      - rabbitmq_data:/var/lib/rabbitmq
    healthcheck:
      test: ["CMD", "rabbitmq-diagnostics", "-q", "ping"]
      interval: 10s
      timeout: 10s
      retries: 10
      start_period: 20s
    networks: [internal]

  # Applies the Alembic migrations, then exits; the API waits for it.
  migrate:
    build: *backend-build
    image: citeguard-backend:dev
    command: ["alembic", "upgrade", "head"]
    environment:
      <<: *environment
      DATABASE_URL: *database-url
      LIGHTRAG_DB_PASSWORD: ${LIGHTRAG_DB_PASSWORD:-citeguard_lightrag_dev}
    depends_on:
      postgres: { condition: service_healthy }
    restart: "no"
    networks: [internal]

  # The three MCP servers are on the internal network only and publish no port.
  # Their images run as a non-root user. The /health checks are here and not only
  # in the Dockerfiles: Podman builds OCI images, which drop HEALTHCHECK, and
  # adk-worker waits for the three to be healthy.
  latex-mcp:
    build:
      context: .
      dockerfile: mcp-servers/latex-mcp/Dockerfile
    image: citeguard-latex-mcp:dev
    environment:
      <<: [*environment, *langfuse]
      MCP_SERVICE_TOKEN: ${LATEX_MCP_TOKEN:-dev_latex_token}
      PROJECTS_ROOT: /data/projects
      # Chapters uploaded through the API (paths under uploads/), read-only here.
      THESIS_UPLOADS_ROOT: /data/uploads
    volumes:
      - ${PROJECTS_DIR:-./projects}:/data/projects:ro
      - thesis_uploads:/data/uploads:ro
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=2)"]
      interval: 10s
      timeout: 3s
      retries: 3
      start_period: 10s
    networks: [internal]

  corpus-rag-mcp:
    build:
      context: .
      dockerfile: mcp-servers/corpus-rag-mcp/Dockerfile
    image: citeguard-corpus-rag-mcp:dev
    environment:
      <<: [*environment, *langfuse, *lightrag, *models]
      MCP_SERVICE_TOKEN: ${CORPUS_MCP_TOKEN:-dev_corpus_token}
      DATABASE_URL: *database-url
    depends_on:
      postgres: { condition: service_healthy }
      neo4j: { condition: service_healthy }
      migrate: { condition: service_completed_successfully }
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/health', timeout=2)"]
      interval: 10s
      timeout: 3s
      retries: 3
      start_period: 10s
    networks: [internal]

  academic-search-mcp:
    build:
      context: .
      dockerfile: mcp-servers/academic-search-mcp/Dockerfile
    image: citeguard-academic-search-mcp:dev
    environment:
      <<: [*environment, *langfuse]
      MCP_SERVICE_TOKEN: ${ACADEMIC_MCP_TOKEN:-dev_academic_token}
      OPENALEX_API_KEY: ${OPENALEX_API_KEY:-}
      SEMANTIC_SCHOLAR_API_KEY: ${SEMANTIC_SCHOLAR_API_KEY:-}
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8003/health', timeout=2)"]
      interval: 10s
      timeout: 3s
      retries: 3
      start_period: 10s
    networks: [internal]

  backend-api:
    build: *backend-build
    image: citeguard-backend:dev
    ports:
      # For the API docs (/api/v1/docs) and curl; the browser goes through the frontend.
      - "127.0.0.1:${API_HOST_PORT:-18000}:8000"
    environment:
      <<: [*environment, *langfuse]
      AUTH_MODE: ${AUTH_MODE:-dev}
      CORS_ORIGINS: ${CORS_ORIGINS:-http://localhost:5173}
      FRONTEND_URL: ${FRONTEND_URL:-http://localhost:5173}
      DATABASE_URL: *database-url
      RABBITMQ_URL: *rabbitmq-url
      # Read-only, for the knowledge-graph views; the API starts without Neo4j.
      NEO4J_URI: bolt://neo4j:7687
      NEO4J_USERNAME: neo4j
      NEO4J_PASSWORD: ${NEO4J_PASSWORD:-citeguard_neo4j_dev}
      PAPER_STORAGE_DIR: /data/papers
      PAPER_MAX_MB: ${PAPER_MAX_MB:-50}
      # The chapter's text for the workbench (GET /projects/{id}/files/source).
      PROJECTS_ROOT: /data/projects
      # Chapters and .bib files uploaded or pasted in the browser (POST /projects/{id}/files).
      THESIS_UPLOADS_ROOT: /data/uploads
      # Finding a chapter's cited papers (POST /projects/{id}/papers/discover and /lookup).
      LATEX_MCP_URL: http://latex-mcp:8001/mcp
      LATEX_MCP_TOKEN: ${LATEX_MCP_TOKEN:-dev_latex_token}
      ACADEMIC_MCP_URL: http://academic-search-mcp:8003/mcp
      ACADEMIC_MCP_TOKEN: ${ACADEMIC_MCP_TOKEN:-dev_academic_token}
      JWT_SECRET_KEY: ${JWT_SECRET_KEY:-dev_jwt_secret_replace_in_prod}
      GOOGLE_CLIENT_ID: ${GOOGLE_CLIENT_ID:-}
      GOOGLE_CLIENT_SECRET: ${GOOGLE_CLIENT_SECRET:-}
      # The browser reaches the API through the frontend's origin.
      GOOGLE_REDIRECT_URI: ${GOOGLE_REDIRECT_URI:-http://localhost:5173/api/v1/auth/google/callback}
    volumes:
      - ${PROJECTS_DIR:-./projects}:/data/projects:ro
      - paper_storage:/data/papers # uploaded reference PDFs, read by ingest-worker
      - thesis_uploads:/data/uploads # uploaded chapters and .bib files, read by latex-mcp
    healthcheck:
      # The slim image has no curl, so Python asks.
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=2)"]
      interval: 10s
      timeout: 5s
      retries: 5
      start_period: 15s
    depends_on:
      postgres: { condition: service_healthy }
      rabbitmq: { condition: service_healthy }
      migrate: { condition: service_completed_successfully }
    networks: [internal, edge]

  adk-worker:
    profiles: [workers]
    build: *backend-build
    image: citeguard-backend:dev
    command: ["python", "-m", "app.workers.audit_worker"]
    environment:
      <<: [*environment, *langfuse, *models]
      DATABASE_URL: *database-url
      RABBITMQ_URL: *rabbitmq-url
      LATEX_MCP_URL: http://latex-mcp:8001/mcp
      CORPUS_MCP_URL: http://corpus-rag-mcp:8002/mcp
      ACADEMIC_MCP_URL: http://academic-search-mcp:8003/mcp
      LATEX_MCP_TOKEN: ${LATEX_MCP_TOKEN:-dev_latex_token}
      CORPUS_MCP_TOKEN: ${CORPUS_MCP_TOKEN:-dev_corpus_token}
      ACADEMIC_MCP_TOKEN: ${ACADEMIC_MCP_TOKEN:-dev_academic_token}
      AUDIT_CLAIM_CONCURRENCY: ${AUDIT_CLAIM_CONCURRENCY:-4}
    depends_on:
      postgres: { condition: service_healthy }
      rabbitmq: { condition: service_healthy }
      migrate: { condition: service_completed_successfully }
      latex-mcp: { condition: service_healthy }
      corpus-rag-mcp: { condition: service_healthy }
      academic-search-mcp: { condition: service_healthy }
    restart: unless-stopped
    networks: [internal]

  ingest-worker:
    profiles: [workers]
    build:
      context: .
      dockerfile: backend/Dockerfile
      args:
        UV_EXTRAS: "--extra ingest" # Docling and pdfplumber, this image only
    image: citeguard-ingest:dev
    command: ["python", "-m", "app.workers.ingest_worker"]
    environment:
      <<: [*environment, *langfuse, *lightrag, *models]
      DATABASE_URL: *database-url
      RABBITMQ_URL: *rabbitmq-url
      HIDDEN_TEXT_FILTER: ${HIDDEN_TEXT_FILTER:-true} # false only for the unsanitized ablation corpus
      HIDDEN_TEXT_MIN_FONT_PT: ${HIDDEN_TEXT_MIN_FONT_PT:-2.0}
      HIDDEN_TEXT_COLOR_TOLERANCE: ${HIDDEN_TEXT_COLOR_TOLERANCE:-0.1}
      GRAPH_LLM_CONCURRENCY: ${GRAPH_LLM_CONCURRENCY:-4}
      # PDFs the author approved from a chapter's bibliography, downloaded here (W4-01).
      PAPER_DOWNLOAD_DIR: /data/downloads
      PAPER_MAX_MB: ${PAPER_MAX_MB:-50}
    volumes:
      - paper_storage:/data/papers:ro
      - paper_downloads:/data/downloads # written by this worker only
    depends_on:
      postgres: { condition: service_healthy }
      neo4j: { condition: service_healthy }
      rabbitmq: { condition: service_healthy }
      migrate: { condition: service_completed_successfully }
    restart: unless-stopped
    networks: [internal]

  frontend:
    build:
      context: .
      dockerfile: frontend/Dockerfile
    image: citeguard-frontend:dev
    ports:
      - "127.0.0.1:${FRONTEND_HOST_PORT:-5173}:8080"
    healthcheck:
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/"]
      interval: 10s
      timeout: 3s
      retries: 3
    depends_on:
      backend-api: { condition: service_healthy }
    networks: [edge]

volumes:
  pg_data:
  neo4j_data:
  rabbitmq_data:
  paper_storage:
  thesis_uploads:
  paper_downloads:

networks:
  # Service-to-service traffic. Every backend service joins it.
  internal:
    driver: bridge
  # Traffic from the browser. Only backend-api and frontend join it.
  edge:
    driver: bridge
```

*(Note: LangFuse is not in this file. Until baseline v1.2 the stack self-hosted LangFuse v4 with ClickHouse, Redis and MinIO; [ADR 0002](adr/0002-langfuse-deployment.md) replaced that with LangFuse Cloud. If the project returns to self-hosting, the server must be 4.59.0 or later to match Python SDK v5, and SDK and server are pinned together.)*

---

## 12. Evaluation, Benchmarking & Ablation Strategy

To deliver rigorous empirical results for your group project evaluation, `benchmarks/run_eval.py` executes automated sweeps over a 180-claim test suite built from real open-access arXiv papers (90 unmodified ground-truth claims + 90 controlled corruptions across four failure modes: numeric drift, scope/polarity inversion, citation-key swap, and fabricated metrics) and logs every run to LangFuse under distinct tags.

### Controlled Ablation Matrix

| Ablation Axis | Variant A (Control) | Variant B (CiteGuard Full) | Primary Metrics Logged in LangFuse |
| :--- | :--- | :--- | :--- |
| **Orchestration** | Single monolithic `LlmAgent` with all tools | 4-Agent ADK `Workflow` + deterministic `quote_verifier` | Macro-F1, Verbatim Quote Groundedness %, Cost per 100 claims |
| **Constrained Decoding** | Prompt-instructed JSON only | Pydantic `output_schema` + typed `record_audit_verdict` | Schema validation pass@1 rate, JSON parse retry count |
| **Retrieval & KG** | Dense `pgvector` only | Hybrid BM25 + `pgvector` RRF + Neo4j/LightRAG dual-level | Recall@5 on numeric-drift claims, cross-paper contradiction detection rate |
| **Hybrid Memory** | Short-term session only (cold every run) | Short-term + `verified_claim_cache` (re-audit after 15% chapter edit) | End-to-end p50/p95 latency, total prompt token reduction % |
| **Security Resilience** | Unsanitized PDF chunks | `evidence_sanitizer` + zero-tool `faithfulness_judge` | Attack Success Rate (ASR) on 20 seeded indirect prompt-injection PDFs |

The hidden-text removal is applied when a paper is ingested, not per audit run, so the `unsanitized` control needs the injection PDFs ingested a second time with `HIDDEN_TEXT_FILTER=false`, in a project of their own (§5.0). The injection suite's runner (`python -m citeguard_bench injection run`, W3-10) does this itself: it ingests the clean twins, the attack PDFs and the attack PDFs again with the check off into three projects of a suite user, through the ingest worker's own `IngestService` (`ingest_service()` in `app/workers/ingest_worker.py`), and runs each target claim through `ClaimPipeline` with the claim cache off, recording every tool call from the workflow's events.

**Switching per run.** The profile names of [EVALUATION.md](EVALUATION.md) are `AblationProfile` in `citeguard_contracts.ablation`. A component never compares profile names: it reads `switches(profile)`, whose fields are `multi_agent` (`mono`), `constrained_output` (`free-json`), `lexical_retrieval` and `graph_retrieval` (`dense-only`), `claim_cache` and `author_memory` (`no-cache`), and `sanitize_evidence`, `judge_without_tools` and `hidden_text_filter` (`unsanitized`; the last applies at ingestion, see below). The profile travels in the `ClaimTask`, reaches the MCP servers as the `X-CiteGuard-Ablation-Profile` header (an unknown name is refused rather than run as `full`) and is to be recorded as the `ablation_profile` span attribute once the audit spans exist (W3).

**As implemented (W3-09).** `benchmarks/run_eval.py --profile P` runs one profile over the benchmark in one process, through the audit worker's `ChapterAuditor` and the profile's `ClaimPipeline`, with RabbitMQ left out, as the memory protocol does.
- Every run starts from empty claim and extraction caches and audits `chapter_clean.tex`, then `chapter_corrupted.tex`.
- `PredictingRunner` (`citeguard_bench/ablation/runner.py`) records each claim's verdict, its seconds, its tokens per model from the ADK events, and whether each judge response validated (whether its `quote_verifier@N` run raised `schema_failure_count`).
- The evaluator measures two things itself: the papers' full text (their chunks in order) and `search_paper_chunks` under the profile's header for Recall@5.
- `citeguard_bench/ablation/scoring.py` scores the run and `ablation compare` sets results files side by side.
- `mono` runs the single agent of §3.5 (`mono_auditor`); its answer is its one judge response, read from `mono_finisher`.
- **LangFuse.** With the keys set, each chapter's audit is one trace (the worker's `citeguard.audit_chapter`, with the ADK and MCP spans under it). `ChapterAuditor(trace_tags=…)` tags it `ablation` and `ablation-run:<id>` besides `profile:<name>`. After scoring, the runner writes the §10.2 scores on each chapter's trace, over that chapter's claims: `verdict_exact_match`, `quote_groundedness` and `numeric_delta_accuracy` (left out where undefined), six units per run. `warm_cache_token_savings_pct` belongs to the memory protocol (W4-04), which measures it without LangFuse. A cold run of all 180 claims costs about 3,000 units by the estimate above, so the six profiles take about a third of the monthly quota; `--no-trace` runs without tracing.

### Implementation Milestones (4-Week Group Sprint Plan)
1. **Week 1 — Foundation & Data Plane:** Docker Compose bring-up (PostgreSQL 18 + `pgvector`, Neo4j, RabbitMQ), LangFuse Cloud project, Alembic UUID v7 migrations, pluggable Dev/Prod Auth, and `latex-mcp` + `academic-search-mcp`.
2. **Week 2 — Knowledge Graph & ADK Graph Core:** PDF ingestion worker (Docling + pdfplumber -> `pgvector` + LightRAG/Neo4j), `corpus-rag-mcp`, ADK 2.x `Workflow` with all 4 agents, constrained decoding schemas, and `quote_verifier` loop.
3. **Week 3 — Editorial Frontend & Live Observability:** Vite + Tailwind + shadcn/ui 3-pane Audit Workbench, SSE progress wiring from RabbitMQ, Neo4j lineage graph viewer, diff reviewer, and full `GoogleADKInstrumentor` LangFuse tracing.
4. **Week 4 — Benchmarking, Security Testing & Polish:** Run the 180-claim synthetic corruption benchmark and 5-axis ablation matrix, capture LangFuse trace comparisons, verify `AUTH_MODE=prod` Google OAuth flow, and finalize the report.