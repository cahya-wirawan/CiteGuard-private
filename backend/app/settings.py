"""API configuration, read from environment variables (names are case-insensitive).

The settings fail closed: a configuration that would be unsafe in production is
rejected when the settings are loaded, so the API never starts with it
(TDD §8, "Production Safety Gate").
"""

from pathlib import Path
from typing import Annotated, Any, Literal

from citeguard_contracts.deployment import production_problems
from pydantic import BeforeValidator, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.db.session import DEFAULT_DATABASE_URL

# 256 bits, the minimum for the HS256 signing key (TDD §8).
MIN_JWT_SECRET_BYTES = 32

# The development broker of docker-compose.yml, as seen from the host.
DEFAULT_RABBITMQ_URL = "amqp://citeguard:citeguard_mq_dev@127.0.0.1:15673/"
# The development Neo4j of docker-compose.yml, as seen from the host.
DEFAULT_NEO4J_URI = "bolt://127.0.0.1:7687"
DEV_NEO4J_PASSWORD = "citeguard_neo4j_dev"


def _split_comma(value: Any) -> Any:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


def _empty_is_none(value: Any) -> Any:
    # Compose passes unset optional variables as "" (`${GOOGLE_CLIENT_ID:-}`).
    return None if value == "" else value


def _secret(value: SecretStr | None) -> str:
    return value.get_secret_value() if value is not None else ""


CommaSeparated = Annotated[list[str], NoDecode, BeforeValidator(_split_comma)]
OptionalStr = Annotated[str | None, BeforeValidator(_empty_is_none)]
OptionalSecret = Annotated[SecretStr | None, BeforeValidator(_empty_is_none)]
OptionalPath = Annotated[Path | None, BeforeValidator(_empty_is_none)]


class Settings(BaseSettings):
    # No .env file: Docker Compose reads it and passes the values in, and tests
    # must not depend on a developer's local file.
    model_config = SettingsConfigDict(extra="ignore")

    environment: Literal["development", "production"] = "development"
    auth_mode: Literal["dev", "prod"] = "dev"
    database_url: str = DEFAULT_DATABASE_URL
    # Browser origins allowed to call the API with cookies, comma-separated.
    cors_origins: CommaSeparated = ["http://localhost:5173"]
    # Where the browser goes after Google login, and where errors are shown.
    frontend_url: str = "http://localhost:5173"
    rabbitmq_url: str = DEFAULT_RABBITMQ_URL
    # Uploaded reference PDFs, shared with the ingest worker (the paper_storage
    # volume in Compose), as <project_id>/<paper_id>.pdf.
    paper_storage_dir: Path = Path("/data/papers")
    # The largest reference PDF accepted, in megabytes.
    paper_max_mb: int = Field(default=50, ge=1, le=500)
    # The thesis projects' directories, <projects_root>/<project_id>/, which
    # latex-mcp reads for the audit. The API reads them only to show a chapter in
    # the workbench and to list a project's files (W3-03), mounted read-only in
    # Compose. Unset, those two routes answer 503 and audits are not pre-checked.
    projects_root: OptionalPath = None
    # Thesis files uploaded through the API (POST /projects/{id}/files, W4-01),
    # as <thesis_uploads_root>/<project_id>/uploads/<version>/<name>; latex-mcp
    # reads the same directory (the thesis_uploads volume in Compose). Unset,
    # uploads answer 503 and only the project directory is listed.
    thesis_uploads_root: OptionalPath = None
    # Finding a chapter's cited papers (POST /projects/{id}/papers/discover and
    # /lookup, W4-01): the API asks latex-mcp for the cite keys and
    # academic-search-mcp for each paper. Unset, those routes answer 503.
    latex_mcp_url: OptionalStr = None
    latex_mcp_token: OptionalSecret = None
    academic_mcp_url: OptionalStr = None
    academic_mcp_token: OptionalSecret = None
    # The knowledge graph (TDD §5.2), read by the lineage and graph views
    # (W3-08). The API only reads it; the ingest worker writes it.
    neo4j_uri: str = DEFAULT_NEO4J_URI
    neo4j_username: str = "neo4j"
    neo4j_password: SecretStr = SecretStr(DEV_NEO4J_PASSWORD)

    jwt_secret_key: OptionalSecret = None
    google_client_id: OptionalStr = None
    google_client_secret: OptionalSecret = None
    google_redirect_uri: OptionalStr = None

    @model_validator(mode="after")
    def fail_closed(self) -> "Settings":
        problems: list[str] = []
        if self.auth_mode == "dev" and self.environment == "production":
            problems.append(
                "AUTH_MODE=dev is refused when ENVIRONMENT=production: "
                "development login would let anyone register"
            )
        if self.auth_mode == "prod":
            missing = [
                name.upper()
                for name in (
                    "google_client_id",
                    "google_client_secret",
                    "google_redirect_uri",
                    "jwt_secret_key",
                )
                if getattr(self, name) is None
            ]
            if missing:
                problems.append(f"AUTH_MODE=prod needs {', '.join(missing)}")
            elif len(self.jwt_secret_value.encode()) < MIN_JWT_SECRET_BYTES:
                problems.append(
                    f"JWT_SECRET_KEY must be at least {MIN_JWT_SECRET_BYTES} bytes (256 bits)"
                )
        # The defaults and the compose file's fallbacks are development
        # credentials, also inside a URL that is set (docs/THREAT_MODEL.md).
        problems += production_problems(
            self.environment,
            {
                "DATABASE_URL": self.database_url,
                "RABBITMQ_URL": self.rabbitmq_url,
                "NEO4J_PASSWORD": self.neo4j_password.get_secret_value(),
                "JWT_SECRET_KEY": self.jwt_secret_value,
                "LATEX_MCP_TOKEN": _secret(self.latex_mcp_token),
                "ACADEMIC_MCP_TOKEN": _secret(self.academic_mcp_token),
            },
        )
        if "*" in self.cors_origins:
            problems.append(
                "CORS_ORIGINS must list origins explicitly: browsers reject '*' "
                "for requests with cookies"
            )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def paper_max_bytes(self) -> int:
        return self.paper_max_mb * 1024 * 1024

    @property
    def jwt_secret_value(self) -> str:
        return self.jwt_secret_key.get_secret_value() if self.jwt_secret_key else ""
