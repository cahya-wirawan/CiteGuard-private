"""Command messages on `citeguard.commands` (TDD §7.2)."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from citeguard_contracts import IngestPaperRequested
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
    ],
)
def test_invalid_commands_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        IngestPaperRequested(**fields(**overrides))
