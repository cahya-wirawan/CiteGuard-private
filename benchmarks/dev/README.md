# Development set (P-06)

The development set is the sample chapter that CiteGuard is built, debugged and tuned on, and the demo data ([`docs/EVALUATION.md`](../../docs/EVALUATION.md), "Data sets"). Unlike the benchmark, it may be used for tuning prompts and thresholds. It shares no paper with the benchmark.

The chapter is taken from the LaTeX source of a real arXiv paper: its introduction or related-work section is human-written, thesis-style prose with real `\cite` keys and a matching `.bib`. The papers it cites are the corpus. Which paper and which sections to use is the group's decision (P-06).

```bash
uv run python -m citeguard_bench dev chapter --record-hash  # first time: download the source, record its sha256
uv run python -m citeguard_bench dev chapter                # download (or reuse) the source, write chapter_clean.tex and references.bib (in chapter/ or build/)
uv run python -m citeguard_bench dev map-bib                # find the cited papers on arXiv: bib_map.csv, papers.csv
uv run python -m citeguard_bench dev fetch --record-hashes  # download their PDFs into pdfs/ and record the hashes
uv run python -m citeguard_bench dev seed                   # write build/chapter_seeded.tex and build/seeded.jsonl
uv run python -m citeguard_bench dev check                  # check the files; CI runs this through the tests
```

## Files

| File | Committed | What it is |
| :--- | :--- | :--- |
| `source.toml` | yes | The source paper: arXiv ID with version, licence, the e-print's sha256, the main `.tex` file, the section headings, optionally the `.bib` files, and `commit_chapter` with the paper's `title` and `authors`. |
| `chapter/` | only with `commit_chapter` | `chapter_clean.tex` and `references.bib`, when the source's licence allows sharing a changed copy (see below). |
| `papers.csv` | yes | The cited papers that CiteGuard indexes, in the benchmark's format (`cite_key,arxiv_id,title,year,licence,sha256`). `cite_key` is the source's own BibTeX key. |
| `bib_map.csv` | yes | Written by `map-bib`: every cited entry with what arXiv returned for it. Review it before committing. |
| `seeded_errors.jsonl` | yes | The planted mistakes, one JSON object per line. |
| `build/` | no | The downloaded e-print, the unpacked source, `chapter_seeded.tex` and `seeded.jsonl`, and `chapter_clean.tex` and `references.bib` unless they are committed. |
| `pdfs/` | no | The cited papers' PDFs, checked against `papers.csv`. |

Most arXiv papers carry arXiv's default licence, which does not allow redistributing them or a modified copy. For those, nothing derived from the source paper is committed except `seeded_errors.jsonl`, which holds only the short phrases it changes; the source is pinned by version and sha256 instead, so everyone rebuilds the same chapter.

A source under CC BY 4.0, CC BY-SA 4.0 or CC0 may be shared with changes. With `commit_chapter = true` (refused for any other licence), `dev chapter` writes the chapter and its `.bib` to `chapter/`, which is committed, and the chapter's header gives the attribution CC BY asks for: title, authors, link, licence and the changes made. `dev check` then checks the seeded errors against the committed chapter in CI, and reports a chapter whose header no longer matches `source.toml` (rebuild it after changing the sections). The current source, arXiv:2601.02076v2, is CC BY 4.0 and its chapter is committed.

## How the chapter is built

`dev chapter` downloads `https://arxiv.org/e-print/<id>` (a gzipped tar archive or a single gzipped `.tex` file; a paper with only a PDF cannot be used), checks its sha256 and unpacks it into `build/source/`. Unpacking keeps every file inside that directory: it refuses `..` and links that leave it, and strips the leading `/` from absolute paths. The archive is only read as text, never compiled. From the main file it then:

1. inlines `\input`, `\include` and `\subfile`, never from outside the source directory;
2. drops `%` comments, `\iffalse … \fi` blocks and `comment` environments, where authors park text that is not in the paper;
3. copies each section named in `sections`, from its heading to the next heading of the same or a higher level, or to the end of the body (`\appendix`, the bibliography or `\end{document}`);
4. puts each sentence of running text on its own line (not inside math, tables, verbatim, braces such as footnotes, or after abbreviations like "e.g." and "et al."). A single line break is a space to LaTeX, so the typeset text is unchanged, and a line number then points at one sentence, which is how CiteGuard's output is joined to the seeded errors;
5. writes the `.bib` entries the chapter cites to `references.bib`, and reports cited keys that the source's `.bib` lacks.

## Mapping the bibliography

Published papers usually cite the venue version, so few `.bib` entries carry an arXiv ID. `map-bib` looks up every cited entry on the arXiv API, by the arXiv ID in the entry when there is one and otherwise by title. Its status in `bib_map.csv` is one of:

| Status | Meaning | Added to `papers.csv`? |
| :--- | :--- | :--- |
| `matched` | The arXiv title equals the entry's title (case, accents and punctuation ignored). The licence comes from arXiv's OAI-PMH record. | yes, with an empty `sha256` |
| `similar` | A close title, or the entry's arXiv ID points at a paper with another title. | no: check it and add the row by hand |
| `not-found` | No preprint, usually a journal-only paper. CiteGuard should report claims citing it as "paper not in the corpus", a useful case in itself. | no |
| `licence-unknown` | arXiv lists a licence outside the allowed set. | no |
| `in-benchmark` | The paper is in `benchmarks/data/papers.csv`. No paper may be in both sets. | no |
| `bad-key` | The BibTeX key cannot name a file. | no |
| `manual` | Set by a person, not by `map-bib`: the preprint was found under another title and added to `papers.csv` by hand. | yes, by hand |

`map-bib` appends to `papers.csv` and never changes an existing row, so run it again after changing the sections and remove rows for papers the chapter no longer cites (`check` warns about them). Aim for 10 to 15 papers. At least one pair should report different values for the same dataset and metric, for the contradiction features and the demo.

## Seeded errors

The seeded chapter is the clean chapter with a handful of planted mistakes: a changed number, a swapped cite key, a claim the paper does not make. Each line of `seeded_errors.jsonl` is one mistake:

```json
{"error_id": "S01", "failure_mode": "numeric_drift", "find": "an LSD of 3.9 dB", "replace": "an LSD of 2.9 dB", "note": "the cited paper reports 3.9 dB (Table 2)"}
```

- `find` must occur exactly once in `chapter_clean.tex`, and neither `find` nor `replace` may contain a line break, so the seeded chapter keeps the clean chapter's line numbers. Put at most one error on a line.
- `failure_mode` is one of the benchmark's: `numeric_drift`, `polarity_inversion`, `scope_inflation`, `citation_key_swap`, `fabricated_metric`.
- `note` says what is wrong and what the sentence should say. The M2 check compares CiteGuard's patches with it.
- `dev seed` writes `build/seeded.jsonl` with each error's line number and the keys cited on that line.

**A person decides every seeded error.** Rule 5 of EVALUATION.md ("Labelling procedure") binds the benchmark, which is never written with a model. The development set may be tuned on, so a model may suggest seeded errors, but a person checks each one against the cited paper's PDF and decides whether to commit it. The current seven were suggested by Claude with the PDF pages in their notes, and the maintainer accepted them. Evidence quotes must be copied from the PDF's text, not from the cited paper's LaTeX, because CiteGuard checks quotes against the text it extracts from the PDF.

The clean chapter is the authors' text and may itself be imprecise. Line 28 credits EDLM with "a 1.3x speedup alongside notable gains in generation quality", but the paper reports the speedup at equal quality and the quality gain at an equal number of steps. If CiteGuard flags that sentence, it is a real finding, not a false positive.
