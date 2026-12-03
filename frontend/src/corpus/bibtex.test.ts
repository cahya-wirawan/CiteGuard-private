import { describe, expect, test } from "vitest";

import { matchEntry } from "@/corpus/bibliography";
import { cleanText, parseBibtex } from "@/corpus/bibtex";

// A fictional bibliography with the constructs the reader must handle.
const BIB = String.raw`
% A comment line with an @ sign: not an entry.
@comment{ignored, title = {Not an entry}}
@string{ neurips = "Advances in Neural " # {Information Processing} }
@preamble{ "\newcommand{\noop}[1]{}" }

@inproceedings{lindqvist2024,
  author    = {Lindqvist, Maja and Okafor, Chidi and others},
  title     = {{Dense} Retrieval for {QA}: A Study},
  booktitle = neurips,
  year      = 2024,
  doi       = {https://doi.org/10.1000/ABC.123},
}

@article(dubois2023,
  author = "M{\"u}ller, J{\'e}r{\^o}me and van der Berg, Anna",
  title = "Na\"ive Baselines -- Revisited",
  date = {2023-05-01},
  eprint = {2305.01234v3}, archivePrefix = {arXiv}
)

@misc{broken2022, title = {never closed
@misc{chen2021, title = {After a Broken Entry}, url = {https://arxiv.org/abs/2101.00001v2}, year = {2021}}
@misc{lindqvist2024, title = {A duplicate key: the first entry wins}}
@misc{{bad key}, title = {Skipped}}
`;

describe("parseBibtex", () => {
  const entries = parseBibtex(BIB);
  const byKey = Object.fromEntries(entries.map((entry) => [entry.key, entry]));

  test("reads the entries in file order, skips malformed ones and keeps the first of a key", () => {
    expect(entries.map((entry) => entry.key)).toEqual(["lindqvist2024", "dubois2023", "chen2021"]);
    expect(byKey.lindqvist2024?.title).toBe("Dense Retrieval for QA: A Study");
  });

  test("reorders authors, drops 'others' and converts accents", () => {
    expect(byKey.lindqvist2024?.authors).toEqual(["Maja Lindqvist", "Chidi Okafor"]);
    expect(byKey.dubois2023?.authors).toEqual(["Jérôme Müller", "Anna van der Berg"]);
    expect(byKey.dubois2023?.title).toBe("Naïve Baselines – Revisited");
  });

  test("normalises the year, the DOI and the arXiv ID", () => {
    expect(byKey.lindqvist2024).toMatchObject({ year: 2024, doi: "10.1000/abc.123", type: "inproceedings" });
    expect(byKey.dubois2023).toMatchObject({ year: 2023, arxiv: "2305.01234" });
    expect(byKey.chen2021).toMatchObject({ year: 2021, arxiv: "2101.00001" });
  });

  test("survives input that is not BibTeX at all", () => {
    expect(parseBibtex("")).toEqual([]);
    expect(parseBibtex("@@@ {{{ }}} @x{")).toEqual([]);
    expect(parseBibtex("@misc{a, title = {" + "{".repeat(5000))).toEqual([]);
  });
});

test("cleanText removes markup but keeps the words", () => {
  expect(cleanText(String.raw`\emph{Graph} \& {T}ext---a {\ss}tudy of 50\% \c{c}ases`)).toBe(
    "Graph & Text—a ßtudy of 50% çases",
  );
});

describe("matchEntry", () => {
  const candidates = parseBibtex(BIB);

  test("matches a file named after the cite key or the arXiv ID", () => {
    expect(matchEntry("Lindqvist2024.pdf", candidates)?.key).toBe("lindqvist2024");
    expect(matchEntry("2305.01234v3.pdf", candidates)?.key).toBe("dubois2023");
    expect(matchEntry("chen2021-final.PDF", candidates)?.key).toBe("chen2021");
  });

  test("gives no match rather than a guess", () => {
    expect(matchEntry("paper.pdf", candidates)).toBeUndefined();
    expect(matchEntry("lindqvist2024.pdf", [])).toBeUndefined();
  });
});
