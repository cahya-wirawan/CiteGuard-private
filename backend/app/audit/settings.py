"""Audit configuration, read from environment variables (case-insensitive).

One place for what every process that runs agents needs: the LiteLLM server
and the model tiers (ADR 0001), the three MCP servers and their service
tokens (TDD §4), and the databases. The one-claim command (`python -m
app.audit`) and the audit worker (W2-11) both read it. The ablation profile is
not here: it belongs to a run, not to a process.

The defaults reach the development services from the host: the MCP servers
on 127.0.0.1:8001-8003 (started with `python -m latex_mcp` and so on), with
the development tokens of docker-compose.yml. Like the other settings they
fail closed: no LiteLLM server, or a development token or connection string in
production, stops the process before any agent is built.
"""

from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.agents.mcp import McpEndpoint
from app.agents.models import litellm_model
from app.audit.pipeline import AgentConfig
from app.db.session import DEFAULT_DATABASE_URL
from app.settings import DEFAULT_RABBITMQ_URL, OptionalSecret, OptionalStr

# The development tokens of docker-compose.yml (`${LATEX_MCP_TOKEN:-…}`).
DEV_MCP_TOKENS = {
    "latex_mcp_token": "dev_latex_token",
    "corpus_mcp_token": "dev_corpus_token",
    "academic_mcp_token": "dev_academic_token",
}


class AuditSettings(BaseSettings):
    # No .env file, as for the API: Compose passes the values in.
    model_config = SettingsConfigDict(extra="ignore")

    environment: Literal["development", "production"] = "development"
    database_url: str = DEFAULT_DATABASE_URL
    rabbitmq_url: str = DEFAULT_RABBITMQ_URL

    litellm_base_url: OptionalStr = None
    litellm_api_key: OptionalSecret = None
    # Tier names as the LiteLLM server exposes them (ADR 0001); never in code.
    model_fast: str = "openai/gpt-6-luna"
    model_strong: str = "openai/gpt-6.1-terra"

    latex_mcp_url: str = "http://127.0.0.1:8001/mcp"
    corpus_mcp_url: str = "http://127.0.0.1:8002/mcp"
    academic_mcp_url: str = "http://127.0.0.1:8003/mcp"
    latex_mcp_token: SecretStr = SecretStr(DEV_MCP_TOKENS["latex_mcp_token"])
    corpus_mcp_token: SecretStr = SecretStr(DEV_MCP_TOKENS["corpus_mcp_token"])
    academic_mcp_token: SecretStr = SecretStr(DEV_MCP_TOKENS["academic_mcp_token"])

    # The audit worker's claims in flight per run (W2-11); the command audits one.
    audit_claim_concurrency: int = Field(default=4, ge=1, le=32)

    @model_validator(mode="after")
    def fail_closed(self) -> "AuditSettings":
        problems: list[str] = []
        if not self.litellm_base_url or self.litellm_api_key is None:
            problems.append("running agents needs LITELLM_BASE_URL and LITELLM_API_KEY")
        for name in ("model_fast", "model_strong"):
            if not getattr(self, name).strip():
                problems.append(f"{name.upper()} must not be empty")
        for name in DEV_MCP_TOKENS:
            if not getattr(self, name).get_secret_value().strip():
                problems.append(f"{name.upper()} must not be empty")
        if self.environment == "production":
            if self.database_url == DEFAULT_DATABASE_URL:
                problems.append("ENVIRONMENT=production needs DATABASE_URL set explicitly")
            if self.rabbitmq_url == DEFAULT_RABBITMQ_URL:
                problems.append("ENVIRONMENT=production needs RABBITMQ_URL set explicitly")
            for name, dev in DEV_MCP_TOKENS.items():
                if getattr(self, name).get_secret_value() == dev:
                    problems.append(f"ENVIRONMENT=production needs {name.upper()} set explicitly")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def endpoint(self, server: Literal["latex", "corpus", "academic"]) -> McpEndpoint:
        url: str = getattr(self, f"{server}_mcp_url")
        token: SecretStr = getattr(self, f"{server}_mcp_token")
        return McpEndpoint(url, token.get_secret_value())

    def agent_config(self) -> AgentConfig:
        """The models and MCP endpoints of the agents, through the LiteLLM server."""
        base_url = self.litellm_base_url or ""
        api_key = self.litellm_api_key.get_secret_value() if self.litellm_api_key else ""
        return AgentConfig(
            fast=litellm_model(self.model_fast, base_url, api_key),
            strong=litellm_model(self.model_strong, base_url, api_key),
            latex=self.endpoint("latex"),
            corpus=self.endpoint("corpus"),
            academic=self.endpoint("academic"),
        )
