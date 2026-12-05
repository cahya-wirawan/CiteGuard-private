"""Ingest worker configuration, read from environment variables (case-insensitive).

Like the API settings, they fail closed: the worker refuses to start without a
LiteLLM server, or with development connection strings in production.
"""

from pathlib import Path
from typing import Literal

from citeguard_contracts.deployment import production_problems
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.db.session import DEFAULT_DATABASE_URL
from app.ingest.visibility import VisibilityRules
from app.settings import (
    DEFAULT_NEO4J_URI,
    DEFAULT_RABBITMQ_URL,
    DEV_NEO4J_PASSWORD,
    OptionalSecret,
    OptionalStr,
)

# The development values of docker-compose.yml, as seen from the host.
DEV_LIGHTRAG_DB_PASSWORD = "citeguard_lightrag_dev"


class IngestSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    environment: Literal["development", "production"] = "development"
    database_url: str = DEFAULT_DATABASE_URL
    rabbitmq_url: str = DEFAULT_RABBITMQ_URL
    # The paper_storage volume, mounted read-only.
    paper_storage_dir: Path = Path("/data/papers")
    # The paper_downloads volume, where the worker downloads the PDFs the author
    # approved from a chapter's bibliography (W4-01); only this worker writes it.
    paper_download_dir: Path = Path("/data/downloads")
    # The largest PDF downloaded, as for uploads (PAPER_MAX_MB).
    paper_max_mb: int = Field(default=50, ge=1, le=500)

    litellm_base_url: OptionalStr = None
    litellm_api_key: OptionalSecret = None
    # The default is the documented one (ADR 0001); the value comes from MODEL_EMBEDDING.
    model_embedding: str = "baai/bge-m3"
    # LightRAG's entity extraction and the result extraction (ADR 0001, fast tier).
    model_fast: str = "openai/gpt-6-luna"

    # LightRAG's PostgreSQL connection (TDD §5.1): the citeguard_lightrag role,
    # whose search path is the `lightrag` schema. LightRAG reads these names
    # from the environment itself; lightrag_environment() passes them on.
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 15432
    postgres_user: str = "citeguard_lightrag"
    postgres_password: SecretStr = SecretStr(DEV_LIGHTRAG_DB_PASSWORD)
    postgres_database: str = "citeguard"
    # Neo4j, for LightRAG's graph and the typed graph of §5.2.
    neo4j_uri: str = DEFAULT_NEO4J_URI
    neo4j_username: str = "neo4j"
    neo4j_password: SecretStr = SecretStr(DEV_NEO4J_PASSWORD)
    # How many model calls the graph step makes at a time, both in LightRAG's
    # entity extraction and in the result extraction (W4-01). The graph step is
    # almost all of a paper's ingestion time and waits on the LiteLLM server, so
    # this is bounded by that server's rate limits, not by this machine.
    graph_llm_concurrency: int = Field(default=4, ge=1, le=64)
    # LightRAG keeps a small state file here; it need not persist.
    lightrag_working_dir: Path = Path("/tmp/citeguard-lightrag")

    # The visibility check (ADR 0003). Turning it off is part of the
    # `unsanitized` ablation profile; it applies when a paper is ingested, so
    # that profile needs its own ingested corpus (TDD §12).
    hidden_text_filter: bool = True
    hidden_text_min_font_pt: float = Field(default=2.0, ge=0, le=12)
    hidden_text_color_tolerance: float = Field(default=0.1, ge=0, le=1)

    @model_validator(mode="after")
    def fail_closed(self) -> "IngestSettings":
        problems: list[str] = []
        if not self.litellm_base_url or self.litellm_api_key is None:
            problems.append("the ingest worker needs LITELLM_BASE_URL and LITELLM_API_KEY")
        problems += production_problems(
            self.environment,
            {
                "DATABASE_URL": self.database_url,
                "RABBITMQ_URL": self.rabbitmq_url,
                "POSTGRES_PASSWORD": self.postgres_password.get_secret_value(),  # LightRAG's role
                "NEO4J_PASSWORD": self.neo4j_password.get_secret_value(),
            },
        )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def lightrag_environment(self) -> dict[str, str]:
        """The variables LightRAG reads its connections from."""
        return {
            "POSTGRES_HOST": self.postgres_host,
            "POSTGRES_PORT": str(self.postgres_port),
            "POSTGRES_USER": self.postgres_user,
            "POSTGRES_PASSWORD": self.postgres_password.get_secret_value(),
            "POSTGRES_DATABASE": self.postgres_database,
            "NEO4J_URI": self.neo4j_uri,
            "NEO4J_USERNAME": self.neo4j_username,
            "NEO4J_PASSWORD": self.neo4j_password.get_secret_value(),
        }

    @property
    def visibility_rules(self) -> VisibilityRules:
        return VisibilityRules(
            min_font_size=self.hidden_text_min_font_pt,
            color_tolerance=self.hidden_text_color_tolerance,
        )
