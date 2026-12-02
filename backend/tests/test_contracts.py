"""The backend and the shared contracts agree (W1-07)."""

from typing import get_args

from app.db.models import VerdictStatus
from citeguard_contracts import EntailmentStatus


def test_stored_verdict_statuses_are_the_contract_statuses() -> None:
    # claim_audits.status has a CHECK constraint built from VerdictStatus.
    assert set(get_args(VerdictStatus)) == {status.value for status in EntailmentStatus}
