"""Command messages on `citeguard.commands` (TDD §7.2)."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from citeguard_contracts import AblationProfile, AuditChapterRequested, IngestPaperRequested
from pydantic import ValidationError

PROJECT = uuid.UUID("0190d6f2-0000-7000-8000-000000000001")
PAPER = uuid.UUID("0190d6f2-0000-7000-8000-000000000002")


def fields(**overrides: Any) -> dict[str, Any]:
    return {
        "paper_id": PAPER,
        "project_id": PROJECT,
        "lightrag_workspace": f"p{PROJECT.hex}",
        "cite_key": "vaswani2017attention",
        "pdf_path": f"{PROJECT}/{PAPER}.pdf",
        "doc_sha256": "a" * 64,
        "requested_at": datetime(2026, 12, 3, tzinfo=UTC),
    } | overrides


def test_round_trip_through_json() -> None:
    command = IngestPaperRequested(**fields())
    body = command.model_dump_json().encode()
    assert IngestPaperRequested.model_validate_json(body) == command
    assert IngestPaperRequested.ROUTING_KEY == "ingest.paper.requested"
    assert "ROUTING_KEY" not in command.model_dump()


@pytest.mark.parametrize(
    "overrides",
    [
        {"pdf_path": "../etc/passwd"},
        {"pdf_path": f"/{PROJECT}/{PAPER}.pdf"},
        {"doc_sha256": "A" * 64},
        {"requested_at": datetime(2026, 12, 3)},  # naive
        {"unexpected": True},
        {"doc_sha256": None},  # neither a hash nor a source
        {"source_url": "https://arxiv.org/pdf/2105.01234"},  # both
        {"doc_sha256": None, "source_url": "http://arxiv.org/pdf/2105.01234"},
    ],
)
def test_invalid_commands_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        IngestPaperRequested(**fields(**overrides))


def test_a_download_carries_its_source_instead_of_a_hash() -> None:
    command = IngestPaperRequested(
        **fields(doc_sha256=None, source_url="https://arxiv.org/pdf/2105.01234")
    )
    assert IngestPaperRequested.model_validate_json(command.model_dump_json()) == command


RUN = uuid.UUID("0190d6f2-0000-7000-8000-000000000003")


def audit_fields(**overrides: Any) -> dict[str, Any]:
    return {
        "audit_run_id": RUN,
        "project_id": PROJECT,
        "file_path": "chapters/related-work.tex",
        "requested_at": datetime(2026, 12, 3, tzinfo=UTC),
    } | overrides


def test_audit_request_round_trip_and_defaults() -> None:
    command = AuditChapterRequested(**audit_fields(ablation_profile="dense-only"))
    body = command.model_dump_json().encode()
    assert AuditChapterRequested.model_validate_json(body) == command
    assert AuditChapterRequested.ROUTING_KEY == "audit.chapter.requested"
    assert command.ablation_profile is AblationProfile.DENSE_ONLY
    plain = AuditChapterRequested(**audit_fields())
    assert plain.ablation_profile is AblationProfile.FULL
    assert plain.section_heading is None and plain.bib_path is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"file_path": ""},
        {"ablation_profile": "fancy"},
        {"requested_at": datetime(2026, 12, 3)},  # naive
        {"unexpected": True},
    ],
)
def test_invalid_audit_requests_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AuditChapterRequested(**audit_fields(**overrides))
