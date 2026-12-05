"""Papers the ingest worker downloads (TDD §6.1, §7.1, W4-01): `source_url`, the
https address of a PDF the author approved from a chapter's bibliography, and
`doc_sha256` nullable, because such a paper has no PDF until the worker has
downloaded it. Every row has one or the other.

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("papers", sa.Column("source_url", sa.Text(), nullable=True))
    op.alter_column("papers", "doc_sha256", existing_type=sa.Text(), nullable=True)
    op.create_check_constraint(
        op.f("ck_papers_doc_sha256_or_source_url"),
        "papers",
        "doc_sha256 IS NOT NULL OR source_url IS NOT NULL",
    )


def downgrade() -> None:
    # Papers whose PDF was never downloaded cannot keep a null hash.
    op.execute("DELETE FROM papers WHERE doc_sha256 IS NULL")
    op.drop_constraint(op.f("ck_papers_doc_sha256_or_source_url"), "papers", type_="check")
    op.alter_column("papers", "doc_sha256", existing_type=sa.Text(), nullable=False)
    op.drop_column("papers", "source_url")
