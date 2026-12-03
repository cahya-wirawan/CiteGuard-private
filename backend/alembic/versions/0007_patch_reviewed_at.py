"""When the author reviewed a suggested revision patch (TDD §6.1, §7.1): set by
`PATCH /patches/{id}` when the patch is accepted or dismissed, cleared when the
review is undone.

Revision ID: 0007
Revises: 0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "revision_patches",
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("revision_patches", "reviewed_at")
