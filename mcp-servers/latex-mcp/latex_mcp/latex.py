"""LaTeX to sentences with exact source line numbers (TDD §4.1, `parse_latex_section`).

The scanner walks the source once and emits plain text, remembering for every
emitted character the source line it came from. On that stream it then splits
paragraphs into sentences, so each sentence knows its first and last line.

- Comments are removed (`%` to the end of the line; `\\%` is a percent sign). A
  trailing comment counts as a line break, not as TeX's line join.
- Styling macros (`\\textbf`, `\\emph`, …) are unwrapped; layout macros
  (`\\label`, `\\vspace`, …) are dropped; non-prose environments (math, tables,
  verbatim, TikZ) are skipped; footnotes stay in place in parentheses.
- Every citation command (`\\cite`, `\\citep`, `\\citet`, starred forms, natbib and
  biblatex variants, optional arguments) becomes `\\cite{key1,key2}` in the text,
  and its keys are reported in order.
- Headings (`\\part` to `\\subparagraph`) end the current sentence and set the
  section of the sentences that follow.
"""

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field

BREAK = "\x00"  # paragraph boundary in the emitted stream

HEADINGS = {
    "part": 0,
    "chapter": 1,
    "section": 2,
    "subsection": 3,
    "subsubsection": 4,
    "paragraph": 5,
    "subparagraph": 6,
}
CITES = {
    "cite", "citep", "citet", "citealt", "citealp", "citeauthor", "citeyear",
    "citeyearpar", "citetext", "parencite", "textcite", "autocite", "footcite",
    "smartcite", "supercite", "nocite",
}  # fmt: skip
REFS = {"ref", "eqref", "cref", "Cref", "autoref", "pageref", "nameref", "vref"}
UNWRAP = {
    "textbf", "textit", "emph", "texttt", "textsc", "textsf", "textrm", "textup",
    "textmd", "textnormal", "underline", "uline", "mbox", "text", "enquote", "hl",
    "textsuperscript", "textsubscript", "url", "caption", "num",
}  # fmt: skip
DROP_ONE_ARG = {
    "label", "includegraphics", "vspace", "hspace", "index", "bibliographystyle",
    "bibliography", "addbibresource", "input", "include", "usepackage", "documentclass",
    "pagestyle", "thispagestyle", "setlength", "glsadd",
}  # fmt: skip
DROP = {
    "centering", "noindent", "maketitle", "tableofcontents", "listoffigures",
    "listoftables", "clearpage", "newpage", "cleardoublepage", "small", "footnotesize",
    "scriptsize", "tiny", "large", "Large", "LARGE", "huge", "Huge", "normalsize",
    "bfseries", "itshape", "ttfamily", "medskip", "bigskip", "smallskip", "appendix",
    "hline", "toprule", "midrule", "bottomrule", "frontmatter", "mainmatter",
    "backmatter", "protect", "xspace", "printbibliography", "raggedright",
}  # fmt: skip
SKIP_ENVIRONMENTS = {
    "equation", "equation*", "align", "align*", "gather", "gather*", "multline",
    "multline*", "displaymath", "math", "eqnarray", "eqnarray*", "verbatim",
    "verbatim*", "lstlisting", "minted", "tikzpicture", "tabular", "tabular*",
    "tabularx", "longtable", "comment", "algorithmic", "thebibliography",
}  # fmt: skip
SYMBOLS = {
    "ldots": "…", "dots": "…", "textendash": "–", "textemdash": "—", "percent": "%",
    "LaTeX": "LaTeX", "TeX": "TeX", "ss": "ß", "o": "ø", "O": "Ø", "aa": "å",
    "AA": "Å", "ae": "æ", "AE": "Æ", "oe": "œ", "OE": "Œ", "l": "ł", "L": "Ł",
    "i": "ı", "times": "×", "pm": "±", "textasciitilde": "~", "textbackslash": "\\",
    "textless": "<", "textgreater": ">", "degree": "°", "textdegree": "°",
}  # fmt: skip
SYMBOL_ACCENTS = {
    '"': "\u0308", "'": "\u0301", "`": "\u0300", "^": "\u0302", "~": "\u0303",
    "=": "\u0304", ".": "\u0307",
}  # fmt: skip
LETTER_ACCENTS = {
    "c": "\u0327", "u": "\u0306", "v": "\u030c", "H": "\u030b", "k": "\u0328", "r": "\u030a",
}  # fmt: skip

# A full stop after one of these does not end a sentence.
ABBREVIATIONS = {
    "al", "e.g", "i.e", "fig", "figs", "eq", "eqs", "sec", "secs", "tab", "cf", "vs",
    "etc", "approx", "resp", "no", "nos", "vol", "pp", "p", "ch", "chap", "dr", "prof",
    "mr", "ms", "st", "ref", "refs", "def", "thm", "lem", "app", "e.t.c",
}  # fmt: skip
SENTENCE_END = re.compile(r"[.!?][\"')\]]*\s+(?=[\"(\[]?[A-Z0-9\\])")
CITE_MARKER = re.compile(r"\\cite\{([^}]*)\}")


@dataclass
class Heading:
    position: int  # index in the emitted stream
    level: int
    title: str
    line: int


@dataclass
class Sentence:
    text: str
    line_start: int
    line_end: int
    cite_keys: list[str]
    sections: list[str] = field(default_factory=list)  # outermost first


class _Scanner:
    def __init__(self, source: str) -> None:
        self.src = source
        self.line_starts = [0] + [i + 1 for i, c in enumerate(source) if c == "\n"]
        self.chars: list[str] = []
        self.lines: list[int] = []
        self.headings: list[Heading] = []

    def line(self, position: int) -> int:
        return bisect_right(self.line_starts, position)

    def emit(self, text: str, position: int) -> None:
        line = self.line(position)
        self.chars.extend(text)
        self.lines.extend([line] * len(text))

    def run(self, i: int, end: int) -> None:
        src = self.src
        while i < end:
            c = src[i]
            if c == "%":
                i = self._skip_comment(i, end)
            elif c == "\\":
                i = self._command(i, end)
            elif c in "{}$&":
                if c == "&":
                    self.emit(" ", i)
                i += 1
            elif c == "~":
                self.emit(" ", i)
                i += 1
            elif c == "\n":
                k = i + 1
                while k < end and src[k] in " \t\r":
                    k += 1
                if k < end and src[k] == "\n":  # a blank line ends the paragraph
                    self.emit(BREAK, i)
                    while k < end and src[k] in " \t\r\n":
                        k += 1
                    i = k
                else:
                    self.emit(" ", i)
                    i += 1
            elif src.startswith("``", i) or src.startswith("''", i):
                self.emit('"', i)
                i += 2
            else:
                self.emit(c, i)
                i += 1

    def _skip_comment(self, i: int, end: int) -> int:
        """Skip to the end of the line. Unlike TeX, a trailing comment does not join
        its line to the next: `sentence.% note` is usually meant to end a sentence.
        A full-line comment disappears with its line, so it does not split a
        paragraph."""
        newline = self.src.find("\n", i, end)
        if newline < 0:
            return end
        line_start = self.line_starts[self.line(i) - 1]
        return newline if self.src[line_start:i].strip() else newline + 1

    def _group(self, k: int, end: int) -> tuple[int, int, int]:
        """The content range of the next argument and the position after it."""
        src = self.src
        while k < end and src[k] in " \t\r\n":
            k += 1
        if k >= end:
            return end, end, end
        if src[k] != "{":
            if src[k] == "\\":  # an unbraced command argument
                j = k + 1
                while j < end and src[j].isalpha():
                    j += 1
                return k, max(j, k + 2), max(j, k + 2)
            return k, k + 1, k + 1
        depth, j = 0, k
        while j < end:
            if src[j] == "\\":
                j += 2
                continue
            if src[j] == "{":
                depth += 1
            elif src[j] == "}":
                depth -= 1
                if depth == 0:
                    return k + 1, j, j + 1
            j += 1
        return k + 1, end, end

    def _optional(self, k: int, end: int) -> tuple[tuple[int, int] | None, int]:
        src = self.src
        j = k
        while j < end and src[j] in " \t":
            j += 1
        if j >= end or src[j] != "[":
            return None, k
        depth, m = 0, j
        while m < end:
            if src[m] == "\\":
                m += 2
                continue
            if src[m] in "[{":
                depth += 1
            elif src[m] in "]}":
                depth -= 1
                if depth == 0:
                    return (j + 1, m), m + 1
            m += 1
        return (j + 1, end), end

    def plain(self, start: int, end: int) -> str:
        sub = _Scanner(self.src)
        sub.line_starts = self.line_starts
        sub.run(start, end)
        return " ".join("".join(sub.chars).replace(BREAK, " ").split())

    def _command(self, i: int, end: int) -> int:
        src = self.src
        j = i + 1
        if j >= end:
            return end
        if not src[j].isalpha():
            symbol, k = src[j], j + 1
            if symbol in "%&$#_{}":
                self.emit(symbol, i)
            elif symbol == "\\":
                self.emit(" ", i)
                _, k = self._optional(k, end)
            elif symbol in ",;: ":
                self.emit(" ", i)
            elif symbol == "[":  # display math is not prose
                close = src.find("\\]", k, end)
                return end if close < 0 else close + 2
            elif symbol in SYMBOL_ACCENTS:
                return self._accent(SYMBOL_ACCENTS[symbol], i, k, end)
            elif symbol not in "!()/-@":
                self.emit(symbol, i)
            return k
        k = j
        while k < end and src[k].isalpha():
            k += 1
        name = src[j:k]
        if k < end and src[k] == "*":
            k += 1

        if name in ("begin", "end"):
            a, b, after = self._group(k, end)
            environment = src[a:b].strip()
            self.emit(BREAK, i)
            if name == "begin" and environment in SKIP_ENVIRONMENTS:
                close = src.find(f"\\end{{{environment}}}", after, end)
                return end if close < 0 else close + len(environment) + 6
            if name == "begin":
                _, after = self._optional(after, end)
            return after
        if name in HEADINGS:
            _, k = self._optional(k, end)
            a, b, after = self._group(k, end)
            self.emit(BREAK, i)
            self.headings.append(
                Heading(len(self.chars), HEADINGS[name], self.plain(a, b), self.line(i))
            )
            return after
        if name in CITES:
            first, k = self._optional(k, end)
            if first is not None:
                _, k = self._optional(k, end)
            a, b, after = self._group(k, end)
            keys = [key.strip() for key in src[a:b].split(",") if key.strip()]
            self.emit(f"\\cite{{{','.join(keys)}}}", i)
            return after
        if name in REFS:
            a, b, after = self._group(k, end)
            self.emit(f"[{src[a:b].strip()}]", i)
            return after
        if name == "footnote":
            _, k = self._optional(k, end)
            a, b, after = self._group(k, end)
            self.emit(" (", i)
            self.run(a, b)
            self.emit(")", b)
            return after
        if name in UNWRAP:
            _, k = self._optional(k, end)
            a, b, after = self._group(k, end)
            self.run(a, b)
            return after
        if name == "href":
            _, _, k = self._group(k, end)
            a, b, after = self._group(k, end)
            self.run(a, b)
            return after
        if name in ("SI", "qty"):
            _, k = self._optional(k, end)
            a, b, k = self._group(k, end)
            u, v, after = self._group(k, end)
            self.emit(src[a:b].strip(), a)
            unit = self.plain(u, v)
            self.emit(unit if unit == "%" else f" {unit}", u)
            return after
        if name == "item":
            self.emit(BREAK, i)
            label, after = self._optional(k, end)
            if label is not None:
                self.run(*label)
                self.emit(" ", label[1])
            return after
        if name == "par":
            self.emit(BREAK, i)
            return k
        if name in DROP_ONE_ARG:
            _, k = self._optional(k, end)
            return self._group(k, end)[2]
        if name in DROP:
            return k
        if name in LETTER_ACCENTS and k < end and src[k] in "{ ":
            return self._accent(LETTER_ACCENTS[name], i, k, end)
        if name in SYMBOLS:
            self.emit(SYMBOLS[name], i)
            return k
        self.emit(src[i:k], i)  # unknown: keep it visible
        return k

    def _accent(self, mark: str, i: int, k: int, end: int) -> int:
        a, b, after = self._group(k, end)
        base = self.plain(a, b) or " "
        self.emit(unicodedata.normalize("NFC", base[0] + mark) + base[1:], i)
        return after


def latex_to_text(source: str) -> str:
    """A LaTeX fragment as plain text on one line (used for BibTeX fields)."""
    scanner = _Scanner(source)
    scanner.run(0, len(source))
    return " ".join("".join(scanner.chars).replace(BREAK, " ").split())


def _body(source: str) -> tuple[int, int]:
    begin = source.find("\\begin{document}")
    start = 0 if begin < 0 else begin + len("\\begin{document}")
    stop = source.find("\\end{document}", start)
    return start, len(source) if stop < 0 else stop


def _ends_sentence(text: str, period: int) -> bool:
    if text[period] != ".":
        return True
    word = re.search(r"(\S+)$", text[:period])
    if word is None:
        return True
    token = word.group(1).lstrip("([\"'").lower()
    return not (token in ABBREVIATIONS or re.fullmatch(r"[a-z]", token))


def sentences(source: str) -> list[Sentence]:
    scanner = _Scanner(source)
    scanner.run(*_body(source))
    chars, lines = scanner.chars, scanner.lines
    result: list[Sentence] = []

    def add(start: int, stop: int) -> None:
        while start < stop and chars[start] in " \t\r\n":
            start += 1
        while stop > start and chars[stop - 1] in " \t\r\n":
            stop -= 1
        text = " ".join("".join(chars[start:stop]).split())
        text = re.sub(r"\s+([.,;:!?)])", r"\1", text).replace("( ", "(")
        if not any(c.isalnum() for c in CITE_MARKER.sub("", text)):
            return
        keys: list[str] = []
        for match in CITE_MARKER.finditer(text):
            keys += [key for key in match.group(1).split(",") if key not in keys]
        stack: list[Heading] = []
        for heading in scanner.headings:
            if heading.position > start:
                break
            while stack and stack[-1].level >= heading.level:
                stack.pop()
            stack.append(heading)
        result.append(Sentence(text, lines[start], lines[stop - 1], keys, [h.title for h in stack]))

    paragraph_start = 0
    for index in [*(i for i, c in enumerate(chars) if c == BREAK), len(chars)]:
        paragraph = "".join(chars[paragraph_start:index])
        sentence_start = 0
        for match in SENTENCE_END.finditer(paragraph):
            if _ends_sentence(paragraph, match.start()):
                end_of_punctuation = (
                    match.end() - len(match.group(0)) + len(match.group(0).rstrip())
                )
                add(paragraph_start + sentence_start, paragraph_start + end_of_punctuation)
                sentence_start = match.end()
        add(paragraph_start + sentence_start, index)
        paragraph_start = index + 1
    return result


def heading_titles(source: str) -> list[str]:
    scanner = _Scanner(source)
    scanner.run(*_body(source))
    return [h.title for h in scanner.headings]
