"""The application skeleton over HTTP: health, error model, CORS and docs."""

from collections.abc import Iterator

import pytest
from app.api.errors import ApiError
from app.factory import create_app
from app.settings import Settings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.engine import URL

pytestmark = pytest.mark.usefixtures("clean_env")

UNREACHABLE_DB = "postgresql+asyncpg://citeguard:x@127.0.0.1:1/citeguard"
UNREACHABLE_MQ = "amqp://citeguard:x@127.0.0.1:1/"
PROBLEM = "application/problem+json"


class Login(BaseModel):
    email: str
    password: str


def build(**overrides: object) -> FastAPI:
    api = create_app(Settings(**overrides))  # type: ignore[arg-type]

    # Routes that exist only in the tests, to trigger each kind of error.
    @api.post("/api/v1/_test/login")
    async def login(body: Login) -> dict[str, str]:
        return {"email": body.email}

    @api.get("/api/v1/_test/conflict")
    async def conflict() -> None:
        raise ApiError(409, "duplicate_email", "This email is already registered.")

    @api.get("/api/v1/_test/crash")
    async def crash() -> None:
        raise RuntimeError("secret connection string postgres://user:pw@host")

    return api


@pytest.fixture
def client() -> Iterator[TestClient]:
    # raise_server_exceptions=False: see the 500 response a browser would get.
    api = build(database_url=UNREACHABLE_DB, rabbitmq_url=UNREACHABLE_MQ)
    with TestClient(api, raise_server_exceptions=False) as c:
        yield c


def test_health_reports_the_version(client: TestClient) -> None:
    import app

    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": app.__version__}


def test_ready_when_the_database_and_rabbitmq_answer(database: URL, rabbitmq: str) -> None:
    url = database.render_as_string(hide_password=False)
    with TestClient(build(database_url=url, rabbitmq_url=rabbitmq)) as client:
        response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "rabbitmq": "ok"}}


def test_not_ready_without_the_database(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "unavailable", "rabbitmq": "unavailable"},
    }
    assert "127.0.0.1" not in response.text


def test_unknown_route_is_a_problem_document(client: TestClient) -> None:
    response = client.get("/api/v1/nothing-here")
    assert response.status_code == 404
    assert response.headers["content-type"] == PROBLEM
    assert response.json() == {
        "type": "about:blank",
        "title": "Not Found",
        "status": 404,
        "code": "not_found",
    }


def test_wrong_method_keeps_the_allow_header(client: TestClient) -> None:
    response = client.post("/api/v1/health")
    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"
    assert response.headers["allow"] == "GET"


def test_api_error_carries_its_code_and_detail(client: TestClient) -> None:
    response = client.get("/api/v1/_test/conflict")
    assert response.status_code == 409
    assert response.json() == {
        "type": "about:blank",
        "title": "Conflict",
        "status": 409,
        "detail": "This email is already registered.",
        "code": "duplicate_email",
    }


def test_validation_error_lists_fields_without_echoing_input(client: TestClient) -> None:
    response = client.post("/api/v1/_test/login", json={"password": "hunter2-secret"})
    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM
    body = response.json()
    assert body["code"] == "validation_failed"
    assert body["errors"] == [
        {"loc": ["body", "email"], "msg": "Field required", "type": "missing"}
    ]
    assert "hunter2-secret" not in response.text


def test_unhandled_error_reveals_nothing(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = client.get("/api/v1/_test/crash")
    assert response.status_code == 500
    assert response.json() == {
        "type": "about:blank",
        "title": "Internal Server Error",
        "status": 500,
        "code": "internal_error",
    }
    assert "secret" not in response.text
    assert "secret connection string" in caplog.text  # but the log has it


def test_cors_allows_the_configured_origin_with_cookies(client: TestClient) -> None:
    response = client.options(
        "/api/v1/health",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert response.headers["access-control-allow-credentials"] == "true"


def test_cors_ignores_other_origins(client: TestClient) -> None:
    response = client.get("/api/v1/health", headers={"Origin": "https://evil.example"})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
    preflight = client.options(
        "/api/v1/health",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert preflight.status_code == 400


def test_docs_only_in_development(clean_env: pytest.MonkeyPatch) -> None:
    with TestClient(build(database_url=UNREACHABLE_DB)) as client:
        assert client.get("/api/v1/docs").status_code == 200
        assert client.get("/api/v1/openapi.json").status_code == 200

    production = build(
        environment="production",
        auth_mode="prod",
        database_url=UNREACHABLE_DB,
        rabbitmq_url=UNREACHABLE_MQ,
        jwt_secret_key="x" * 32,
        google_client_id="id",
        google_client_secret="secret",
        google_redirect_uri="https://citeguard.example/cb",
        neo4j_password="secret",
    )
    with TestClient(production) as client:
        assert client.get("/api/v1/docs").status_code == 404
        assert client.get("/api/v1/openapi.json").status_code == 404
        assert client.get("/api/v1/health").status_code == 200
