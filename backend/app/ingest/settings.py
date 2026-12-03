"""Ingest worker configuration, read from environment variables (case-insensitive).

Like the API settings, they fail closed: the worker refuses to start without a
LiteLLM server, or with development connection strings in production.
"""

from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.db.session import DEFAULT_DATABASE_URL
from app.ingest.visibility import VisibilityRules
from app.settings import DEFAULT_RABBITMQ_URL, OptionalSecret, OptionalStr


class IngestSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    environment: Literal["development", "production"] = "development"
    database_url: str = DEFAULT_DATABASE_URL
    rabbitmq_url: str = DEFAULT_RABBITMQ_URL
    # The paper_storage volume, mounted read-only.
    paper_storage_dir: Path = Path("/data/papers")

    litellm_base_url: OptionalStr = None
    litellm_api_key: OptionalSecret = None
    # The default is the documented one (ADR 0001); the value comes from MODEL_EMBEDDING.
    model_embedding: str = "baai/bge-m3"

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
        if self.environment == "production" and self.database_url == DEFAULT_DATABASE_URL:
            problems.append("ENVIRONMENT=production needs DATABASE_URL set explicitly")
        if self.environment == "production" and self.rabbitmq_url == DEFAULT_RABBITMQ_URL:
            problems.append("ENVIRONMENT=production needs RABBITMQ_URL set explicitly")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def visibility_rules(self) -> VisibilityRules:
        return VisibilityRules(
            min_font_size=self.hidden_text_min_font_pt,
            color_tolerance=self.hidden_text_color_tolerance,
        )
