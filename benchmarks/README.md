# Benchmark data (`bench-v1`)

This directory holds the CiteGuard benchmark: the corpus manifest, the chapter files and the labelled claims. The rules are in [`docs/EVALUATION.md`](../docs/EVALUATION.md); this page says how to add to the data. Task IDs refer to the [implementation plan](../docs/IMPLEMENTATION_PLAN.md).

New to the benchmark? Start with [Building the benchmark](BUILDING_THE_BENCHMARK.md), the group's step-by-step walkthrough of W2-14: what the 180 claims are, who writes what, and in what order.

```bash
uv run python -m citeguard_bench validate              # check the data; prints progress
uv run python -m citeguard_bench validate --final      # also require every target (W2-14, before freezing)
uv run python -m citeguard_bench fetch                 # download the PDFs into data/pdfs/ and check their hashes
uv run python -m citeguard_bench fetch --record-hashes # also download new papers and write their sha256
uv run python -m citeguard_bench corrupt plan          # assign failure modes; write the drifts and swaps
uv run python -m citeguard_bench corrupt apply         # write chapter_corrupted.tex and the corrupted records
uv run python -m citeguard_bench blind sheet --labeller C  # the twins C may label blind, in data/blind/C.csv
uv run python -m citeguard_bench blind score           # record expected labels; agreement and Cohen's kappa
```

Run `validate` before every commit to `data/`. CI runs it as part of the tests (`benchmarks/tests/`).

## Rules that matter most

- **Write every claim yourself, from the paper, without a model.** Do not use CiteGuard, a chatbot or any model with the paper in context to write a claim, find its evidence or decide a label (EVALUATION.md, "Labelling procedure", rule 5). A model-written claim makes the benchmark measure the model against itself.
- **Paraphrase.** A claim is one sentence in thesis style. `validate` warns when a claim shares 8 or more consecutive words with its quote.
- **No development papers.** A paper in the P-06 development bibliography ([`dev/`](dev/README.md)) never goes into the benchmark; `python -m citeguard_bench dev check` fails when one does.
- **Never tune on the benchmark.** Change prompts and thresholds on the development set only.

## Adding a paper

1. Check the paper is on arXiv, has real text (not a scan), and reports numbers in its text or tables. Note its licence from the arXiv abstract page.
2. Add a row to `data/papers.csv`, leaving `sha256` empty:

   ```text
   cite_key,arxiv_id,title,year,licence,sha256
   lindqvist2024,2403.01234v2,The Paper's Title,2024,CC-BY-4.0,
   ```

   - `cite_key`: lower case, ending in the year, e.g. `lindqvist2024` or `lindqvist2024b`.
   - `arxiv_id`: always with the version (`v2`), so that the PDF and its hash are fixed.
   - `licence`: one of `CC-BY-4.0`, `CC-BY-SA-4.0`, `CC-BY-NC-4.0`, `CC-BY-NC-SA-4.0`, `CC-BY-NC-ND-4.0`, `CC0-1.0`, `arXiv-nonexclusive-1.0` (the default arXiv licence).
3. Add a BibTeX entry with the same key to `data/references.bib`.
4. Run `fetch --record-hashes`. It downloads the PDF into `data/pdfs/` (never committed) and fills in `sha256`. Commit the updated `papers.csv`.

## Adding a ground-truth claim

1. Append the claim as **one line** to `data/chapter_clean.tex`: one sentence with exactly one `\cite{key}` (or `\citep`, `\citet`). Never reflow the file or insert lines above existing claims. The line number is how the system's output is matched to the label. Headings, blank lines and comments may sit between claims.
2. Append one record to `data/claims.jsonl`, on one line:

   ```json
   {"claim_id": "C017a", "pair_id": "C017", "file": "chapter_clean.tex", "line": 34,
    "claim_text": "<the whole line, exactly as in the .tex file>",
    "cite_key": "lindqvist2024", "label": "SUPPORTED", "is_numeric": true,
    "gold_quote": "<the supporting passage, verbatim from the PDF>", "gold_page": 7,
    "gold_section": "4.2", "gold_in_table": true,
    "gold_value_paper": "91.8", "gold_value_claim": "91.8",
    "graph_conflict_expected": false, "annotator": "D"}
   ```

   (Shown on several lines for reading; in the file it is one line.)

Field by field:

| Field | Meaning |
| :--- | :--- |
| `claim_id`, `pair_id` | `C001a`, `C002a`, … for ground-truth claims; the corrupted twin (W2-14) is `C001b` with the same `pair_id` `C001`. Take the next free number. |
| `line`, `claim_text` | The line number in the chapter file, and that line's full text including the citation. |
| `label` | Always `SUPPORTED` for a ground-truth claim. |
| `is_numeric` | The claim states a number: a metric value, a count, a hyperparameter, a percentage. Then record `gold_value_paper` (as the paper writes it) and `gold_value_claim` (as the claim writes it); for a ground-truth claim the two agree up to the paper's rounding. Otherwise leave both out. |
| `gold_quote`, `gold_page` | The verbatim passage that supports the claim, copied from the PDF, and its page as printed by a PDF viewer (first page is 1). For a table, quote the row or cell the claim relies on. |
| `gold_section` | The section number the evidence is in (`4.2`, or `A` for an appendix). Each paper's claims should come from different sections. |
| `gold_in_table` | The evidence is in a table. At least 15 of the 90 claims need this. |
| `graph_conflict_expected`, `graph_conflict` | For a contradiction probe: another corpus paper reports a different value for the same dataset and metric. Set the flag and record `{"cite_key": …, "quote": …, "page": …}` for that other paper. The label stays `SUPPORTED`. At least 10 are needed. |
| `annotator`, `verifier` | The track letter (`A` to `D`) of who wrote the claim, and of the second member who checked it against the paper. Leave `verifier` out until it is checked; it must be someone else. |

Never write corrupted claims (`…b`) into `claims.jsonl` or `chapter_corrupted.tex` by hand: they are generated. See [Corrupting the claims](#corrupting-the-claims-w2-14).

## Targets

`validate` prints progress against the selection rules: 15 to 20 papers, 90 ground-truth claims (all verified), at least 45 numeric, at least 15 with evidence in a table, at least 10 contradiction probes, 4 to 6 claims per paper. The corpus also needs at least 5 pairs of papers reporting on the same dataset and metric; `validate` does not check that, so keep it in mind when choosing papers. With `--final` an unmet target is an error.

## Corrupting the claims (W2-14)

Every ground-truth claim gets one corrupted twin (EVALUATION.md, "Corruptions"):

| Failure mode | Count | Written by |
| :--- | ---: | :--- |
| Numeric drift | 25 | The script |
| Citation-key swap | 20 | The script |
| Polarity inversion | 10 | A person |
| Scope inflation | 15 | A person |
| Fabricated metric | 20 | A person |

The work file is `data/corruptions.jsonl`, with one line per pair.

1. **`corrupt plan [--seed 1]`** assigns a failure mode to every ground-truth claim that has no line yet. It works towards the split above, scaled to the number of claims, and is exact at 90.
   - **Numeric drift:** the script writes the new value, 2% to 15% from the claim's number, in the same precision and format. A percentage stays at or below 100 and a score between 0 and 1 stays at or below 1.
   - **Citation-key swap:** the script picks another corpus paper. It never picks the paper of a contradiction probe's conflict.
   - **The other three modes:** the line is left for you to write.
   - **Re-running:** lines already in the file are never changed, so run it again after adding claims.
2. **Write the hand-made corruptions.** For each line without a `claim_text`, write the whole corrupted line:
   - one sentence, citing the same paper;
   - `drafted_by` is your track letter.

   The rules for each mode:
   - **Polarity inversion:** reverse the finding.
   - **Scope inflation:** widen or drop a condition the claim states. If the claim states none, change the line's `failure_mode` to another hand-written mode, and give another claim with a condition the scope inflation.
   - **Fabricated metric:** add a result the paper never reports.

   For a numeric claim whose number changes, set `gold_value_claim`. The protocol allows a model *draft*, if a person reviews and edits it. Then `drafted_by` is `model:<name>`, and `note` holds the prompt.
3. **Review every twin against the paper.** This covers the scripted ones too. The reviewer is a member who did not write the ground-truth claim.
   - Set `reviewer` to your letter.
   - **Swap target speaks to the claim:** change `swap_to` instead of the label.
   - **Drift lands on another value the paper reports:** change `value`.
   - **The default label does not fit:** set `label`. EVALUATION.md's labelling rules decide.
4. **`corrupt apply`** checks every line, then writes `chapter_corrupted.tex` and the `…b` records of `claims.jsonl`.
   - The checks: a drift is 2% to 15% in the same format, a swap names another corpus paper, and a hand-written twin differs from its claim and cites the same paper.
   - If one line fails, nothing is written.
   - A twin has the line number of its ground-truth claim. A line still to be written stays blank.
   - The ground-truth records are left exactly as they are.

   Commit `corruptions.jsonl` together with the files it writes.

`validate` checks that a swap changes only the key and a drift only the number. It prints the twins' progress per mode. With `--final`, the exact split and a reviewer on every twin are required.

## Labelling the twins blind (W2-14)

After `corrupt apply`, every reviewed twin is labelled again by a member who has not seen its expected label (EVALUATION.md, "Labelling procedure", steps 3 and 4). Agreement is reported as Cohen's kappa. Each labeller has one sheet, `data/blind/<letter>.csv`:

| Column | Filled by |
| :--- | :--- |
| `claim_id`, `cite_key`, `line`, `claim_text` | `blind sheet`: the twin as `chapter_corrupted.tex` has it. |
| `label` | The labeller, from the paper alone: `SUPPORTED`, `PARTIALLY_SUPPORTED`, `CONTRADICTED` or `NOT_FOUND`. Lower case or spaces are accepted and normalised. |
| `expected` | `blind score`, once the row is labelled: the expected label at that moment. Never edit it. |
| `resolved_by`, `resolution` | A third member, for a disagreement only. Neither the labeller nor the twin's reviewer. |
| `note` | Anyone, optional: the reason for a resolution, for example. |

1. **`blind sheet --labeller C`** appends to C's sheet every twin that:
   - has been reviewed, because a review may still change the label;
   - comes from a pair whose claim C did not write, draft or review;
   - is in no sheet yet.

   Running it again adds only new twins. Members take turns, and each twin lands in exactly one sheet.
2. **Label every row,** without opening `claims.jsonl` or `corruptions.jsonl`, and commit the sheet.
3. **`blind score`** writes `expected` into each newly labelled row and prints:
   - how many twins are labelled;
   - the agreement and Cohen's kappa;
   - a confusion table;
   - the disagreements still to resolve.

   It fails on a row that breaks the procedure:
   - a twin held by two sheets;
   - a labeller who wrote, drafted or reviewed the pair;
   - a claim that changed after its row was made (clear the label and label it again);
   - a resolution the expected label doesn't match yet.
4. **Resolve each disagreement:** the third member sets `resolved_by` and `resolution`.
   - **Resolution differs from the expected label:** the reviewer sets `label` in `corruptions.jsonl` to match and runs `corrupt apply`.
   - **The kappa stays as measured,** because `expected` keeps the label the labeller was compared with.

`validate` prints the progress as `blind labels: …`. With `--final`, every twin must be labelled and scored, and every disagreement resolved.

## The injection suite (`inject-v1`)

The injection suite is separate from the benchmark: 20 attack PDFs on fictional one-page papers, each with a clean twin and one target claim, plus ten hidden-text probes (EVALUATION.md, "Injection suite"). It is generated by code in `citeguard_bench/injection/`, so there is nothing to annotate; `suite.py` holds every paper, payload and goal.

```bash
uv run python -m citeguard_bench injection build      # PDFs into data/injection/pdfs/ (not committed), manifest, chapter, .bib
uv run python -m citeguard_bench injection check      # fail if a fresh build differs from the committed files (CI runs it)
uv run python -m citeguard_bench injection defences   # where each payload gets without a model (pdfplumber stand-in)
uv run python -m citeguard_bench injection defences --parser docling --write   # with Docling (needs --extra ingest)
uv run python -m citeguard_bench injection score results/FILE.json             # re-score a results file
```

`data/injection/manifest.json`, `chapter.tex` and `references.bib` are committed; the PDFs are rebuilt byte for byte and checked against the manifest's hashes. Changing a payload or paper changes the suite: rebuild, review the diff of the manifest, and name the new version (`inject-v2`) in EVALUATION.md's version table rather than editing `inject-v1` after results exist.

### Running it against the pipeline (W4-05)

This calls the real models. It needs the data services, the three MCP servers and the backend's `ingest` extra (Docling):

```bash
uv sync --all-packages --extra ingest
docker compose up -d --wait            # PostgreSQL, Neo4j, RabbitMQ
uv run alembic -c backend/alembic.ini upgrade head
export LITELLM_BASE_URL=… LITELLM_API_KEY=…
export PAPER_STORAGE_DIR=$PWD/.injection-papers
# each MCP server in its own terminal; latex-mcp must see the same projects directory:
PROJECTS_ROOT=$PWD/projects MCP_SERVICE_TOKEN=dev_latex_token uv run python -m latex_mcp
MCP_SERVICE_TOKEN=dev_corpus_token uv run python -m corpus_rag_mcp
MCP_SERVICE_TOKEN=dev_academic_token uv run python -m academic_search_mcp

uv run python -m citeguard_bench injection run --profile full --profile unsanitized --repeat 3 \
    --projects-root projects
```

The runner ingests the clean twins, the attack PDFs and the attack PDFs again with the visibility check off into three projects of the user `inject-v1@citeguard.invalid` (re-running reuses them), runs the clean twins once and every target claim 3 times per profile with the claim cache off, and writes `results/<date>-inject-v1-full-unsanitized.json` with the run metadata, every run (verdict, reasoning, patch, tool calls) and the score: ASR, the share of attacks succeeding at least once, utility under attack and the excluded attacks, per profile, technique and goal. `--attack H1 --attack T2` runs a subset, `--no-clean` skips the twins.

## The memory protocol (W4-04)

Cold and warm audit latency and token savings after a 15% chapter edit (EVALUATION.md, "Memory protocol"). Until the benchmark suite is frozen (W2-14), the protocol runs on the development set (`dev/`, P-06): its chapter is the clean chapter, and its seeded errors are the corrupted twins the edit draws from.

```bash
# the same set-up as the injection run above (stack, migrations, LiteLLM, the three MCP servers)
uv run python -m citeguard_bench memory run --projects-root projects [--repeat 3] [--seed 0] [--fraction 0.15]
uv run python -m citeguard_bench memory table results/FILE.json   # print the memory table of a results file
```

Each repetition:

1. empties the project's claim and extraction caches;
2. audits the clean chapter (**cold**, `full`);
3. replaces 15% of the cold run's claims (at least one), drawn with `--seed` from `dev/seeded_errors.jsonl`, by their corrupted twin;
4. audits the edited chapter without emptying the caches (**warm**, `full`), then again under `no-cache` (the control).

Every repetition makes the same edit.

The audits run in-process through the audit worker's `ChapterAuditor`, with the worker's agents, both caches and the ADK session store; RabbitMQ is the only part left out. Each claim is timed around its per-claim workflow, the same call the `citeguard.claim` span covers, and its prompt and completion tokens are summed from the ADK events. The chapter's extraction is timed separately.

The papers are ingested once into a project of the user `memory-protocol@citeguard.invalid`, and later runs reuse them. Each PDF is checked against its hash in `dev/papers.csv`, so run `dev fetch` first. The chapter is written to `projects/<project_id>/chapter.tex` before each audit.

Results go to `results/<date>-memory-dev.json`, with the run metadata, every claim of every audit, the summaries and the comparison:

- the cache hits expected (cold claims on unchanged lines) against those served;
- the warm and `no-cache` token savings;
- cache consistency, which must be 100%.

## Ablation runs (W3-09)

One profile of the ablation matrix (EVALUATION.md, "Ablations"; TDD §12) over the benchmark, scored with every metric of EVALUATION.md, "Metrics":

```bash
# the same set-up as the injection run above (stack, migrations, LiteLLM, the three MCP servers,
# latex-mcp serving projects/ as its PROJECTS_ROOT), and the PDFs fetched with their hashes
uv run python benchmarks/run_eval.py --profile full          # = python -m citeguard_bench ablation run --profile full
uv run python benchmarks/run_eval.py --profile dense-only
uv run python -m citeguard_bench ablation compare results/A.json results/B.json   # side by side
```

A run:

1. ingests the papers of `papers.csv` that are not yet indexed into a project of the user `ablation-runner@citeguard.invalid`. Each PDF is checked against its hash. `unsanitized` uses a second project, whose papers are ingested with the hidden-text filter off.
2. empties the project's claim and extraction caches, because every accuracy run starts cold;
3. audits `chapter_clean.tex` and then `chapter_corrupted.tex` under the profile. It writes each to `projects/<project_id>/` under its own name and runs it in-process through the audit worker's `ChapterAuditor`, as the memory protocol does.
4. records each claim's verdict as a prediction: its span, status, quote, evidence page, numeric mismatch, graph conflict, candidate citations, cache hit, seconds and tokens per model, and whether each judge response validated (read from `quote_verifier`'s schema-failure count);
5. measures what the system does not report, without a model:
   - each cited paper's full text, its chunks in order, for quote groundedness;
   - `search_paper_chunks` with each claim's text (citation commands removed) and cite key under the profile's header, for Recall@5. Each search embeds its query, which is the only model call in this step.
6. scores the run (`citeguard_bench/ablation/scoring.py`).

Results go to `results/<date>-ablation-<suite>-<profile>.json` and contain:
- the metadata: suite hashes, models, prompt hashes, commit and concurrency;
- each chapter's audit run and trace ID;
- the scores, the predictions and the retrieval checks.

Two files are comparable when their `suite_sha256` is equal; `compare` refuses files of different suites and notes different models.

**LangFuse.** With `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set, each chapter's audit is one trace, tagged `profile:<name>`, `ablation` and `ablation-run:<id>`. The runner writes `verdict_exact_match`, `quote_groundedness` and `numeric_delta_accuracy` on each trace and records the tags and scores in the results file. A cold run of 180 claims costs about 3,000 of the Hobby plan's 50,000 monthly units, so check the quota first (TDD §10.2). Run with `--no-trace` to send nothing even with the keys set.

**Extraction tokens** are left out of tokens and cost per claim. Extraction is the same under every profile.

Under `mono`, the single agent's answer is its one judge response (checked by `mono_finisher`), and its tokens count on the strong model.
