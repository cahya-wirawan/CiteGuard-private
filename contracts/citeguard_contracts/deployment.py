"""The development credentials of docker-compose.yml, refused in production.

The compose file falls back to development credentials (`${POSTGRES_PASSWORD:-…}`)
so that the stack starts without a `.env`, and the settings classes default to
the same values so that host-run processes reach the development services. Every
process that reads one of them calls `production_problems()` and refuses to
start with `ENVIRONMENT=production` while a development value is still in use,
whether as a secret of its own or as the password inside a connection URL (TDD
§10.1, docs/THREAT_MODEL.md). `tests/test_compose_hardening.py` fails when the
compose file gains a secret fallback that is not listed here.
"""

from collections.abc import Mapping
from urllib.parse import unquote, urlsplit

DEV_SECRETS = frozenset(
    {
        "citeguard_dev",  # POSTGRES_PASSWORD, inside DATABASE_URL
        "citeguard_lightrag_dev",  # LIGHTRAG_DB_PASSWORD, LightRAG's POSTGRES_PASSWORD
        "citeguard_neo4j_dev",  # NEO4J_PASSWORD
        "citeguard_mq_dev",  # RABBITMQ_PASS, inside RABBITMQ_URL
        "dev_latex_token",  # LATEX_MCP_TOKEN
        "dev_corpus_token",  # CORPUS_MCP_TOKEN
        "dev_academic_token",  # ACADEMIC_MCP_TOKEN
        "dev_jwt_secret_replace_in_prod",  # JWT_SECRET_KEY
    }
)


def is_dev_secret(value: str) -> bool:
    """Whether `value` is a development credential, or a URL whose password is one."""
    value = value.strip()
    if value in DEV_SECRETS:
        return True
    try:
        password = urlsplit(value).password
    except ValueError:  # not a URL, e.g. an unbalanced "[" in a random secret
        return False
    return password is not None and unquote(password) in DEV_SECRETS


def production_problems(environment: str | None, values: Mapping[str, str | None]) -> list[str]:
    """One problem per variable in `values` (name → value) that still holds a
    development credential, when `environment` is "production"; else none."""
    if (environment or "").strip() != "production":
        return []
    return [
        f"ENVIRONMENT=production needs {name} set explicitly, not the development credential"
        for name, value in values.items()
        if value and is_dev_secret(value)
    ]
