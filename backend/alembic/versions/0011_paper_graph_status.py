"""A paper's knowledge graph is built after its chunks (TDD §5.0, §6.1): the ingest
worker marks the paper `INDEXED` as soon as it is searchable and builds the graph
from a second message. `graph_status` says where that is: `PENDING`, `READY`, or
`FAILED` with a short reason in `graph_error`.

Papers indexed before this revision had their graph built first, so an `INDEXED`
paper starts as `READY`.

Revision ID: 0011
Revises: 0010
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "papers",
        sa.Column("graph_status", sa.Text(), server_default=sa.text("'PENDING'"), nullable=False),
    )
    op.add_column("papers", sa.Column("graph_error", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_papers_graph_status"),
        "papers",
        "graph_status IN ('PENDING', 'READY', 'FAILED')",
    )
    op.execute("UPDATE papers SET graph_status = 'READY' WHERE ingest_status = 'INDEXED'")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_papers_graph_status"), "papers", type_="check")
    op.drop_column("papers", "graph_error")
    op.drop_column("papers", "graph_status")
