"""What an audit run was asked to audit (TDD §6.1, §7.1): the chapter, the
section, the bibliography and the ablation profile, so that the report of a run
that has not finished yet still says what it covers.

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A run created before this migration gets an empty path; new runs always
    # name their chapter, so the default is dropped again.
    op.add_column(
        "audit_runs",
        sa.Column("file_path", sa.Text(), server_default=sa.text("''"), nullable=False),
    )
    op.alter_column("audit_runs", "file_path", server_default=None)
    op.add_column("audit_runs", sa.Column("section_heading", sa.Text(), nullable=True))
    op.add_column("audit_runs", sa.Column("bib_path", sa.Text(), nullable=True))
    op.add_column(
        "audit_runs",
        sa.Column("ablation_profile", sa.Text(), server_default=sa.text("'full'"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("audit_runs", "ablation_profile")
    op.drop_column("audit_runs", "bib_path")
    op.drop_column("audit_runs", "section_heading")
    op.drop_column("audit_runs", "file_path")
