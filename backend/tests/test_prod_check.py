"""`python -m app.auth.prod_check` (W4-06) against the app in process. Google's
discovery document is replaced by a fixed one, so no request leaves the test."""

from typing import Any

import pytest
from app.auth import prod_check
from app.auth.prod_check import run_checks
from app.factory import create_app
from app.settings import Settings
from authlib.integrations.base_client.async_app import AsyncOAuth2Mixin
from fastapi.testclient import TestClient

pytestmark = pytest.mark.usefixtures("clean_env")

REDIRECT = "https://citeguard.example/api/v1/auth/google/callback"
PRODUCTION: dict[str, Any] = {
    "environment": "production",
    "auth_mode": "prod",
    "jwt_secret_key": "s" * 40,
    "google_client_id": "client-id.apps.googleusercontent.com",
    "google_client_secret": "client-secret",
    "google_redirect_uri": REDIRECT,
    "database_url": "postgresql+asyncpg://citeguard:x@127.0.0.1:1/citeguard",
    "rabbitmq_url": "amqp://citeguard:x@127.0.0.1:1/",
    "neo4j_password": "not-the-dev-password",
}
DISCOVERY = {
    "issuer": "https://accounts.google.com",
    "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
    "token_endpoint": "https://oauth2.googleapis.com/token",
    "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
    "_loaded_at": 0,
}


@pytest.fixture(autouse=True)
def no_discovery_request(monkeypatch: pytest.MonkeyPatch) -> None:
    async def load(self: AsyncOAuth2Mixin) -> Any:
        self.server_metadata.update(DISCOVERY)
        return self.server_metadata

    monkeypatch.setattr(AsyncOAuth2Mixin, "load_server_metadata", load)


def client(base_url: str = "https://citeguard.example", **overrides: Any) -> TestClient:
    settings = Settings(**{**PRODUCTION, **overrides})
    return TestClient(create_app(settings), base_url=base_url)


def test_a_production_api_in_prod_mode_passes_every_check() -> None:
    with client() as api:
        checks = run_checks(api, redirect_uri=REDIRECT)
    assert [c.name for c in checks if not c.ok] == []
    assert len(checks) == 7
    assert checks[-2].detail == f"redirect_uri {REDIRECT}"


def test_a_wrong_redirect_uri_is_reported() -> None:
    with client() as api:
        checks = run_checks(api, redirect_uri="http://localhost:5173/api/v1/auth/google/callback")
    failed = {c.name: c.detail for c in checks if not c.ok}
    assert list(failed) == ["/auth/google/login redirects to Google with PKCE"]
    assert "expected 'http://localhost:5173" in failed[next(iter(failed))]


def test_the_oauth_cookie_must_be_secure_over_https() -> None:
    # ENVIRONMENT=development leaves the cookie without Secure; served over HTTPS
    # that is reported, and the docs are on, which --development allows.
    overrides = {"environment": "development"}
    with client(**overrides) as api:
        checks = run_checks(api, production=False)
    failed = {c.name: c.detail for c in checks if not c.ok}
    assert failed == {"the citeguard_oauth cookie is scoped and protected": "not Secure over HTTPS"}
    with client(**overrides) as api:
        assert "the API docs are off" in {c.name for c in run_checks(api) if not c.ok}


def test_a_dev_mode_api_fails_the_checks() -> None:
    settings = Settings(database_url=PRODUCTION["database_url"])
    with TestClient(create_app(settings), base_url="http://localhost:8000") as api:
        failed = {c.name for c in run_checks(api, production=False) if not c.ok}
    assert failed == {
        "/auth/config names the Google login",
        "/auth/dev/login is absent",
        "/auth/dev/register is absent",
        "/auth/google/login redirects to Google with PKCE",
        "the citeguard_oauth cookie is scoped and protected",
    }


def test_the_command_fails_when_the_api_is_unreachable(capsys: pytest.CaptureFixture[str]) -> None:
    assert prod_check.main(["--base-url", "http://127.0.0.1:1"]) == 1
    assert "0 of 7 checks passed" in capsys.readouterr().out
