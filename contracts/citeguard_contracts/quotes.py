"""Quote normalisation, shared by `quote_verifier` and the benchmark evaluator.

docs/EVALUATION.md ("Metrics") requires the two to use one function, so a quote
that `quote_verifier` accepts is a quote the evaluator counts as grounded. The
rules, applied to both the quote and the text it is looked up in:

1. Invisible format characters (Unicode category Cf: zero-width spaces and
   joiners, soft hyphens, bidirectional controls, tag characters) are removed.
   `evidence_sanitizer` strips them before the judge sees the evidence, so a
   quote copied from sanitized evidence cannot contain them.
2. Unicode NFKC, which also expands the Latin ligatures (ﬁ → fi, ﬀ → ff).
3. A hyphen at a line break between two letters is removed (`exper-\\niment`
   becomes `experiment`).
4. Every run of whitespace becomes one space, and leading and trailing
   whitespace is dropped.

Case is preserved: `94.2% Accuracy` and `94.2% accuracy` are different quotes.
"""

import re
import unicodedata

_LINE_BREAK_HYPHEN = re.compile(r"(?<=[^\W\d_])-[ \t]*\r?\n\s*(?=[^\W\d_])")
_WHITESPACE = re.compile(r"\s+")


def _is_invisible(char: str) -> bool:
    return unicodedata.category(char) == "Cf"


def normalize_quote(text: str) -> str:
    """The normal form in which quotes are compared (see the module docstring)."""
    visible = "".join(char for char in text if not _is_invisible(char))
    composed = unicodedata.normalize("NFKC", visible)
    joined = _LINE_BREAK_HYPHEN.sub("", composed)
    return _WHITESPACE.sub(" ", joined).strip()


def quote_occurs_in(quote: str, text: str) -> bool:
    """True when `quote` occurs in `text` after both are normalised. An empty
    quote occurs nowhere, so it never counts as grounded."""
    needle = normalize_quote(quote)
    return bool(needle) and needle in normalize_quote(text)
