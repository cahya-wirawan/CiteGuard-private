/**
 * A small BibTeX reader for the corpus view (W3-07). It runs in the browser only:
 * the thesis's `.bib` stays in the thesis repository, where latex-mcp is the parser
 * the audit relies on (TDD §4.1, §7.1). Here the file only tells the author which
 * cite keys still lack a PDF and fills in the upload form.
 *
 * It follows the rules of latex-mcp's `resolve_bibtex_key` where they matter for
 * that: braced, quoted, numeric, `@string` and `#`-joined values; a malformed entry
 * is skipped rather than failing the file; on a duplicate key the first entry wins;
 * LaTeX accents become Unicode, authors are reordered to "First Last"; the DOI loses
 * any resolver prefix and is lower-cased; the arXiv ID loses its version. Nothing
 * in the file is executed or interpreted beyond that.
 */

export interface BibEntry {
  key: string;
  type: string;
  title?: string;
  authors?: string[];
  year?: number;
  doi?: string;
  arxiv?: string;
}

/** The largest .bib the view reads, like latex-mcp's limit for project files. */
export const MAX_BIB_BYTES = 5 * 1024 * 1024;

const MONTHS: Record<string, string> = Object.fromEntries(
  ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"].map(
    (m) => [m, m],
  ),
);

class Malformed extends Error {}

class Reader {
  pos = 0;
  constructor(readonly text: string) {}

  get done(): boolean {
    return this.pos >= this.text.length;
  }

  peek(): string {
    return this.text[this.pos] ?? "";
  }

  skipSpace(): void {
    while (!this.done && /\s/.test(this.peek())) this.pos++;
  }

  expect(char: string): void {
    this.skipSpace();
    if (this.peek() !== char) throw new Malformed();
    this.pos++;
  }

  /** A name: an entry type, a field name or a macro. */
  name(): string {
    this.skipSpace();
    const match = /^[^\s"#%'(),={}]+/.exec(this.text.slice(this.pos, this.pos + 200));
    if (!match) throw new Malformed();
    this.pos += match[0].length;
    return match[0];
  }

  /** The text up to the matching closing brace; the opening one is already read. */
  braced(): string {
    const start = this.pos;
    let depth = 1;
    while (!this.done) {
      const char = this.text[this.pos++];
      if (char === "\\") this.pos++;
      else if (char === "{") depth++;
      else if (char === "}" && --depth === 0) return this.text.slice(start, this.pos - 1);
    }
    throw new Malformed();
  }

  /** The text up to the closing quote outside braces; the opening one is already read. */
  quoted(): string {
    const start = this.pos;
    let depth = 0;
    while (!this.done) {
      const char = this.text[this.pos++];
      if (char === "\\") this.pos++;
      else if (char === "{") depth++;
      else if (char === "}") depth--;
      else if (char === '"' && depth === 0) return this.text.slice(start, this.pos - 1);
    }
    throw new Malformed();
  }

  /** A value: parts joined by `#`, each braced, quoted, a number or a macro. */
  value(strings: Map<string, string>): string {
    const parts: string[] = [];
    for (;;) {
      this.skipSpace();
      const char = this.peek();
      if (char === "{") {
        this.pos++;
        parts.push(this.braced());
      } else if (char === '"') {
        this.pos++;
        parts.push(this.quoted());
      } else {
        const word = this.name();
        parts.push(/^\d+$/.test(word) ? word : (strings.get(word.toLowerCase()) ?? ""));
      }
      this.skipSpace();
      if (this.peek() !== "#") return parts.join("");
      this.pos++;
    }
  }
}

/** Every entry of a .bib file, in file order, the first of each key only. */
export function parseBibtex(text: string): BibEntry[] {
  const reader = new Reader(text);
  const strings = new Map(Object.entries(MONTHS));
  const entries = new Map<string, BibEntry>();
  for (;;) {
    const at = text.indexOf("@", reader.pos);
    if (at < 0) break;
    reader.pos = at + 1;
    try {
      const type = reader.name().toLowerCase();
      reader.skipSpace();
      const open = reader.peek();
      if (open !== "{" && open !== "(") throw new Malformed();
      reader.pos++;
      if (type === "comment" || type === "preamble") {
        reader.braced();
        continue;
      }
      if (type === "string") {
        const macro = reader.name().toLowerCase();
        reader.expect("=");
        strings.set(macro, reader.value(strings));
        continue;
      }
      const entry = readEntry(reader, type, open === "{" ? "}" : ")", strings);
      if (!entries.has(entry.key)) entries.set(entry.key, entry);
    } catch (error) {
      if (!(error instanceof Malformed)) throw error;
      // Skipped; the search for the next entry starts after this "@".
      reader.pos = at + 1;
    }
  }
  return [...entries.values()];
}

function readEntry(
  reader: Reader,
  type: string,
  close: string,
  strings: Map<string, string>,
): BibEntry {
  reader.skipSpace();
  const keyEnd = reader.text.indexOf(",", reader.pos);
  if (keyEnd < 0) throw new Malformed();
  const key = reader.text.slice(reader.pos, keyEnd).trim();
  if (!key || /[\s{}"@]/.test(key)) throw new Malformed();
  reader.pos = keyEnd + 1;
  const fields = new Map<string, string>();
  for (;;) {
    reader.skipSpace();
    while (reader.peek() === ",") {
      reader.pos++;
      reader.skipSpace();
    }
    if (reader.peek() === close) {
      reader.pos++;
      break;
    }
    if (reader.done) throw new Malformed();
    const field = reader.name().toLowerCase();
    reader.expect("=");
    const value = reader.value(strings);
    if (!fields.has(field)) fields.set(field, value);
  }
  return toEntry(key, type, fields);
}

function toEntry(key: string, type: string, fields: Map<string, string>): BibEntry {
  const entry: BibEntry = { key, type };
  const title = fields.get("title");
  if (title) entry.title = cleanText(title);
  const author = fields.get("author");
  if (author) {
    const authors = splitAuthors(author);
    if (authors.length) entry.authors = authors;
  }
  const year = /\d{4}/.exec(fields.get("year") ?? fields.get("date") ?? "");
  if (year) entry.year = Number(year[0]);
  const doi = normaliseDoi(fields.get("doi") ?? "");
  if (doi) entry.doi = doi;
  const arxiv = arxivId(fields, doi);
  if (arxiv) entry.arxiv = arxiv;
  return entry;
}

const ACCENTS: Record<string, string> = {
  '"': "̈",
  "'": "́",
  "`": "̀",
  "^": "̂",
  "~": "̃",
  "=": "̄",
  ".": "̇",
  u: "̆",
  v: "̌",
  H: "̋",
  c: "̧",
  k: "̨",
};

const SYMBOLS: Record<string, string> = {
  ss: "ß",
  o: "ø",
  O: "Ø",
  ae: "æ",
  AE: "Æ",
  oe: "œ",
  OE: "Œ",
  aa: "å",
  AA: "Å",
  l: "ł",
  L: "Ł",
  i: "ı",
};

/** LaTeX markup to plain text: accents to Unicode, braces and commands removed. */
export function cleanText(value: string): string {
  return value
    .replace(
      /\\(["'`^~=.uvHck])\s*(?:\{\s*(\\?[A-Za-z])\s*\}|(\\?[A-Za-z]))/g,
      (_, accent: string, braced?: string, bare?: string) => {
        const letter = (braced ?? bare ?? "").replace("\\i", "i").replace("\\j", "j");
        return letter + ACCENTS[accent];
      },
    )
    .replace(/\\(ss|ae|AE|oe|OE|aa|AA|[oOlLi])(?![A-Za-z])\s*/g, (_, name: string) => SYMBOLS[name] ?? name)
    .replace(/\\([&%$#_{}])/g, "$1")
    .replace(/---/g, "—")
    .replace(/--/g, "–")
    .replace(/~/g, " ")
    .replace(/\\[A-Za-z]+\s*/g, "")
    .replace(/[{}]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .normalize("NFC");
}

/** Splits on "and" outside braces; "Last, First" becomes "First Last". */
function splitAuthors(value: string): string[] {
  const names: string[] = [];
  let depth = 0;
  let start = 0;
  for (let i = 0; i < value.length; i++) {
    const char = value.charAt(i);
    if (char === "{") depth++;
    else if (char === "}") depth--;
    else if (depth === 0 && /\s/.test(char)) {
      const match = /^\s+and\s+/i.exec(value.slice(i));
      if (match) {
        names.push(value.slice(start, i));
        i += match[0].length - 1;
        start = i + 1;
      }
    }
  }
  names.push(value.slice(start));
  return names
    .map((name) => {
      const parts = name.split(",");
      const ordered = parts.length > 1 ? `${parts.slice(1).join(" ")} ${parts[0]}` : name;
      return cleanText(ordered);
    })
    .filter((name) => name && name.toLowerCase() !== "others");
}

export function normaliseDoi(value: string): string | undefined {
  const doi = value
    .trim()
    .replace(/^(?:https?:\/\/)?(?:dx\.)?doi\.org\//i, "")
    .replace(/^doi:\s*/i, "")
    .toLowerCase();
  return /^10\.\d{4,9}\/\S+$/.test(doi) ? doi : undefined;
}

const ARXIV = /(\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?\/\d{7})(?:v\d+)?/i;

function arxivId(fields: Map<string, string>, doi?: string): string | undefined {
  const prefix = (fields.get("archiveprefix") ?? fields.get("eprinttype") ?? "").toLowerCase();
  const candidates = [
    prefix === "arxiv" ? fields.get("eprint") : undefined,
    fields.get("arxiv"),
    doi?.startsWith("10.48550/arxiv.") ? doi.slice("10.48550/arxiv.".length) : undefined,
    /arxiv\.org\/(?:abs|pdf)\/([^\s?#]+)/i.exec(fields.get("url") ?? "")?.[1],
  ];
  for (const candidate of candidates) {
    const match = candidate ? ARXIV.exec(candidate.trim()) : null;
    if (match) return match[1];
  }
  return undefined;
}
