"""Schemas shared by the backend, the workers and the MCP servers (TDD §3.3, §4, §7.2).

Changing a field here changes a contract between tracks: see CONTRIBUTING.md,
"Changes that need more than one reviewer".
"""

from importlib.metadata import version

from citeguard_contracts.claims import ExtractedClaim, ExtractedClaimBatch
from citeguard_contracts.commands import IngestPaperRequested
from citeguard_contracts.events import (
    CacheHit,
    ClaimExtracted,
    PatchReady,
    ProgressEvent,
    RunCompleted,
    RunFailed,
    VerdictReady,
    is_terminal,
    parse_progress_event,
)
from citeguard_contracts.tools import (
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
    UnifiedDiff,
)
from citeguard_contracts.verdict import (
    ClaimVerificationVerdict,
    EntailmentStatus,
    EvidenceCitation,
)

__version__ = version("citeguard-contracts")

__all__ = [
    "BibEntry",
    "CacheHit",
    "CandidateCitation",
    "ChunkHit",
    "ClaimExtracted",
    "ClaimVerificationVerdict",
    "EntailmentStatus",
    "EvidenceCitation",
    "ExternalPaperRecord",
    "ExtractedClaim",
    "ExtractedClaimBatch",
    "GraphContext",
    "GraphEntity",
    "GraphRelation",
    "IndexStatus",
    "IngestPaperRequested",
    "PageText",
    "PatchReady",
    "ProgressEvent",
    "RawSegment",
    "RunCompleted",
    "RunFailed",
    "UnifiedDiff",
    "VerdictReady",
    "is_terminal",
    "parse_progress_event",
]
