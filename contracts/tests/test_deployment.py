import pytest
from citeguard_contracts.deployment import DEV_SECRETS, is_dev_secret, production_problems


@pytest.mark.parametrize("secret", sorted(DEV_SECRETS))
def test_every_development_secret_is_recognised(secret: str) -> None:
    assert is_dev_secret(secret)
    assert is_dev_secret(f"  {secret}\n")


@pytest.mark.parametrize(
    "url",
    [
        # The compose file's URLs when POSTGRES_PASSWORD and RABBITMQ_PASS are unset.
        "postgresql+asyncpg://citeguard:citeguard_dev@postgres:5432/citeguard",
        "amqp://citeguard:citeguard_mq_dev@rabbitmq:5672/",
        # The host defaults of the settings classes.
        "postgresql://citeguard:citeguard_dev@127.0.0.1:15432/citeguard",
        # A percent-encoded password is decoded before the comparison.
        "amqp://citeguard:citeguard%5Fmq%5Fdev@rabbitmq:5672/",
    ],
)
def test_a_url_with_a_development_password_is_recognised(url: str) -> None:
    assert is_dev_secret(url)


@pytest.mark.parametrize(
    "value",
    [
        "postgresql+asyncpg://citeguard:9f2c-long-random@postgres:5432/citeguard",
        "postgresql+asyncpg://citeguard@postgres:5432/citeguard",  # no password
        "amqp://citeguard_dev:other@rabbitmq:5672/",  # the user name does not count
        "a-real-token-of-forty-characters-0123456",
        "citeguard_dev_but_longer",
        "http://[::1",  # urlsplit refuses it
        "",
    ],
)
def test_other_values_are_not(value: str) -> None:
    assert not is_dev_secret(value)


def test_only_production_has_problems() -> None:
    values = {"DATABASE_URL": "postgresql://citeguard:citeguard_dev@postgres/citeguard"}
    assert production_problems("development", values) == []
    assert production_problems(None, values) == []
    assert production_problems(" production ", values) == [
        "ENVIRONMENT=production needs DATABASE_URL set explicitly, not the development credential"
    ]


def test_one_problem_per_development_value() -> None:
    problems = production_problems(
        "production",
        {
            "LATEX_MCP_TOKEN": "dev_latex_token",
            "CORPUS_MCP_TOKEN": "a-real-token",
            "NEO4J_PASSWORD": "citeguard_neo4j_dev",
            "JWT_SECRET_KEY": None,  # unset values are other checks' concern
        },
    )
    assert [problem.split()[2] for problem in problems] == ["LATEX_MCP_TOKEN", "NEO4J_PASSWORD"]
