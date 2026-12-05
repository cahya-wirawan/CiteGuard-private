# Demo script

A walkthrough of CiteGuard in about ten minutes, for the final presentation or for a new group member. It uses the development set ([`benchmarks/dev/`](../benchmarks/dev/README.md)): the Related Works section of *Deferred Commitment Decoding for Diffusion Language Models* (arXiv:2601.02076v2, CC BY 4.0), with seven planted mistakes, and the 18 open-access papers it cites. The benchmark is never used for a demo.

The demo runs real models, so it needs the LiteLLM server and costs tokens. The preparation ingests 18 papers, and one audit of the chapter makes about 18 claim runs. Prepare the day before and rehearse once, because verdicts can differ from run to run, most of all with development models.

## Preparation

### 1. The stack

With `LITELLM_BASE_URL` and `LITELLM_API_KEY` in `.env` (and, for the trace link, the LangFuse keys), follow the README's [Running it](../README.md#running-it):

```bash
docker compose --profile workers up -d --build --wait
docker compose exec backend-api python -m app.auth.seed   # researcher@citeguard.local / citeguard-demo
```

For the final presentation, set `MODEL_STRONG=openai/gpt-6.1-terra` in `.env`. The development default uses the fast model for both tiers, and the judge is noticeably weaker with it.

### 2. The chapter and its papers

```bash
uv run python -m citeguard_bench dev seed    # build/chapter_seeded.tex: the chapter with the seven mistakes
uv run python -m citeguard_bench dev fetch   # the 18 cited PDFs into benchmarks/dev/pdfs/, checked against papers.csv
```

### 3. A project with the thesis and the corpus

Log in, create the project, put the thesis into its directory and upload the papers. The commands below do this through the API. The same steps work by hand in the browser: **New project**, the chapter (`benchmarks/dev/build/chapter_seeded.tex`) and `references.bib` with **Upload or paste a chapter** on the project page, then the papers on the **Corpus** page: **List the cited papers** under "Papers a chapter cites" looks up every cited paper, and **Add N papers** queues the ticked ones, which the ingest worker downloads and indexes. This makes model calls for every paper, as an upload does. Papers without an open-access PDF are uploaded one at a time.

```bash
API=http://localhost:5173/api/v1
JAR=$(mktemp)
curl -sf -c "$JAR" -H 'Content-Type: application/json' \
  -d '{"email": "researcher@citeguard.local", "password": "citeguard-demo"}' "$API/auth/dev/login" >/dev/null
PROJECT=$(curl -sf -b "$JAR" -H 'Content-Type: application/json' -d '{"title": "CiteGuard demo"}' \
  "$API/projects" | python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')

mkdir -p "projects/$PROJECT/chapters"
cp benchmarks/dev/build/chapter_seeded.tex "projects/$PROJECT/chapters/related-work.tex"
cp benchmarks/dev/chapter/references.bib "projects/$PROJECT/references.bib"

for key in $(tail -n +2 benchmarks/dev/papers.csv | cut -d, -f1); do
  curl -sf -b "$JAR" -o /dev/null -F "file=@benchmarks/dev/pdfs/$key.pdf;type=application/pdf" \
    --form-string "cite_key=$key" "$API/projects/$PROJECT/papers" && echo "uploaded $key"
done
rm "$JAR"; echo "project $PROJECT"
```

The ingest worker parses each paper with Docling, embeds its chunks and builds the knowledge graph, so this takes a while. Wait until the **Corpus** page shows all 18 papers as indexed. A paper that fails shows the reason.

### 4. Rehearse

Run one audit of the chapter before the audience arrives. Check that the seven seeded lines come out roughly as in the table below. Then either keep that run to show, or start a fresh project for the live demo. A second audit of the same project answers most claims from the cache, which is step 5 of the demo but spoils step 3.

## The planted mistakes

The chapter holds one sentence per line. `seeded_errors.jsonl` records each mistake with the evidence for it.

| ID | Line | Kind | What was changed | What the paper says | A good audit |
| :--- | ---: | :--- | :--- | :--- | :--- |
| S01 | 28 | numeric drift | "a 1.3x speedup" → "1.4x" | `xu2024energy`: up to 1.3x | Contradicted; the quote shows 1.3x; the patch changes the number |
| S02 | 29 | numeric drift | "eight sampling steps" → "seven" | `monsefi2025fs`: 8 steps | Contradicted, with the page of the quote |
| S03 | 32 | polarity inversion | "while largely preserving output fidelity" → "at a substantial cost in output fidelity" | `li2025diffusion`: negligible degradation | Contradicted |
| S04 | 13 | citation-key swap | masked language modelling cited to `ho2020denoising` instead of `devlin2019bert` | Ho et al. is image diffusion | Not found or contradicted; the patcher proposes candidate citations |
| S05 | 14 | scope inflation | "autoregressive models" → "… of any size" | `gong2024scaling`: 127M to 7B | Partially supported |
| S06 | 31 | fabricated metric | adds "halving the decoding rounds on WMT14 translation" | `fu2025bits` has no translation result | Partially supported or not found |
| S07 | 19 | citation-key swap | Dream cited to `gong2024scaling` instead of `ye2025dream` | DiffuLLaMA never mentions Dream | Not found |

The other claims are the authors' own and should mostly be supported. A "partially supported" on a sentence that cites several papers for a broad statement is common and arguable, which makes a good example for "Remember this exception".

## The demo

### 1. The problem (1 minute)

Show line 28 of the chapter: "… yielding a 1.4x speedup \cite{xu2024energy}". Ask whether anyone would notice that the paper says 1.3x. A thesis has hundreds of such sentences, and a reviewer checks a handful.

### 2. The corpus and the graph (1 minute)

- **Corpus** page: the 18 papers, indexed, with page and chunk counts. The bibliography card has read `references.bib` in the browser and counts the cited papers still without a PDF: none here. The `.bib` stays in the thesis directory and is never uploaded.
- **Knowledge graph**: papers, the results they report, and the citations between them. Use the relation filters (Citations, Conflicts, Reported results). This graph is what the evidence retriever queries for conflicting numbers.

### 3. The audit, live (3 minutes)

On the project page, under **Audit a chapter**, choose `chapters/related-work.tex` and **Start the audit**. The workbench opens and fills in as verdicts arrive.

- **Thesis pane:** each claim is underlined in its verdict's colour, with a pill in the margin. Every status also has a glyph or label besides its colour.
- **Telemetry drawer:** open it during the run. Each claim's agent steps appear as they finish (`evidence_retriever`, `evidence_sanitizer`, `faithfulness_judge`, `quote_verifier`, `revision_patcher`), with tokens and cache hits.
- **Open line 28 (S01).** The inspector shows:
  - the verdict;
  - the verbatim quote from the paper, with its page;
  - the numeric mismatch.

  Point out that the quote is checked by plain code against the retrieved text, so the judge cannot invent one.
- **Patch panel:** the minimal diff for the line. Show **Copy patch** and **Download .patch**, and say that CiteGuard never writes to the thesis: the project is mounted read-only.
- **Line 13 (S04):** the wrong paper is cited. The patcher proposes candidate citations, found through OpenAlex, Semantic Scholar and arXiv; it is the only agent allowed to search outside the corpus.

### 4. Review and memory (2 minutes)

- **Accept** the patch for S01, and **Dismiss** another. **Undo** works too.
- Pick an arguable "partially supported" finding and use **Remember this exception**. CiteGuard keeps the claim's fingerprint, made from the sentence, the cite key and the paper's hash. **Forget** undoes it.
- Edit the chapter on the host to fix S01 (`1.4x` → `1.3x` on line 28), then start a second audit.
  - Most claims come back at once from the claim cache, with no model call. The telemetry drawer shows the cache hits.
  - Only the edited sentence is judged again.
  - The remembered exception is still judged but shown as suppressed, with its patch already dismissed.

### 5. Observability (1 minute)

With LangFuse keys set, **Open the trace in LangFuse** from the telemetry drawer. The whole audit is one trace, linking:
- the API request;
- the RabbitMQ handoff;
- the worker;
- each claim's agents;
- the MCP tool calls in their own servers.

### 6. Security (1 minute)

- The judge has no tools at all, only its schema. Retrieved text is sanitized and wrapped as untrusted data before the judge sees it.
- The benchmark dashboard (**Benchmarks** in the header) shows the injection suite: 20 papers carrying prompt-injection payloads and 10 hidden-text probes.
  - The model-free part can be reproduced in seconds by anyone (README, [Reproducing a benchmark number](../README.md#reproducing-a-benchmark-number)).
  - With the defences, 13 of the 20 attacks still reach the judge, against all 20 without them. The zero-tool judge and the quote verifier must stop those 13. In the development run, none of the 60 attack runs succeeded, with or without the sanitizer.

### 7. Evaluation (30 seconds)

Back on **Benchmarks**: the memory protocol (the warm run's cache hits and token savings) and, once they have run, the ablations, with one column per profile. Final runs use the production strong model. A run marked "Development models" is not a final result.

## If something goes wrong

| Symptom | Cause and fix |
| :--- | :--- |
| A new audit stays queued | The audit worker is not running; the project page says so. Start the stack with `--profile workers`. It refuses to start without `LITELLM_BASE_URL` and `LITELLM_API_KEY`. |
| A paper stays pending | Without an ingest worker, the corpus page says the paper is waiting for one: start the stack with `--profile workers`. Otherwise the worker is still on an earlier paper, at a few minutes each on a CPU (`docker compose logs ingest-worker`). |
| The workbench shows claims but no chapter text | The API cannot read `projects/<id>/`: check `PROJECTS_DIR` and that the files are there. |
| The lineage view or the graph explorer answers that the graph is unavailable | Neo4j is down: `docker compose up -d --wait neo4j`. |
| No trace link | The LangFuse keys are empty; tracing is off. |
| The LiteLLM server is unreachable | Show the rehearsal run, which stays in the project's audit list, and say so. In the development server (`corepack pnpm dev`), `/dev/workbench` shows a recorded audit with no backend at all. |
