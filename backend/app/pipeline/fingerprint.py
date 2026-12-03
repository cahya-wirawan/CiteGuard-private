"""The claim cache key (TDD §3.2, AGENTS.md "Claim cache key"):

    claim_fingerprint = sha256(norm_claim || cite_key || doc_sha256)

`norm_claim` is the claim text in the quote normal form (`normalize_quote`), so
re-wrapping or re-indenting a sentence keeps its cache entry while any change
of wording, of the cited key or of the cited PDF does not. The three parts are
joined with the ASCII unit separator, which none of them can contain, so two
different triples never produce the same input.
"""

import hashlib

from citeguard_contracts import normalize_quote

_SEPARATOR = "\x1f"


def normalize_claim(claim_text: str) -> str:
    return normalize_quote(claim_text)


def claim_fingerprint(claim_text: str, cite_key: str, doc_sha256: str) -> str:
    parts = (normalize_claim(claim_text), cite_key.strip(), doc_sha256.strip().lower())
    return hashlib.sha256(_SEPARATOR.join(parts).encode("utf-8")).hexdigest()
