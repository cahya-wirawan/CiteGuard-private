"""The API settings, in particular the fail-closed production checks (TDD §8)."""

from pathlib import Path

import pytest
from app.db.session import DEFAULT_DATABASE_URL
from app.settings import DEFAULT_NEO4J_URI, DEFAULT_RABBITMQ_URL, Settings
from pydantic import ValidationError

pytestmark = pytest.mark.usefixtures("clean_env")

SECRET = "x" * 32
PRODUCTION_DB = "postgresql+asyncpg://citeguard:secret@db.internal:5432/citeguard"
PRODUCTION_MQ = "amqp://citeguard:secret@mq.internal:5672/"


def google(monkeypatch: pytest.MonkeyPatch, secret: str = SECRET) -> None:
    monkeypatch.setenv("AUTH_MODE", "prod")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv(
        "GOOGLE_REDIRECT_URI", "https://citeguard.example/api/v1/auth/google/callback"
    )
    monkeypatch.setenv("JWT_SECRET_KEY", secret)


def test_defaults_are_a_local_development_setup(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.delenv("DATABASE_URL", raising=False)
    clean_env.delenv("RABBITMQ_URL", raising=False)
    clean_env.delenv("NEO4J_URI", raising=False)
    settings = Settings()
    assert settings.environment == "development"
    assert settings.auth_mode == "dev"
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert settings.cors_origins == ["http://localhost:5173"]
    assert settings.jwt_secret_key is None
    assert settings.rabbitmq_url == DEFAULT_RABBITMQ_URL
    assert settings.paper_storage_dir == Path("/data/papers")
    assert settings.paper_max_bytes == 50 * 1024 * 1024
    assert settings.neo4j_uri == DEFAULT_NEO4J_URI


def test_dev_login_is_refused_in_production(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("AUTH_MODE", "dev")
    clean_env.setenv("DATABASE_URL", PRODUCTION_DB)
    with pytest.raises(
        ValidationError, match="AUTH_MODE=dev is refused when ENVIRONMENT=production"
    ):
        Settings()


def test_production_with_google_login_is_accepted(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("DATABASE_URL", PRODUCTION_DB)
    clean_env.setenv("RABBITMQ_URL", PRODUCTION_MQ)
    clean_env.setenv("CORS_ORIGINS", "https://citeguard.example")
    clean_env.setenv("NEO4J_PASSWORD", "neo4j-secret")
    google(clean_env)
    settings = Settings()
    assert settings.auth_mode == "prod"
    assert settings.jwt_secret_value == SECRET
    assert SECRET not in repr(settings)  # secrets are masked


def test_production_needs_an_explicit_database_url(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.delenv("DATABASE_URL", raising=False)
    google(clean_env)
    with pytest.raises(ValidationError, match="DATABASE_URL set explicitly"):
        Settings()


def test_production_needs_an_explicit_rabbitmq_url(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("DATABASE_URL", PRODUCTION_DB)
    clean_env.delenv("RABBITMQ_URL", raising=False)
    google(clean_env)
    with pytest.raises(ValidationError, match="RABBITMQ_URL set explicitly"):
        Settings()


def test_production_needs_an_explicit_neo4j_password(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("DATABASE_URL", PRODUCTION_DB)
    clean_env.setenv("RABBITMQ_URL", PRODUCTION_MQ)
    clean_env.delenv("NEO4J_PASSWORD", raising=False)
    google(clean_env)
    with pytest.raises(ValidationError, match="NEO4J_PASSWORD set explicitly"):
        Settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        # What docker-compose.yml passes when POSTGRES_PASSWORD, RABBITMQ_PASS,
        # NEO4J_PASSWORD or JWT_SECRET_KEY are unset: set, but development values.
        ("DATABASE_URL", "postgresql+asyncpg://citeguard:citeguard_dev@postgres:5432/citeguard"),
        ("RABBITMQ_URL", "amqp://citeguard:citeguard_mq_dev@rabbitmq:5672/"),
        ("NEO4J_PASSWORD", "citeguard_neo4j_dev"),
        ("JWT_SECRET_KEY", "dev_jwt_secret_replace_in_prod"),
    ],
)
def test_production_refuses_the_compose_files_fallbacks(
    clean_env: pytest.MonkeyPatch, name: str, value: str
) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("DATABASE_URL", PRODUCTION_DB)
    clean_env.setenv("RABBITMQ_URL", PRODUCTION_MQ)
    clean_env.setenv("NEO4J_PASSWORD", "neo4j-secret")
    google(clean_env)
    Settings()
    clean_env.setenv(name, value)
    with pytest.raises(ValidationError, match=f"{name} set explicitly"):
        Settings()


@pytest.mark.parametrize("value", ["0", "501", "big"])
def test_the_paper_size_limit_is_bounded(clean_env: pytest.MonkeyPatch, value: str) -> None:
    clean_env.setenv("PAPER_MAX_MB", value)
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize(
    "unset",
    ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI", "JWT_SECRET_KEY"],
)
def test_google_login_needs_every_secret(clean_env: pytest.MonkeyPatch, unset: str) -> None:
    google(clean_env)
    # Compose passes an unset optional variable as an empty string.
    clean_env.setenv(unset, "")
    with pytest.raises(ValidationError, match=f"AUTH_MODE=prod needs {unset}"):
        Settings()


def test_google_login_needs_a_256_bit_jwt_secret(clean_env: pytest.MonkeyPatch) -> None:
    # The development default of the compose file is too short on purpose.
    google(clean_env, secret="dev_jwt_secret_replace_in_prod")
    with pytest.raises(ValidationError, match="at least 32 bytes"):
        Settings()


def test_cors_origins_are_comma_separated(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("CORS_ORIGINS", "http://localhost:5173, https://citeguard.example ,")
    assert Settings().cors_origins == ["http://localhost:5173", "https://citeguard.example"]


def test_a_cors_wildcard_is_refused(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("CORS_ORIGINS", "*")
    with pytest.raises(ValidationError, match="CORS_ORIGINS must list origins"):
        Settings()


def test_unknown_values_are_refused(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "staging")
    with pytest.raises(ValidationError):
        Settings()


def test_every_problem_is_reported_at_once(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError) as error:
        Settings()
    assert "AUTH_MODE=dev is refused" in str(error.value)
    assert "DATABASE_URL set explicitly" in str(error.value)
