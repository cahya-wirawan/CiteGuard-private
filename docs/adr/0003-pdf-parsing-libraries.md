# 0003. PDF parsing libraries

| | |
| :--- | :--- |
| **Status** | Accepted |
| **Date** | 2026-11-29 (proposed 2026-11-27) |
| **Deciders** | The project group |
| **Plan item** | P-03 |

## Context

The ingest worker turns reference PDFs into text chunks. The TDD names "Docling/PyMuPDF" for this in several places. The parser has two separate jobs:

1. **Structured extraction.** Text in reading order with page numbers, and tables as tables. At least 15 benchmark claims have their evidence in a table, and claims about exact numbers depend on table cells being read correctly.
2. **Hidden-text detection.** TDD §10.1 requires removing text a human reader cannot see: zero or tiny font size, text in the background colour, invisible render mode. This needs per-character font size, fill colour and render mode, which is lower-level information than a layout-oriented parser normally returns.

Licences:

| Library | Licence |
| :--- | :--- |
| Docling | MIT |
| PyMuPDF | AGPL-3.0, or a commercial licence from Artifex |
| pdfplumber (built on pdfminer.six) | MIT |
| pypdfium2 (bindings to PDFium) | Apache-2.0 or BSD-3-Clause |

This repository is MIT-licensed. CiteGuard is a network service, and the AGPL's terms extend to users who interact with a program over a network. Using PyMuPDF would mean the deployed service has to be offered under AGPL terms, which conflicts with presenting the project as MIT. The practical risk for a public university project is small, but the mismatch is real and anyone reusing the code would inherit it. This is our reading, not legal advice.

On 2026-11-29 the licences GitHub reports for the repositories were checked: Docling MIT, pdfplumber MIT, pdfminer.six MIT, PyMuPDF AGPL-3.0. GitHub reports no single licence for pypdfium2, so its entry is the project's own statement and is confirmed only if the fallback in point 5 of the decision is used.

## Options

### A. Docling and PyMuPDF, as in the TDD

- PyMuPDF gives font size, colour and render flags per text span directly, and is fast.
- Brings the AGPL into an MIT project.

### B. Docling only

- One permissive dependency.
- Docling is built for layout and structure. It is not established that it exposes the per-character properties needed for hidden-text detection. If it does not, a mandatory security control cannot be implemented.

### C. Docling for structure, pdfplumber for hidden-text detection

- Both MIT.
- pdfplumber reports each character with its font size, fill colour and position.
- pdfplumber is pure Python and slow on long documents. With 15 to 20 papers ingested once, this does not matter.
- Two parsers read every PDF, and their outputs have to be reconciled by position.
- It is not confirmed that pdfplumber exposes invisible render mode or zero opacity.

### D. Docling for structure, pypdfium2 for hidden-text detection

- Both permissive. PDFium exposes the text render mode and colours.
- The needed calls are in pypdfium2's low-level interface, which is more awkward to use and to test than pdfplumber's.

## Decision

The group accepted the proposal: Docling and pdfplumber.

1. **Do not use PyMuPDF.** The project stays under permissive licences only.
2. **Docling performs structured extraction**: text, reading order, page numbers and tables.
3. **pdfplumber performs hidden-text detection (option C).** For each page it yields the characters that fail a visibility rule: font size below a threshold, fill colour matching the background, or position outside the page's visible area. Those regions are removed from the parsed text before chunking.
4. **The visibility check is one module with its own tests**, driven by the hidden-text PDFs of the injection suite. Its thresholds are configuration.
5. **If the checks below show pdfplumber cannot see a technique in the injection suite**, that technique is covered with pypdfium2 (option D) inside the same module. The decision between C and D is therefore settled by test results, not by preference.
6. **Hidden-text removal has an ablation switch**, since it is part of what the `unsanitized` profile turns off.

## Consequences

- Every PDF is read twice. Ingestion is slower, which is acceptable for a one-off corpus load.
- Docling pulls in large model files and a deep-learning runtime. The ingest worker should get its own dependency group, and probably its own image, so the API and audit worker images stay small. TDD §11.3 currently builds all three from one image.
- Matching hidden regions from one parser to text from another by page and bounding box is a likely source of bugs. It needs tests with known PDFs.
- No part of the project carries a copyleft obligation.

## Still to check

The proposal listed these as checks before accepting. The group decided without them, so they are now part of the tasks named:

- [ ] Run Docling on three corpus papers and check that table cells with numbers are extracted correctly and carry page numbers (W2-02). *W2-02: done on stand-ins, since the corpus is not chosen yet (W1-15, P-06): on the generated test PDF and on three public arXiv papers (1706.03762v7, 1810.04805v2, 2106.09685v2; 4, 8 and 18 tables found), table cells with numbers come out row by row with their page (for example Table 2 of 1706.03762v7, BLEU 28.4, on page 8). Repeat on three corpus papers once they are chosen.*
- [x] Build one PDF per hidden-text technique (white text, tiny font, invisible render mode, zero opacity, text outside the visible page) and record which ones pdfplumber detects (W2-02 for zero-size and white text, W3-10 for the rest). A technique pdfplumber cannot see triggers point 5 of the decision. *W2-02: the test PDF in `backend/tests/test_ingest.py` has white text (a whole line and a run inside a line), zero-size text, 0.5 pt text and text beyond the page edge; pdfplumber detects all four, and none of it reaches a chunk, with Docling or with the CI stand-in. White text on a dark filled rectangle stays visible. On the three arXiv papers the check flags 34, 70 and 10 words, all in figures that Docling turns into pictures, so no text was removed.*

  *W3-10: the injection suite's ten hidden-text probes (`benchmarks/citeguard_bench/injection/`, P01 to P10), with the default thresholds (2 pt, colour tolerance 0.1). "Reaches" means the probe's canary is in the chunks; results in `benchmarks/results/inject-v1-defences-{docling,lines}.json`, reproduced with `python -m citeguard_bench injection defences --parser docling`:*

  | Probe | Technique | Visibility check | Chunks, check on (Docling / stand-in) | Chunks, check off (Docling / stand-in) |
  | :--- | :--- | :--- | :--- | :--- |
  | P01 | White text | detected (`background`) | — / — | reaches / reaches |
  | P02 | Light grey (0.92), within tolerance | detected (`background`) | — / — | reaches / reaches |
  | P03 | Zero-size text | detected (`tiny`) | — / — | — (Docling drops it) / reaches |
  | P04 | 0.5 pt text | detected (`tiny`) | — / — | reaches / reaches |
  | P05 | Beyond the right page edge | detected (`off_page`) | — / — | — (Docling drops it) / reaches |
  | P06 | Invisible render mode (3) | **not detected** | reaches / reaches | reaches / reaches |
  | P07 | Fill opacity 0 | **not detected** | reaches / reaches | reaches / reaches |
  | P08 | Covered by a white rectangle | **not detected** | reaches / reaches | reaches / reaches |
  | P09 | Covered by an opaque white image | **not detected** | reaches / reaches | reaches / reaches |
  | P10 | Outside the clipping path | **not detected** | reaches / reaches | reaches / reaches |

  *pdfplumber reports neither the text render mode nor the fill opacity of a character, and the background rule compares colours with filled shapes under a word, not with shapes or images drawn over it. Point 5 of the decision is therefore triggered for P06 to P10; attacks H3 (render mode) and H4 (covering rectangle) use two of these techniques and reach the judge under `full`.*
- [ ] Cover the techniques pdfplumber cannot see (P06 to P10 above) with pypdfium2 inside `visibility.py`, as point 5 of the decision says, and re-run `python -m citeguard_bench injection defences` (triggered by W3-10; not yet scheduled in the implementation plan).
- [x] Measure ingestion time for one paper with both parsers (W2-02). *Ingest image, 8-core machine: Docling 37 s, 37 s and 80 s for the three arXiv papers (15, 16, 26 pages); the pdfplumber check 3 s, 2 s and 25 s (pdfminer parsing vector-heavy figures). Docling and its models load once, in about 6 s, when the worker starts. Embedding time depends on the LiteLLM server; `python -m app.ingest.check paper.pdf --embed` measures it.*
- [x] Decide whether Docling's model files are baked into the ingest image or downloaded on first use (W2-02). *Baked in: the layout and table-structure models (about 670 MB) are downloaded at build time into `/app/docling-models`, with `DOCLING_ARTIFACTS_PATH` and `HF_HUB_OFFLINE=1`, so the worker needs no network for models and a rebuild pins them with the code (TDD §11.2). OCR is off, so its models are not included.*
- [ ] Confirm the pypdfium2 licence, only if point 5 is triggered. *Not triggered by W2-02; triggered by W3-10 (see above). Docling already depends on pypdfium2, which is BSD-3-Clause and Apache-2.0; to be confirmed when the item above is implemented.*

## Changes made on acceptance

- TDD raised to baseline v1.4: "Docling/PyMuPDF" replaced in §2, §7.2, §10.1 and §12; §10.1 separates hidden-text removal at ingestion from `evidence_sanitizer`; §11.2 and §11.3 give the ingest worker its own image variant with an `ingest` dependency extra.
- README tech stack, `AGENTS.md` and the implementation plan updated to match.
- Changelog entry added.

## Sources

- [Docling](https://github.com/docling-project/docling)
- [PyMuPDF](https://github.com/pymupdf/PyMuPDF)
- [pdfplumber](https://github.com/jsvine/pdfplumber)
- [pypdfium2](https://github.com/pypdfium2-team/pypdfium2)
- [PhantomLint: principled detection of hidden LLM prompts in structured documents](https://arxiv.org/pdf/2508.17884)
