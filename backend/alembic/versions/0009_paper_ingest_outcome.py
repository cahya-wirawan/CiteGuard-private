"""What the corpus view shows about a paper's ingestion (TDD §6.1, §7.1, W3-07):
`page_count`, the PDF's pages, set when the paper becomes `INDEXED`, and
`ingest_error`, a short reason set when it becomes `FAILED`. Both are cleared
when the status changes again.

Revision ID: 0009
Revises: 0008
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("papers", sa.Column("page_count", sa.Integer(), nullable=True))
    op.add_column("papers", sa.Column("ingest_error", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("papers", "ingest_error")
    op.drop_column("papers", "page_count")
