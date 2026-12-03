# Recorded audit data

Fictional data for frontend tests and for developing the workbench without a running backend (W2-15).

- `audit-report.json`: the answer of `GET /api/v1/audits/{run_id}/report` (`citeguard_contracts.AuditReport`, TDD §7.1) for a completed run over `related-work.tex`. It is recorded by `backend/tests/test_audits.py` from a run created through the API and audited by the real audit worker with scripted agents, with IDs and times replaced by fixed values. It covers each case the report has: a cache hit, an ungrounded verdict, a numeric contradiction with a diff, a claim with a knowledge-graph conflict, and a missing paper with a citation-only patch (`unified_diff: null`).
- `claim-lineage.json`: the answer of `GET /api/v1/audits/{run_id}/claims/{claim_id}/lineage` (`citeguard_contracts.ClaimLineage`) for each claim of that report, keyed by claim ID (W3-08). The same test seeds Neo4j with four fictional papers through the ingest worker's graph writer with scripted results (no model): lindqvist2021 (a dense retriever, 71.3% recall@10), novak2020 (TabQuote, 91.8 on QuoteBench), and marsh2022, which cites both and reports TabQuote at 89.5, so marsh2022 contradicts novak2020. dubois2023 is not in the graph.
- `project-graph.json`: the answer of `GET /api/v1/projects/{id}/graph` with all three relations over the same papers (`citeguard_contracts.ProjectGraph`), shown at `/dev/graph`.
- `related-work.tex`: the chapter the report refers to, a copy of latex-mcp's sample chapter (a test keeps the two identical). Claim lines are 1-based line numbers in this file.

Do not edit the JSON by hand. When the report contract or the scripted run changes, record it again from the repository root:

```bash
UPDATE_GOLDEN=1 uv run pytest backend/tests/test_audits.py
```

That test needs PostgreSQL, RabbitMQ and Neo4j (`docker compose up -d --wait`).
