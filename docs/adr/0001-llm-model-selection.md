# 0001. Language and embedding model selection

| | |
| :--- | :--- |
| **Status** | Accepted |
| **Date** | 2026-11-29 (proposed 2026-11-27) |
| **Deciders** | The project group |
| **Plan item** | P-01 |

## Context

Until baseline v1.4 the TDD assigned `gemini-2.5-flash` to `claim_extractor` and `evidence_retriever`, `gemini-2.5-pro` to `faithfulness_judge` and `revision_patcher`, and `gemini-embedding-001` at 768 dimensions to all vectors.

Whether the two Gemini 2.5 models could be relied on was unclear. A check on 2026-11-27 found contradictory information: some copies of Google's deprecations page list both with a shutdown date of 16 October 2026, others show no shutdown date, and forum posts report "no longer available" errors on new projects.

Constraints from the rest of the design:

- **Reproducibility.** The evaluation protocol compares runs across profiles and repetitions. A model that changes behind an alias during week 4 invalidates the comparison.
- **Features.** The judge needs constrained decoding with a JSON schema. The extractor, retriever and patcher need function calling for MCP tools. Google ADK must support the model.
- **Two cost tiers.** High-volume extraction and retrieval run on a cheap model; the judge and patcher run on a stronger one.
- **Embeddings are expensive to change.** All vector columns and the LightRAG index depend on one embedding model. Changing it means re-embedding the corpus.

One group member operates a LiteLLM server (a gateway that exposes many models behind one OpenAI-compatible API). All four members can reach it.

## Options

### A. Keep Gemini 2.5 as written in the TDD

- No document changes.
- May not be callable from a new key, and may be retired during the project.

### B. Use the current Gemini generation

- Native to Google ADK, with no adapter in between.
- The strong-tier replacement may only exist as a preview model.

### C. OpenAI's API directly, and an embedding model inside our containers

- No dependency on a server the group runs.
- Every member needs the OpenAI key. A local embedding model puts PyTorch and, for bge-m3, about 2 GB of weights into each of the three services that embed text.

### D. All three models through the group's LiteLLM server

- One endpoint and one kind of key for the language models and the embeddings. No provider key, no embedding library and no model weights in the project's containers.
- Swapping a model or its provider is a change on the server, with no change to the project.
- The server becomes a single point of failure, and its configuration can change results without any change in the repository.

## Decision

The group chose option D. The proposal had recommended the current Gemini generation (option B). Earlier on the same day the group had settled on option C, first with `all-MiniLM-L12-v2` and then with `bge-m3` as the embedding model; D replaced it before anything was built.

| Tier | Variable | Model, as named on the server | Used by |
| :--- | :--- | :--- | :--- |
| Fast | `MODEL_FAST` | `openai/gpt-6-luna` | `claim_extractor`, `evidence_retriever`, LightRAG entity extraction and query keywords |
| Strong | `MODEL_STRONG` | `openai/gpt-6.1-terra` | `faithfulness_judge`, `revision_patcher` |
| Embedding | `MODEL_EMBEDDING` | `baai/bge-m3`, 1024 dimensions, dense vectors only | `paper_chunks`, `author_memories`, LightRAG vectors, query embeddings |

1. **Every model call goes to the LiteLLM server.** The services read `LITELLM_BASE_URL` and `LITELLM_API_KEY`. No provider key is stored in the project.
2. **Code refers to tiers, not model names.** The three `MODEL_*` variables hold the names exactly as the server exposes them. The code adds whatever routing prefix the LiteLLM client needs to address a LiteLLM server.
3. **ADK uses the models through its `LiteLlm` wrapper**, from `google.adk.models.lite_llm` (the `extensions` extra of `google-adk`), pointed at the server. LightRAG's completion and embedding functions and the chunk embedder call the same server through its OpenAI-compatible API.
4. **Vector columns become `vector(1024)`**, replacing `vector(768)`. This is within the 2,000-dimension limit of pgvector's HNSW index.
5. **Only the dense vector of bge-m3 is used.** Lexical matching stays with PostgreSQL `tsvector` and BM25 as designed, so the `dense-only` ablation keeps its meaning.
6. **Each member gets an own key on the server**, with a budget, so usage can be attributed and one runaway script cannot spend everything.
7. **The server is configured for measurement, for the project's keys:**
   - response caching is off, because a cached answer returns with no latency and no tokens and would falsify the latency, cost and cache-ablation results;
   - fallbacks to other models are off, so a failed call fails visibly instead of being answered by a different model;
   - each of the three names maps to one pinned upstream model version;
   - the server does not send the project's prompts to another tracing or logging destination.
8. **The server configuration is frozen with the benchmark** (task W2-14). From then until the last reported run, the mapping of the three names is not changed. The mapping (upstream provider, model version, and for the embedding model the serving stack) and the reasoning-effort setting of each tier are written into every results file.
9. **Options A, B and C are not adopted.** C remains the fallback if the server becomes unavailable: because the application only knows a base URL, a key and three names, it can be pointed at another OpenAI-compatible endpoint by configuration. Results from different endpoints are not mixed in one comparison.

## Consequences

- **The project's images stay small.** The `embed` dependency extra planned earlier is dropped. Only the ingest worker carries heavy libraries, for PDF parsing.
- **Multilingual, long-input embeddings.** bge-m3 covers more than 100 languages and accepts up to 8,192 tokens, so German thesis text and German-to-English matching are possible, and chunk size is chosen for retrieval quality. The PostgreSQL full-text side is separate: `tsvector` uses one language configuration, which must still be chosen for the text at hand.
- **Single point of failure.** If the server is down, nothing in CiteGuard that needs a model works, including ingestion. It is operated by one member, so a second member should be able to restart it or switch the group to the fallback.
- **Part of the experimental setup lives outside the repository.** A change on the server can change results. Points 7 and 8 exist for this reason, and the report must describe the server configuration.
- **Two translation steps.** A call passes through the LiteLLM client inside ADK and then through the server before it reaches the provider. Tool calling and schema-constrained output must be proven through the whole path early (task W2-10). The ADK adapter does convert an `output_schema` into an OpenAI `json_schema` response format, which was confirmed in the source of google-adk 2.15.1.
- **Schema limits may not be enforced by the model.** Strict structured output supports only a subset of JSON Schema, so limits such as `max_length` may be dropped on the way. They are still enforced, because the Pydantic validator runs after decoding (TDD §3.3), but a violation then shows up as a validation failure and a retry.
- **Latency includes the server hop**, and for embeddings the speed of whatever hosts bge-m3 behind the server. This is the same for every run, so comparisons hold, but absolute latencies describe this setup.
- **Thesis text and paper excerpts pass through the server and on to the upstream providers.**
- **Cost depends on the upstream providers** and is read from the server's spend tracking, alongside the token counts in the traces.
- If a model is retired between the benchmark runs and the report, the results stand but cannot be reproduced by readers. The report states the run dates.

## Still to check

The proposal listed checks before accepting. The group decided without them, so they are now part of the tasks named:

- [ ] Confirm the three model names on the server, and record which upstream provider and model version each maps to (P-04).
- [ ] Apply the server settings in point 7 and issue one key per member (P-04).
- [x] Find out which LiteLLM client prefix addresses the server, and how `LiteLlm` in ADK takes the base URL and key (W1-01). Read from the source of google-adk 2.15.1, not yet tried against the server: the prefix is `litellm_proxy/`, placed before the name on the server (`litellm_proxy/openai/gpt-6-luna`). `LiteLlm(model, **kwargs)` passes extra arguments to LiteLLM, so `api_base` and `api_key` can be given explicitly. If they are not, ADK falls back to the environment variables `LITELLM_PROXY_API_BASE` and `LITELLM_PROXY_API_KEY`. The project passes its own `LITELLM_BASE_URL` and `LITELLM_API_KEY` explicitly.
- [ ] One embedding call returns 1,024 dimensions, and the same text embedded twice returns the same vector (W2-02).
- [ ] Fast tier: one function-calling round trip through ADK, `LiteLlm` and the server with an MCP tool (W2-07).
- [ ] Strong tier: one response constrained to `ClaimVerificationVerdict` through the same path. Record whether strict mode is used and which field limits reach the model (W2-08).
- [ ] An agent that has both tools and an `output_schema` works on these models (W2-08, W2-10).
- [ ] Fix the reasoning-effort setting per tier and check which sampling parameters the models accept (W2-08).
- [ ] Measure tokens, cost and embedding latency for one audited claim, and check the keys' rate limits against the planned concurrency (W2-10).
- [ ] Choose the chunk size and the `tsvector` language configuration for the corpus (W2-02).
- [ ] Name a second member who can operate the server (P-04).

## Changes made on acceptance

- TDD raised to baseline v1.5: model tier column in §3.2, the LightRAG snippet in §5.1, `vector(1024)` and the model paragraphs in §6.3, and `LITELLM_BASE_URL`, `LITELLM_API_KEY` and the three `MODEL_*` variables in §11.3 in place of `GOOGLE_API_KEY`.
- README, `AGENTS.md` and the implementation plan (assumptions, P-01, P-04, risks) updated to match.
- Changelog entry added.

## Sources

- [OpenAI API models](https://developers.openai.com/api/docs/models)
- [Introducing GPT-6.1 Terra](https://openai.com/index/introducing-gpt-6-1-terra/)
- [Introducing GPT-6 Sol and Luna](https://openai.com/index/introducing-gpt-6-sol-and-luna/)
- [BAAI/bge-m3 on Hugging Face](https://huggingface.co/BAAI/bge-m3)
- [BGE-M3 documentation](https://bge-model.com/bge/bge_m3.html)
- [Gemini API deprecations](https://ai.google.dev/gemini-api/docs/deprecations)
