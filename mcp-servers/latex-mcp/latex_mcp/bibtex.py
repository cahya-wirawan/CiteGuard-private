"""BibTeX entries (TDD §4.1, `resolve_bibtex_key`).

A small parser for what reference managers write: `@type{key, field = value}`
with braced, quoted, numeric and `@string` macro values joined by `#`.
`@comment` and `@preamble` are skipped, and a malformed entry is skipped up to
the next `@` instead of failing the whole file.
"""

import re
from dataclasses import dataclass

from latex_mcp.latex import latex_to_text

MONTHS = {
    m: m.capitalize()
    for m in ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
}
ARXIV_ID = re.compile(r"(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?", re.IGNORECASE)


@dataclass
class RawEntry:
    entry_type: str
    key: str
    fields: dict[str, str]


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.i = 0
        self.macros: dict[str, str] = dict(MONTHS)

    def entries(self) -> list[RawEntry]:
        found: list[RawEntry] = []
        while (at := self.text.find("@", self.i)) >= 0:
            self.i = at + 1
            try:
                entry = self._entry()
            except _Malformed:
                self.i = at + 1  # resume at the next "@", not where the error was found
                continue
            if entry is not None:
                found.append(entry)
        return found

    def _skip_space(self) -> None:
        while self.i < len(self.text) and self.text[self.i] in " \t\r\n":
            self.i += 1

    def _name(self) -> str:
        self._skip_space()
        match = re.compile(r"[A-Za-z0-9_\-:.+/]+").match(self.text, self.i)
        if match is None:
            raise _Malformed
        self.i = match.end()
        return match.group(0)

    def _expect(self, chars: str) -> str:
        self._skip_space()
        if self.i >= len(self.text) or self.text[self.i] not in chars:
            raise _Malformed
        self.i += 1
        return self.text[self.i - 1]

    def _balanced(self, open_char: str, close_char: str) -> str:
        """Content up to the matching close character; self.i is just past the open one."""
        depth, start = 1, self.i
        while self.i < len(self.text):
            c = self.text[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == open_char:
                depth += 1
            elif c == close_char:
                depth -= 1
                if depth == 0:
                    self.i += 1
                    return self.text[start : self.i - 1]
            self.i += 1
        raise _Malformed

    def _value(self) -> str:
        parts: list[str] = []
        while True:
            self._skip_space()
            if self.i >= len(self.text):
                raise _Malformed
            c = self.text[self.i]
            if c == "{":
                self.i += 1
                parts.append(self._balanced("{", "}"))
            elif c == '"':
                self.i += 1
                parts.append(self._quoted())
            else:
                name = self._name()
                parts.append(self.macros.get(name.lower(), name))
            self._skip_space()
            if self.i < len(self.text) and self.text[self.i] == "#":
                self.i += 1
                continue
            return "".join(parts)

    def _quoted(self) -> str:
        depth, start = 0, self.i
        while self.i < len(self.text):
            c = self.text[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == '"' and depth == 0:
                self.i += 1
                return self.text[start : self.i - 1]
            self.i += 1
        raise _Malformed

    def _fields(self, close: str) -> dict[str, str]:
        fields: dict[str, str] = {}
        while True:
            self._skip_space()
            if self.i < len(self.text) and self.text[self.i] == close:
                self.i += 1
                return fields
            name = self._name().lower()
            self._expect("=")
            fields[name] = self._value()
            if self._expect("," + close) == close:
                return fields

    def _entry(self) -> RawEntry | None:
        entry_type = self._name().lower()
        close = {"{": "}", "(": ")"}[self._expect("{(")]
        if entry_type in ("comment", "preamble"):
            self._balanced("{" if close == "}" else "(", close)
            return None
        if entry_type == "string":
            for name, value in self._fields(close).items():
                self.macros[name] = value
            return None
        self._skip_space()
        key_end = self.text.find(",", self.i)
        if key_end < 0:
            raise _Malformed
        key = self.text[self.i : key_end].strip()
        if not key or any(c in key for c in " \t\n{}"):
            raise _Malformed
        self.i = key_end + 1
        return RawEntry(entry_type, key, self._fields(close))


class _Malformed(Exception):
    pass


def parse(text: str) -> dict[str, RawEntry]:
    """Entries by key; on a duplicate key the first entry wins, as in BibTeX."""
    entries: dict[str, RawEntry] = {}
    for entry in _Parser(text).entries():
        entries.setdefault(entry.key, entry)
    return entries


def find(entries: dict[str, RawEntry], key: str) -> RawEntry | None:
    """Exact key first; otherwise a case-insensitive match if there is exactly one."""
    if key in entries:
        return entries[key]
    matches = [e for k, e in entries.items() if k.lower() == key.lower()]
    return matches[0] if len(matches) == 1 else None


def _split_authors(value: str) -> list[str]:
    names, depth, start = [], 0, 0
    for match in re.finditer(r"[{}]|\s+and\s+", value):
        token = match.group(0)
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
        elif depth == 0:
            names.append(value[start : match.start()])
            start = match.end()
    names.append(value[start:])
    return [n.strip() for n in names if n.strip()]


def authors(entry: RawEntry) -> list[str]:
    """`First Last` per author; `Last, First` and `Last, Jr, First` are reordered."""
    result = []
    for name in _split_authors(entry.fields.get("author", "")):
        if name.lower() == "others":
            continue
        parts = [p.strip() for p in name.split(",")]
        ordered = parts if len(parts) == 1 else [parts[-1], parts[0], *parts[1:-1]]
        result.append(latex_to_text(" ".join(p for p in ordered if p)))
    return result


def year(entry: RawEntry) -> int | None:
    match = re.search(r"\d{4}", entry.fields.get("year") or entry.fields.get("date", ""))
    return int(match.group(0)) if match else None


def doi(entry: RawEntry) -> str | None:
    value = entry.fields.get("doi", "").strip()
    value = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", value, flags=re.IGNORECASE)
    return value.lower() or None


def _group(pattern: str, value: str) -> str:
    match = re.search(pattern, value, re.IGNORECASE)
    return match.group(1) if match else ""


def arxiv_id(entry: RawEntry) -> str | None:
    fields = entry.fields
    archive = (fields.get("archiveprefix") or fields.get("eprinttype") or "").lower()
    candidates = [
        fields.get("eprint", "") if archive == "arxiv" else "",
        fields.get("arxiv", ""),
        _group(r"10\.48550/arxiv\.(\S+)", fields.get("doi", "")),
        _group(r"arxiv\.org/(?:abs|pdf)/(\S+?)(?:\.pdf)?/?$", fields.get("url", "")),
    ]
    for candidate in candidates:
        match = ARXIV_ID.fullmatch(re.sub(r"^arxiv:", "", candidate.strip(), flags=re.I))
        if match:
            return match.group(1)
    return None


def pdf_path(entry: RawEntry) -> str | None:
    """The first PDF in a reference manager's `file` field, e.g. JabRef's
    `:papers/x.pdf:PDF` or a plain `papers/x.pdf`."""
    for item in entry.fields.get("file", "").split(";"):
        parts = item.split(":")
        candidates = [parts[1]] if len(parts) == 3 else [item]
        for candidate in candidates:
            if candidate.strip().lower().endswith(".pdf"):
                return candidate.strip()
    return None
