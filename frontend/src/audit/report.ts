/* The audit report, `GET /api/v1/audits/{run_id}/report` (TDD §7.1).

   These types mirror the Pydantic models in `citeguard_contracts.reports` (and
   the `EvidenceCitation` and `CandidateCitation` they use).
   `contracts/tests/test_frontend_types.py` fails when a field name, a field's
   nullability or a set of literal values here differs from the models, so change
   both in the same pull request. Every field is present in the JSON, including
   the nullable ones, so none is optional here. */

export type EntailmentStatus = "SUPPORTED" | "PARTIALLY_SUPPORTED" | "CONTRADICTED" | "NOT_FOUND";

export type AuditRunStatus = "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED";

export type ReviewState = "PENDING" | "ACCEPTED" | "DISMISSED";

export type CitationSource = "openalex" | "semantic_scholar" | "arxiv";

export type AblationProfile =
  | "full"
  | "mono"
  | "free-json"
  | "dense-only"
  | "no-cache"
  | "unsanitized";

export interface EvidenceCitation {
  doc_sha256: string;
  cite_key: string;
  page_number: number;
  chunk_id: string;
}

export interface CandidateCitation {
  source: CitationSource;
  title: string;
  authors: string[];
  year: number | null;
  doi: string | null;
  arxiv_id: string | null;
  cite_key: string | null;
  relevance: number;
}

export interface ReportPatch {
  patch_id: string;
  file_path: string | null;
  line_start: number;
  line_end: number;
  unified_diff: string | null;
  candidate_citations: CandidateCitation[];
  rationale: string;
  review_state: ReviewState;
  reviewed_at: string | null;
  remembered: boolean;
}

export interface ReportSuppression {
  memory_id: string;
  remembered_at: string;
}

export interface ReportClaim {
  claim_id: string;
  claim_text: string;
  cite_key: string;
  line_start: number;
  line_end: number;
  status: EntailmentStatus;
  confidence: number;
  exact_source_quote: string | null;
  evidence_ref: EvidenceCitation | null;
  numeric_mismatch: string | null;
  graph_conflict_detected: boolean;
  reasoning: string;
  cache_hit: boolean;
  ungrounded: boolean;
  ungrounded_reason: string | null;
  suppressed_by: ReportSuppression | null;
  patch: ReportPatch | null;
}

export interface RunSummary {
  claims_total: number;
  claims_dropped: number;
  cache_hits: number;
  patches: number;
  ungrounded: number;
  suppressed: number;
  statuses: Partial<Record<EntailmentStatus, number>>;
  seconds: number;
}

export interface AuditReport {
  run_id: string;
  project_id: string;
  status: AuditRunStatus;
  file_path: string;
  section_heading: string | null;
  ablation_profile: AblationProfile;
  trace_id: string | null;
  trace_url: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  summary: RunSummary | null;
  error: string | null;
  claims: ReportClaim[];
}
