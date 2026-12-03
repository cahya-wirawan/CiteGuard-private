"""Quote matching for the evaluator (EVALUATION.md, "Metrics").

The normalisation is defined once, in `citeguard_contracts.quotes`, and used by
both `quote_verifier` and the evaluator, so quote groundedness is measured with
exactly the rule the system applies. Import it from here or from there; never
write a second one.
"""

from citeguard_contracts.quotes import normalize_quote, quote_occurs_in

__all__ = ["normalize_quote", "quote_occurs_in"]
