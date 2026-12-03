Answer with one JSON object and nothing else, with exactly these fields:

```
{
  "claim_id": "<from the request>",
  "cite_key": "<from the request>",
  "status": "SUPPORTED" | "PARTIALLY_SUPPORTED" | "CONTRADICTED" | "NOT_FOUND",
  "exact_source_quote": "<verbatim passage text>" or null,
  "evidence_ref": {"doc_sha256": "<64 hex characters>", "cite_key": "<key>", "page_number": <integer>, "chunk_id": "<chunk_id>"} or null,
  "numeric_mismatch": "<thesis=… vs paper=…>" or null,
  "graph_conflict_detected": true | false,
  "reasoning": "<10 to 700 characters>",
  "confidence": <number from 0 to 1>
}
```
