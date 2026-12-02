"""LangFuse Cloud tracing (TDD §10.2, ADR 0002).

Tracing is optional: with LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY empty, the
services run without it, so tests, CI and offline work need no LangFuse account.
With only one of the two set, the configuration is incomplete: the services still
start, without tracing, and log a warning.

The endpoint is LANGFUSE_HOST (default: the EU cloud). The pinned SDK prefers
LANGFUSE_BASE_URL and treats LANGFUSE_HOST as a deprecated fallback, so the host is
passed to it explicitly: LANGFUSE_HOST is the only endpoint variable CiteGuard reads,
and a stray LANGFUSE_BASE_URL cannot redirect traces elsewhere.

Each trace costs quota (Hobby plan: 50,000 units a month, one unit per trace and per
observation), so spans are added deliberately, not by default.
"""

import logging
from dataclasses import dataclass
from typing import Annotated, Any

from langfuse import Langfuse
from pydantic import BeforeValidator, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__

logger = logging.getLogger(__name__)

EU_CLOUD = "https://cloud.langfuse.com"


def _empty_is_none(value: Any) -> Any:
    # Compose passes unset optional variables as "" (`${LANGFUSE_PUBLIC_KEY:-}`).
    return None if isinstance(value, str) and not value.strip() else value


OptionalSecret = Annotated[SecretStr | None, BeforeValidator(_empty_is_none)]


class TracingSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    langfuse_host: Annotated[str, BeforeValidator(lambda v: _empty_is_none(v) or EU_CLOUD)] = (
        EU_CLOUD
    )
    langfuse_public_key: OptionalSecret = None
    langfuse_secret_key: OptionalSecret = None
    # The deployment, shown as the LangFuse environment ("development", "production").
    environment: str = "development"

    @property
    def configured(self) -> bool:
        return self.langfuse_public_key is not None and self.langfuse_secret_key is not None

    @property
    def incomplete(self) -> bool:
        return (self.langfuse_public_key is None) != (self.langfuse_secret_key is None)


@dataclass(frozen=True)
class Tracing:
    client: Langfuse
    host: str


def start_tracing(settings: TracingSettings | None = None) -> Tracing | None:
    """A LangFuse client when both keys are set; otherwise None, and nothing is sent."""
    settings = settings or TracingSettings()
    if settings.incomplete:
        logger.warning(
            "LangFuse tracing is off: set both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY, "
            "or neither"
        )
        return None
    if not settings.configured:
        logger.info("LangFuse tracing is off (no keys configured)")
        return None
    assert settings.langfuse_public_key and settings.langfuse_secret_key
    host = settings.langfuse_host.rstrip("/")
    client = Langfuse(
        public_key=settings.langfuse_public_key.get_secret_value(),
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        base_url=host,
        environment=settings.environment,
        release=__version__,
    )
    logger.info("LangFuse tracing is on (%s)", host)
    return Tracing(client=client, host=host)
