"""The audit report (TDD §7.1) as the API returns it and the frontend reads it.

The report of a real run, through the API and the audit worker, is tested in
`backend/tests/test_audits.py`, which also records the frontend's fixture.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from citeguard_contracts import AuditReport, ReportClaim, ReportPatch, RunSummary
from pydantic import BaseModel, ValidationError

FIXTURE = Path(__file__).resolve().parents[2] / "frontend/src/test/fixtures/audit-report.json"


def fixture() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text())
    return data


@pytest.mark.parametrize("model", [AuditReport, ReportClaim, ReportPatch, RunSummary])
def test_schemas_forbid_unknown_fields(model: type[BaseModel]) -> None:
    assert model.model_json_schema()["additionalProperties"] is False


def test_the_recorded_report_round_trips() -> None:
    report = AuditReport.model_validate(fixture())
    assert json.loads(report.model_dump_json()) == fixture()


def test_an_unknown_field_is_refused() -> None:
    with pytest.raises(ValidationError, match="extra"):
        AuditReport.model_validate(fixture() | {"graph": {}})


def test_every_field_is_present_even_when_empty() -> None:
    """The frontend can rely on each key: none is left out of the JSON."""
    data = fixture()
    del data["claims"][0]["patch"]
    with pytest.raises(ValidationError, match="patch"):
        AuditReport.model_validate(data)
