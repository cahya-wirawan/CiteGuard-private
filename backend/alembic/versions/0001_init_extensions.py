"""Bootstrap: pgvector, the uuidv7() check, the ADK and LightRAG schemas and the LightRAG role.

Revision ID: 0001
Revises:
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LIGHTRAG_ROLE = "citeguard_lightrag"
# The fallback of docker-compose.yml, for local use only.
DEV_LIGHTRAG_PASSWORD = "citeguard_lightrag_dev"


def lightrag_password() -> str:
    password = os.environ.get("LIGHTRAG_DB_PASSWORD") or DEV_LIGHTRAG_PASSWORD
    # Compose passes its fallback when the variable is unset, so the
    # development value is refused, not only an empty one (W4-08).
    if password == DEV_LIGHTRAG_PASSWORD and os.environ.get("ENVIRONMENT") == "production":
        raise RuntimeError(
            "LIGHTRAG_DB_PASSWORD must be set when ENVIRONMENT=production: the migration "
            f"creates the database role {LIGHTRAG_ROLE} with it."
        )
    return password


def upgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF current_setting('server_version_num')::int < 180000 THEN
                RAISE EXCEPTION
                    'CiteGuard needs PostgreSQL 18 or later for uuidv7(); this server is %',
                    current_setting('server_version');
            END IF;
            PERFORM uuidv7();
        END
        $$
    """)
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # ADK's DatabaseSessionService creates its tables here; it is pointed at
    # the schema through the connection's search_path (TDD §6.3).
    op.execute("CREATE SCHEMA adk_sessions")
    op.execute("CREATE SCHEMA lightrag")

    # A role belongs to the whole server, not to one database, so it may
    # already exist (a second database on the same server, or a re-run after
    # a downgrade that could not drop it). The password cannot be a bind
    # parameter of CREATE ROLE, so it is handed over as a transaction-local
    # setting and quoted by format().
    op.execute(
        sa.text("SELECT set_config('citeguard.lightrag_password', :password, true)").bindparams(
            password=lightrag_password()
        )
    )
    op.execute(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{LIGHTRAG_ROLE}') THEN
                CREATE ROLE {LIGHTRAG_ROLE} LOGIN;
            END IF;
            EXECUTE format(
                'ALTER ROLE {LIGHTRAG_ROLE} PASSWORD %L',
                current_setting('citeguard.lightrag_password')
            );
        END
        $$
    """)
    # LightRAG has no schema option: its tables land in the first schema of
    # the role's search_path. `public` stays on the path for the vector type.
    op.execute(f"ALTER ROLE {LIGHTRAG_ROLE} SET search_path = lightrag, public")
    op.execute(f"GRANT USAGE, CREATE ON SCHEMA lightrag TO {LIGHTRAG_ROLE}")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {LIGHTRAG_ROLE}")


def downgrade() -> None:
    # Deletes the ADK sessions and the LightRAG tables of this database.
    op.execute("DROP SCHEMA lightrag CASCADE")
    op.execute("DROP SCHEMA adk_sessions CASCADE")
    # Removes the role's privileges in this database. The role itself stays
    # if another database on the server still uses it.
    op.execute(f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{LIGHTRAG_ROLE}') THEN
                DROP OWNED BY {LIGHTRAG_ROLE};
                BEGIN
                    DROP ROLE {LIGHTRAG_ROLE};
                EXCEPTION WHEN dependent_objects_still_exist THEN
                    RAISE NOTICE 'role {LIGHTRAG_ROLE} is still used by another database; kept';
                END;
            END IF;
        END
        $$
    """)
    op.execute("DROP EXTENSION vector")
