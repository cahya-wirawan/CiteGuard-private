"""Application tables and indexes of TDD §6.1, in the `public` schema.

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# baai/bge-m3 (ADR 0001). Fixed here: a later change of the model is a new migration.
EMBEDDING_DIMENSIONS = 1024


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("auth_provider", sa.Text(), nullable=False),
        sa.Column("external_sub", sa.Text(), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "auth_provider IN ('dev_local', 'google')", name=op.f("ck_users_auth_provider")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
        sa.UniqueConstraint("external_sub", name=op.f("uq_users_external_sub")),
    )
    op.create_table(
        "projects",
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("lightrag_workspace", sa.Text(), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("fk_projects_owner_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
        sa.UniqueConstraint("lightrag_workspace", name=op.f("uq_projects_lightrag_workspace")),
    )
    op.create_index(op.f("ix_projects_owner_id"), "projects", ["owner_id"], unique=False)
    op.create_table(
        "audit_runs",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("triggered_by", sa.UUID(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'QUEUED'"), nullable=False),
        sa.Column("otel_trace_id", sa.Text(), nullable=True),
        sa.Column("metrics_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED')",
            name=op.f("ck_audit_runs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_audit_runs_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["triggered_by"], ["users.id"], name=op.f("fk_audit_runs_triggered_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_runs")),
    )
    op.create_index(op.f("ix_audit_runs_project_id"), "audit_runs", ["project_id"], unique=False)
    op.create_table(
        "author_memories",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("memory_type", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "memory_type IN ('ADVISOR_RULE', 'SUPPRESSION', 'STYLE_PREF')",
            name=op.f("ck_author_memories_memory_type"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_author_memories_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_author_memories_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_author_memories")),
    )
    op.create_index(
        "ix_author_memories_embedding_hnsw",
        "author_memories",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        op.f("ix_author_memories_project_id"), "author_memories", ["project_id"], unique=False
    )
    op.create_table(
        "papers",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("cite_key", sa.Text(), nullable=False),
        sa.Column("doc_sha256", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("pub_year", sa.Integer(), nullable=True),
        sa.Column("doi", sa.Text(), nullable=True),
        sa.Column("ingest_status", sa.Text(), server_default=sa.text("'PENDING'"), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "ingest_status IN ('PENDING', 'INDEXED', 'FAILED')",
            name=op.f("ck_papers_ingest_status"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_papers_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_papers")),
        sa.UniqueConstraint("project_id", "cite_key", name="uq_papers_project_id_cite_key"),
    )
    op.create_index(
        "ix_papers_project_id_doc_sha256", "papers", ["project_id", "doc_sha256"], unique=False
    )
    op.create_table(
        "thesis_files",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("file_sha256", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "content_type IN ('tex', 'md', 'bib')", name=op.f("ck_thesis_files_content_type")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_thesis_files_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_thesis_files")),
        sa.UniqueConstraint(
            "project_id", "relative_path", name="uq_thesis_files_project_id_relative_path"
        ),
    )
    op.create_table(
        "verified_claim_cache",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("claim_fingerprint", sa.Text(), nullable=False),
        sa.Column("doc_sha256", sa.Text(), nullable=False),
        sa.Column("cached_verdict", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "verified_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_verified_claim_cache_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_verified_claim_cache")),
        sa.UniqueConstraint(
            "project_id",
            "claim_fingerprint",
            name="uq_verified_claim_cache_project_id_claim_fingerprint",
        ),
    )
    op.create_table(
        "claim_audits",
        sa.Column("audit_run_id", sa.UUID(), nullable=False),
        sa.Column("claim_text", sa.Text(), nullable=False),
        sa.Column("claim_fingerprint", sa.Text(), nullable=False),
        sa.Column("cite_key", sa.Text(), nullable=False),
        sa.Column("line_start", sa.Integer(), nullable=False),
        sa.Column("line_end", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("exact_source_quote", sa.Text(), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("numeric_mismatch", sa.Text(), nullable=True),
        sa.Column("cache_hit", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("confidence", sa.Double(), nullable=False),
        sa.Column("verdict_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status = 'NOT_FOUND' OR exact_source_quote IS NOT NULL",
            name=op.f("ck_claim_audits_grounded_quote"),
        ),
        sa.CheckConstraint(
            "status IN ('SUPPORTED', 'PARTIALLY_SUPPORTED', 'CONTRADICTED', 'NOT_FOUND')",
            name=op.f("ck_claim_audits_status"),
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name=op.f("ck_claim_audits_confidence")
        ),
        sa.CheckConstraint(
            "line_start >= 1 AND line_end >= line_start", name=op.f("ck_claim_audits_line_range")
        ),
        sa.ForeignKeyConstraint(
            ["audit_run_id"],
            ["audit_runs.id"],
            name=op.f("fk_claim_audits_audit_run_id_audit_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_claim_audits")),
    )
    op.create_index(
        op.f("ix_claim_audits_audit_run_id"), "claim_audits", ["audit_run_id"], unique=False
    )
    op.create_table(
        "paper_chunks",
        sa.Column("paper_id", sa.UUID(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=False),
        sa.Column(
            "content_tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('english'::regconfig, content)", persisted=True),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("page_number >= 1", name=op.f("ck_paper_chunks_page_number")),
        sa.ForeignKeyConstraint(
            ["paper_id"],
            ["papers.id"],
            name=op.f("fk_paper_chunks_paper_id_papers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paper_chunks")),
        sa.UniqueConstraint("paper_id", "chunk_index", name="uq_paper_chunks_paper_id_chunk_index"),
    )
    op.create_index(
        "ix_paper_chunks_content_tsv",
        "paper_chunks",
        ["content_tsv"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        "ix_paper_chunks_embedding_hnsw",
        "paper_chunks",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_table(
        "revision_patches",
        sa.Column("claim_audit_id", sa.UUID(), nullable=False),
        sa.Column("unified_diff", sa.Text(), nullable=False),
        sa.Column(
            "candidate_citations",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("review_state", sa.Text(), server_default=sa.text("'PENDING'"), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "review_state IN ('PENDING', 'ACCEPTED', 'DISMISSED')",
            name=op.f("ck_revision_patches_review_state"),
        ),
        sa.ForeignKeyConstraint(
            ["claim_audit_id"],
            ["claim_audits.id"],
            name=op.f("fk_revision_patches_claim_audit_id_claim_audits"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_revision_patches")),
    )
    op.create_index(
        op.f("ix_revision_patches_claim_audit_id"),
        "revision_patches",
        ["claim_audit_id"],
        unique=False,
    )


def downgrade() -> None:
    # Dropping a table drops its indexes and constraints with it.
    op.drop_table("revision_patches")
    op.drop_table("paper_chunks")
    op.drop_table("claim_audits")
    op.drop_table("verified_claim_cache")
    op.drop_table("thesis_files")
    op.drop_table("papers")
    op.drop_table("author_memories")
    op.drop_table("audit_runs")
    op.drop_table("projects")
    op.drop_table("users")
