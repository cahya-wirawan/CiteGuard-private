"""Schemas shared by the backend, the workers and the MCP servers (TDD §3.3, §4, §7.2),
the audit report and the knowledge-graph views the API returns (§7.1),
the ablation profiles (§12) and the quote normalisation (docs/EVALUATION.md).
`citeguard_contracts.deployment` lists the development credentials that every
process refuses in production (§10.1).

Changing a field here changes a contract between tracks: see CONTRIBUTING.md,
"Changes that need more than one reviewer".
"""

from importlib.metadata import version

from citeguard_contracts.ablation import AblationProfile, Switches, parse_profile, switches
from citeguard_contracts.claims import ExtractedClaim, ExtractedClaimBatch
from citeguard_contracts.commands import (
    AuditChapterRequested,
    BuildPaperGraphRequested,
    IngestPaperRequested,
)
from citeguard_contracts.events import (
    AgentStep,
    CacheHit,
    ClaimExtracted,
    PatchReady,
    PipelineStep,
    ProgressEvent,
    RunCompleted,
    RunFailed,
    VerdictReady,
    is_terminal,
    parse_progress_event,
    progress_event_from_dict,
)
from citeguard_contracts.graph import (
    ClaimLineage,
    ExplorerRelation,
    GraphEdge,
    GraphEdgeRelation,
    GraphNode,
    GraphNodeKind,
    ProjectGraph,
)
from citeguard_contracts.patches import PatchDecision, RevisionPatch
from citeguard_contracts.quotes import normalize_quote, quote_occurs_in
from citeguard_contracts.reports import (
    AuditReport,
    AuditRunStatus,
    MemoryType,
    RememberedException,
    ReportClaim,
    ReportPatch,
    ReportSuppression,
    ReviewState,
    RunSummary,
)
from citeguard_contracts.tools import (
    PROJECT_HEADER,
    BibEntry,
    CandidateCitation,
    ChunkHit,
    ExternalPaperRecord,
    GraphContext,
    GraphEntity,
    GraphRelation,
    IndexStatus,
    PageText,
    RawSegment,
    SourceLines,
    UnifiedDiff,
)
from citeguard_contracts.verdict import (
    ClaimVerificationVerdict,
    EntailmentStatus,
    EvidenceCitation,
)

__version__ = version("citeguard-contracts")

__all__ = [
    "PROJECT_HEADER",
    "AblationProfile",
    "AuditChapterRequested",
    "AuditReport",
    "AuditRunStatus",
    "BibEntry",
    "BuildPaperGraphRequested",
    "AgentStep",
    "CacheHit",
    "CandidateCitation",
    "ClaimLineage",
    "ChunkHit",
    "ClaimExtracted",
    "ClaimVerificationVerdict",
    "EntailmentStatus",
    "EvidenceCitation",
    "ExplorerRelation",
    "ExternalPaperRecord",
    "ExtractedClaim",
    "ExtractedClaimBatch",
    "GraphContext",
    "GraphEdge",
    "GraphEdgeRelation",
    "GraphEntity",
    "GraphNode",
    "GraphNodeKind",
    "GraphRelation",
    "IndexStatus",
    "IngestPaperRequested",
    "PageText",
    "PatchDecision",
    "PatchReady",
    "PipelineStep",
    "ProjectGraph",
    "ProgressEvent",
    "RawSegment",
    "MemoryType",
    "RememberedException",
    "ReportClaim",
    "ReportPatch",
    "ReportSuppression",
    "ReviewState",
    "RevisionPatch",
    "RunCompleted",
    "RunFailed",
    "RunSummary",
    "SourceLines",
    "Switches",
    "UnifiedDiff",
    "VerdictReady",
    "is_terminal",
    "normalize_quote",
    "parse_profile",
    "parse_progress_event",
    "progress_event_from_dict",
    "quote_occurs_in",
    "switches",
]
