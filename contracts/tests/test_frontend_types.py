"""The frontend's report, graph and progress-event types (`frontend/src/audit/report.ts`,
`graph.ts` and `events.ts`) match the contract.

The TypeScript interfaces are written by hand. This test reads them and checks,
per model, that the field names, which fields are nullable and the sets of
literal values are those of the Pydantic models, so a contract change that is not
carried over to the frontend fails here.
"""

import re
import types
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

import pytest
from citeguard_contracts import (
    AuditReport,
    ReportClaim,
    ReportPatch,
    ReportSuppression,
    RunSummary,
)
from citeguard_contracts.ablation import AblationProfile
from citeguard_contracts.events import (
    AgentStep,
    CacheHit,
    ClaimExtracted,
    PatchReady,
    PipelineStep,
    RunCompleted,
    RunFailed,
    VerdictReady,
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
from citeguard_contracts.reports import AuditRunStatus, ReviewState
from citeguard_contracts.tools import CandidateCitation, Source
from citeguard_contracts.verdict import EntailmentStatus, EvidenceCitation
from pydantic import BaseModel

AUDIT = Path(__file__).resolve().parents[2] / "frontend/src/audit"
TYPES = [AUDIT / "report.ts", AUDIT / "graph.ts", AUDIT / "events.ts"]

EVENTS: list[type[BaseModel]] = [
    ClaimExtracted,
    AgentStep,
    CacheHit,
    VerdictReady,
    PatchReady,
    RunCompleted,
    RunFailed,
]

INTERFACES: dict[str, type[BaseModel]] = {
    "EvidenceCitation": EvidenceCitation,
    "CandidateCitation": CandidateCitation,
    "ReportPatch": ReportPatch,
    "ReportSuppression": ReportSuppression,
    "ReportClaim": ReportClaim,
    "RunSummary": RunSummary,
    "AuditReport": AuditReport,
    "GraphNode": GraphNode,
    "GraphEdge": GraphEdge,
    "ClaimLineage": ClaimLineage,
    "ProjectGraph": ProjectGraph,
    **{event.__name__: event for event in EVENTS},
}

ALIASES: dict[str, Any] = {
    "EntailmentStatus": EntailmentStatus,
    "AuditRunStatus": AuditRunStatus,
    "ReviewState": ReviewState,
    "CitationSource": Source,
    "AblationProfile": AblationProfile,
    "GraphNodeKind": GraphNodeKind,
    "GraphEdgeRelation": GraphEdgeRelation,
    "ExplorerRelation": ExplorerRelation,
    "PipelineStep": PipelineStep,
    "ProgressEventType": Literal[tuple(e.model_fields["type"].default for e in EVENTS)],
}


def source() -> str:
    return "\n".join(path.read_text() for path in TYPES)


def interfaces() -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for name, body in re.findall(r"export interface (\w+) \{\n(.*?)\n\}", source(), re.DOTALL):
        fields: dict[str, str] = {}
        for line in body.splitlines():
            match = re.fullmatch(r"  (\w+)(\??): (.+);", line)
            assert match, f"{name}: cannot read {line!r}"
            assert not match[2], f"{name}.{match[1]} is optional; every field is in the JSON"
            fields[match[1]] = match[3]
        found[name] = fields
    return found


def literal_values(annotation: Any) -> set[str]:
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return {str(member.value) for member in annotation}
    assert get_origin(annotation) is Literal
    return {str(value) for value in get_args(annotation)}


def nullable(annotation: Any) -> bool:
    return get_origin(annotation) in (Union, types.UnionType) and type(None) in get_args(annotation)


def test_every_model_has_an_interface() -> None:
    assert set(interfaces()) == set(INTERFACES)


@pytest.mark.parametrize("name", INTERFACES)
def test_fields_and_nullability_match(name: str) -> None:
    model = INTERFACES[name]
    fields = interfaces()[name]
    assert set(fields) == set(model.model_fields), name
    for field, info in model.model_fields.items():
        assert nullable(info.annotation) == fields[field].endswith("| null"), f"{name}.{field}"


@pytest.mark.parametrize("name", ALIASES)
def test_literal_types_match(name: str) -> None:
    match = re.search(rf"export type {name} =(.*?);", source(), re.DOTALL)
    assert match, f"type {name} is missing"
    assert set(re.findall(r'"([^"]+)"', match[1])) == literal_values(ALIASES[name])
