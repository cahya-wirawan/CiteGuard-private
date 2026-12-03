"""Remembered exceptions in `author_memories` (TDD §6.4, W3-05).

"Remember this exception" on a dismissed patch writes a `SUPPRESSION` memory that
names the claim by its fingerprint, the claim cache key: the next audit marks a
finding on the same sentence, cite key and cited PDF as suppressed instead of
raising it again. A suppression is matched exactly, never by similarity, so it
has no embedding; the column becomes nullable and is required for the other
memory types only. One suppression per author, project and claim.

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("author_memories", "embedding", nullable=True)
    op.add_column("author_memories", sa.Column("claim_fingerprint", sa.Text(), nullable=True))
    op.add_column("author_memories", sa.Column("claim_audit_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_author_memories_claim_audit_id_claim_audits"),
        "author_memories",
        "claim_audits",
        ["claim_audit_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("ck_author_memories_suppression_names_a_claim"),
        "author_memories",
        "memory_type <> 'SUPPRESSION' OR claim_fingerprint IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_author_memories_rule_has_embedding"),
        "author_memories",
        "memory_type = 'SUPPRESSION' OR embedding IS NOT NULL",
    )
    op.create_index(
        "uq_author_memories_suppression",
        "author_memories",
        ["project_id", "user_id", "claim_fingerprint"],
        unique=True,
        postgresql_where=sa.text("memory_type = 'SUPPRESSION'"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM author_memories WHERE embedding IS NULL")
    op.drop_index("uq_author_memories_suppression", table_name="author_memories")
    op.drop_constraint(
        op.f("ck_author_memories_rule_has_embedding"), "author_memories", type_="check"
    )
    op.drop_constraint(
        op.f("ck_author_memories_suppression_names_a_claim"), "author_memories", type_="check"
    )
    op.drop_constraint(
        op.f("fk_author_memories_claim_audit_id_claim_audits"),
        "author_memories",
        type_="foreignkey",
    )
    op.drop_column("author_memories", "claim_audit_id")
    op.drop_column("author_memories", "claim_fingerprint")
    op.alter_column("author_memories", "embedding", nullable=False)
