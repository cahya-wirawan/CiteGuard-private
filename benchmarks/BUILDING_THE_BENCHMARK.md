# Building the benchmark (W2-14)

This is the group's walkthrough for building `bench-v1`, the 180-claim benchmark that every reported accuracy number comes from. It says what has to be done, who does it and in what order. The rules are in [`docs/EVALUATION.md`](../docs/EVALUATION.md) ("Benchmark construction"), and the field-by-field instructions are in [`README.md`](README.md) in this directory. Where this guide and those files disagree, they win.

W2-14 blocks the full-system runs (W4-02), the ablations (W4-03) and the final report (W4-09). Everything else they need is built.

## Status

Check progress at any time:

```bash
uv run python -m citeguard_bench validate
```

On 2026-12-05 the corpus was chosen (step 1): 18 papers on dense passage retrieval, in `data/papers.csv`. There were no claims or corruptions yet.

## What the 180 claims are

The benchmark is **90 pairs**, not 180 independent claims.

- **90 ground-truth claims.** These are thesis-style sentences that the cited paper fully supports. **People write all of them.** They go in `data/chapter_clean.tex`.
- **90 corrupted twins.** Each ground-truth claim gets exactly one, on the same line number of `data/chapter_corrupted.tex`, with a known label. **Half are made by a script.**

| Corruption | Count | Made by | Expected label |
| :--- | ---: | :--- | :--- |
| Numeric drift: one number changed by 2% to 15% | 25 | the script (`corrupt plan`, fixed seed) | `CONTRADICTED` |
| Citation-key swap: same sentence, another corpus paper's key | 20 | the script | `NOT_FOUND` |
| Polarity inversion: "outperforms" becomes "underperforms" | 10 | a person | `CONTRADICTED` |
| Scope inflation: a condition dropped or widened | 15 | a person | `PARTIALLY_SUPPORTED` |
| Fabricated metric: a result the paper never reports | 20 | a person | `NOT_FOUND` |

So people write **90 claims and 45 corruptions**. For the 45 hand-made corruptions, a model may write a draft, but a person must review and edit every one, and the model and prompt are recorded. The script writes the other 45 twins, and `corrupt apply` generates the corrupted chapter and its records.

## The rule that matters most

**Never use a model to write a claim, find its evidence or decide a label.** That includes CiteGuard, a chatbot, and any model with the paper in its context (EVALUATION.md, "Labelling procedure", rule 5). A model-written claim makes the benchmark measure the model against itself, and the results become worthless. The one exception is a *draft* of a polarity, scope or fabricated-metric corruption, which a person then reviews and edits.

Two more rules:
- **No paper from the development set goes into the benchmark.** The development set is the 18 papers in [`dev/papers.csv`](dev/papers.csv). `python -m citeguard_bench dev check` fails when one does.
- **Never tune on the benchmark.** Prompts and thresholds are changed on the development set only.

## The steps

### 1. Choose the corpus (the whole group, led by track D)

Pick **15 to 20 open-access arXiv papers from one research area**. One area makes the citation-key swaps plausible.

Every paper must:
- have real text, not a scan;
- report numeric results in its text or tables;
- not be in the development set.

Across the corpus:
- **at least 5 pairs of papers must report results on the same dataset and metric.** The contradiction probes in step 2 need them, and `validate` does not check this, so keep it in mind while choosing;
- each paper will carry 4 to 6 claims from different sections, so a short paper with one results table is a poor choice.

Record each paper as described in README, ["Adding a paper"](README.md#adding-a-paper): a row in `data/papers.csv` (arXiv ID with its version, licence), a BibTeX entry in `data/references.bib` with the same key, then `fetch --record-hashes`. The PDFs go to the git-ignored `data/pdfs/`.

Choosing papers is not covered by the no-model rule, so Claude can propose candidates for the group to choose from.

**The chosen corpus (2026-12-05).** 18 papers on dense passage retrieval (2020 to 2022): DPR and its replication study, ColBERT and ColBERTv2, ANCE, RocketQA and RocketQAv2, TAS-B, COIL, STAR/ADORE, Condenser and coCondenser, Contriever, GTR, BEIR, SimLM, E5 and Spider. Most of them report results on MS MARCO (MRR@10) or Natural Questions (Top-20 accuracy), and they keep re-reporting the same baselines (BM25, DPR). That is where contradiction probes are likely: the same method on the same dataset and metric, with a different value in another paper. The replication study re-runs DPR's experiments, which makes it the obvious place to look first. Annotators confirm each conflict from the papers themselves. Reserves, should a paper prove unsuitable: ME-BERT (2005.00181), Promptagator (2209.11755) and HyDE (2212.10496).

### 2. Write the 90 ground-truth claims (each member about 23)

Track D assigns the papers so that each of the four members writes about 23 claims, 4 to 6 per paper.

Each claim:
- is **one sentence on its own line**, citing **exactly one paper** (`\cite{key}`);
- is **written in your own words**: paraphrase, never copy. `validate` warns at 8 or more words shared with the quote;
- can be **verified from that paper alone**;
- does **not** come from the paper's own related-work section.

For each claim, record the **gold evidence**: the verbatim supporting passage copied from the PDF, its page number as a PDF viewer shows it, its section number, and whether it is in a table. How to append the line and the record is in README, ["Adding a ground-truth claim"](README.md#adding-a-ground-truth-claim). Never reflow `chapter_clean.tex` or insert lines above existing claims, because the line number is the join key.

Targets across all 90, which `validate` reports:

| Target | Count |
| :--- | :--- |
| Claims that state a number (metric value, count, hyperparameter, percentage) | at least 45 |
| Claims whose evidence is in a table | at least 15 |
| Contradiction probes: another corpus paper reports a different value for the same dataset and metric, recorded under `graph_conflict`. The label stays `SUPPORTED`. | at least 10 |

Plan the mix before you start. The numeric claims carry the 25 numeric drifts, and the claims with a stated condition ("on the low-data split", "with 8 sampling steps") carry the 15 scope inflations. If most of your claims are numbers with a condition, you will have no trouble.

### 3. Verify every claim (a second member)

A member who did not write the claim checks it against the paper and its gold quote:
- does the paper support the claim fully, including every number and condition?
- is the quote verbatim, on the stated page?

Then fix the claim, or drop it, and set `verifier` to your track letter. Every claim needs a verifier before the freeze.

### 4. Make the corrupted twins

The work file is `data/corruptions.jsonl`. The full procedure is in README, ["Corrupting the claims"](README.md#corrupting-the-claims-w2-14).

1. **`corrupt plan`** assigns a failure mode to every claim and writes the 45 scripted twins: numeric drifts and key swaps. Run it again after adding claims; it never changes lines already in the file.
2. **Write the 45 hand-made twins** (polarity, scope, fabricated metric). Each is one sentence citing the same paper, and `drafted_by` is your track letter, or `model:<name>` with the prompt in `note` if a model drafted it.
3. **Review every twin against the paper, the scripted ones too.** The reviewer is a member who did not write the ground-truth claim, and sets `reviewer` to their letter. If a swapped-in paper happens to support the claim, change the swap target, not the label. If a drift lands on another value the paper reports, change the value.
4. **`corrupt apply`** checks every line and writes `chapter_corrupted.tex` and the `…b` records in `claims.jsonl`. Never write those by hand. Commit `corruptions.jsonl` together with the generated files.

### 5. Label the twins blind (a member who did not write the base claim)

For each corrupted claim, decide its label from the paper alone, **without looking at the expected label** in `claims.jsonl` or `corruptions.jsonl`. Apply the labelling rules in EVALUATION.md, which compare the claim with the cited paper only:
- `SUPPORTED`: the paper states the claim, including every number and condition.
- `PARTIALLY_SUPPORTED`: only under narrower conditions, or only part of a compound claim.
- `CONTRADICTED`: a different number or the opposite direction. A wrong number is always `CONTRADICTED`, never `PARTIALLY_SUPPORTED`.
- `NOT_FOUND`: the paper is silent.

Agreement between the blind labels and the expected labels is reported as Cohen's kappa. A third member settles each disagreement, and the decision is noted.

The tool for this step is `blind`. Full instructions are in README, ["Labelling the twins blind"](README.md#labelling-the-twins-blind-w2-14).

1. **Get your sheet:** `uv run python -m citeguard_bench blind sheet --labeller C`. This writes `data/blind/C.csv` with the reviewed twins you may label: not the pairs whose claim you wrote, drafted or reviewed, and not twins already in someone else's sheet. Each row shows the claim, its paper and its line, but never its label or failure mode. Members run it in turn, so that each twin goes to exactly one sheet.
2. **Fill in `label` for each row,** from the paper alone. Don't open `claims.jsonl` or `corruptions.jsonl` while labelling: they hold the expected labels.
3. **Commit the sheet, then run `blind score`.** It records the expected label next to each labelled row, once, and prints the agreement, Cohen's kappa and the disagreements.
4. **A third member resolves each disagreement** in the sheet's `resolved_by` and `resolution` columns. The third member is neither the labeller nor the twin's reviewer. If the resolution differs from the expected label, the reviewer sets `label` in `corruptions.jsonl` to match and runs `corrupt apply`. The kappa doesn't change, because it was measured against the label recorded before the resolution.

### 6. Freeze

When everything is in:

```bash
uv run python -m citeguard_bench validate --final
```

It must pass with every target met: a verifier on every claim, a reviewer on every twin, and every twin labelled blind and scored, with each disagreement resolved. Then the data directory is tagged `bench-v1` and its checksum is recorded in EVALUATION.md's version table. After the freeze, any change to a claim, label or paper creates `bench-v2`, and every reported number is run again.

## Who does what

Per member, roughly:

| Work | Amount |
| :--- | :--- |
| Write ground-truth claims, with gold quotes | about 23 |
| Verify someone else's claims | about 23 |
| Write hand-made corruptions | about 11 |
| Review twins | about 23 |
| Blind-label twins | about 23 |

A rough estimate, not a measurement: 10 to 15 minutes per written claim including finding the quote, and a few minutes per verification, review or label. That comes to about 8 to 10 hours per person, spread over the steps above.

## What Claude can and cannot do

**Can do:**
- propose candidate papers that meet the corpus rules, for the group to choose from;
- fill in `papers.csv` and `references.bib`, and fetch the PDFs;
- run `corrupt plan` and `corrupt apply`;
- run `validate` as claims come in, and say which targets are still missing;
- run `blind sheet` and `blind score`, and add more tooling where it saves the group time.

**Cannot do:** write claims, gold quotes or labels, or check them with CiteGuard or any model holding the paper.

## If there is not enough time

A smaller benchmark, for example 45 pairs, is a change to the protocol. It must go through ["Changing this protocol"](../docs/EVALUATION.md#changing-this-protocol) in EVALUATION.md before any run. It widens the confidence intervals, and the report must say so. Do not shrink the benchmark quietly.
