"""Authentication (TDD §8): dev login, cookie sessions, refresh, logout, and the
routes each AUTH_MODE mounts. Tests that log in use a real PostgreSQL."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from app.auth import sessions as auth_sessions
from app.auth.google import GoogleLoginFailed, GoogleStrategy
from app.auth.passwords import hash_password, verify_password
from app.auth.seed import DEMO_EMAIL, DEMO_PASSWORD, main, seed_demo_user
from app.auth.tokens import TokenExpired, TokenInvalid, TokenService, hash_refresh_token
from app.db.models import User
from app.db.repositories import RefreshTokenRepository, UserRepository
from app.factory import create_app
from app.settings import Settings
from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

pytestmark = pytest.mark.usefixtures("clean_env")

SECRET = "s" * 40
PROD = {
    "auth_mode": "prod",
    "jwt_secret_key": SECRET,
    "google_client_id": "client-id",
    "google_client_secret": "client-secret",
    "google_redirect_uri": "http://localhost:8000/api/v1/auth/google/callback",
}
UNREACHABLE_DB = "postgresql+asyncpg://citeguard:x@127.0.0.1:1/citeguard"


def url_of(database: URL) -> str:
    return database.render_as_string(hide_password=False)


@pytest.fixture
def client(migrated_database: URL) -> Iterator[TestClient]:
    settings = Settings(database_url=url_of(migrated_database), jwt_secret_key=SECRET)  # type: ignore[arg-type]
    with TestClient(create_app(settings)) as c:
        yield c


def register(client: TestClient, email: str = "ada@example.org") -> None:
    response = client.post(
        "/api/v1/auth/dev/register",
        json={"email": email, "password": "correct horse", "display_name": "Ada"},
    )
    assert response.status_code == 201, response.text


def paths(api: FastAPI) -> set[str]:
    """The mounted paths, from the OpenAPI schema: FastAPI keeps included routers
    nested, so app.routes does not list them."""
    return set(api.openapi()["paths"])


# --- routes per mode -------------------------------------------------------


def test_dev_mode_mounts_only_the_dev_routes() -> None:
    api = create_app(Settings(database_url=UNREACHABLE_DB))
    auth = {p for p in paths(api) if p.startswith("/api/v1/auth")}
    assert auth == {
        "/api/v1/auth/config",
        "/api/v1/auth/me",
        "/api/v1/auth/refresh",
        "/api/v1/auth/logout",
        "/api/v1/auth/dev/register",
        "/api/v1/auth/dev/login",
    }


def test_prod_mode_mounts_only_the_google_routes() -> None:
    api = create_app(Settings(database_url=UNREACHABLE_DB, **PROD))  # type: ignore[arg-type]
    auth = {p for p in paths(api) if p.startswith("/api/v1/auth")}
    assert auth == {
        "/api/v1/auth/config",
        "/api/v1/auth/me",
        "/api/v1/auth/refresh",
        "/api/v1/auth/logout",
        "/api/v1/auth/google/login",
        "/api/v1/auth/google/callback",
    }
    with TestClient(api) as c:
        for path in ("/api/v1/auth/dev/login", "/api/v1/auth/dev/register"):
            response = c.post(path, json={"email": "a@b.c", "password": "x" * 8})
            assert response.status_code == 404
            assert response.json()["code"] == "not_found"


def test_dev_mode_has_no_google_routes() -> None:
    with TestClient(create_app(Settings(database_url=UNREACHABLE_DB))) as c:
        assert c.get("/api/v1/auth/google/login", follow_redirects=False).status_code == 404


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, {"auth_mode": "dev", "login_url": "/api/v1/auth/dev/login"}),
        (PROD, {"auth_mode": "prod", "login_url": "/api/v1/auth/google/login"}),
    ],
)
def test_config_tells_the_frontend_which_login_to_show(
    overrides: dict[str, str], expected: dict[str, str]
) -> None:
    api = create_app(Settings(database_url=UNREACHABLE_DB, **overrides))  # type: ignore[arg-type]
    with TestClient(api) as c:
        assert c.get("/api/v1/auth/config").json() == expected


# --- dev login ---------------------------------------------------------------


def test_register_starts_a_session(client: TestClient) -> None:
    register(client, " Ada@Example.ORG ")
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "ada@example.org"
    assert me.json()["auth_provider"] == "dev_local"


def test_register_twice_is_a_conflict(client: TestClient) -> None:
    register(client)
    response = client.post(
        "/api/v1/auth/dev/register", json={"email": "ADA@example.org", "password": "another one"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_email"


@pytest.mark.parametrize(
    "body",
    [
        {"email": "not-an-email", "password": "long enough"},
        {"email": "a@example.org", "password": "1234567"},
        {"email": "a@example.org", "password": "x" * 129},
    ],
)
def test_register_validates_its_input(client: TestClient, body: dict[str, str]) -> None:
    response = client.post("/api/v1/auth/dev/register", json=body)
    assert response.status_code == 422
    assert body["password"] not in response.text


def test_login_sets_http_only_cookies(client: TestClient) -> None:
    register(client)
    client.cookies.clear()
    response = client.post(
        "/api/v1/auth/dev/login", json={"email": "ada@example.org", "password": "correct horse"}
    )
    assert response.status_code == 200
    assert response.json()["email"] == "ada@example.org"
    set_cookie = response.headers.get_list("set-cookie")
    access = next(c for c in set_cookie if c.startswith("access_token="))
    refresh = next(c for c in set_cookie if c.startswith("refresh_token="))
    for cookie in (access, refresh):
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie
        assert "Secure" not in cookie  # development serves plain HTTP
    assert "Path=/;" in access and "Max-Age=900" in access
    assert "Path=/api/v1/auth" in refresh
    assert client.get("/api/v1/auth/me").status_code == 200


@pytest.mark.parametrize(
    ("email", "password"),
    [("ada@example.org", "wrong password"), ("nobody@example.org", "correct horse")],
)
def test_login_failures_look_the_same(client: TestClient, email: str, password: str) -> None:
    register(client)
    client.cookies.clear()
    response = client.post("/api/v1/auth/dev/login", json={"email": email, "password": password})
    assert response.status_code == 401
    assert response.json()["code"] == "invalid_credentials"
    assert "set-cookie" not in response.headers


def test_seeded_demo_user_can_log_in(client: TestClient, migrated_database: URL) -> None:
    assert asyncio.run(seed_demo_user(url_of(migrated_database))) is True
    # Seeding again resets the password instead of failing.
    assert asyncio.run(seed_demo_user(url_of(migrated_database), "new password")) is False
    old = client.post(
        "/api/v1/auth/dev/login", json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD}
    )
    assert old.status_code == 401
    new = client.post(
        "/api/v1/auth/dev/login", json={"email": DEMO_EMAIL, "password": "new password"}
    )
    assert new.status_code == 200
    assert new.json()["display_name"] == "Demo Researcher"


def test_seed_refuses_prod_mode(clean_env: pytest.MonkeyPatch) -> None:
    for name, value in PROD.items():
        clean_env.setenv(name.upper(), value)
    with pytest.raises(SystemExit, match="AUTH_MODE=dev"):
        main([])


# --- the session -------------------------------------------------------------


def test_me_needs_a_session(client: TestClient) -> None:
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.json()["code"] == "not_authenticated"


@pytest.mark.parametrize(
    "token",
    [
        "garbage",
        TokenService("another secret that is long enough").create_access_token(uuid.uuid4()),
        TokenService(SECRET).create_access_token(uuid.uuid4()),  # no such user
    ],
)
def test_bad_access_tokens_are_rejected(client: TestClient, token: str) -> None:
    client.cookies.set("access_token", token)
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.json()["code"] == "not_authenticated"


def test_expired_access_token_asks_for_a_refresh(client: TestClient) -> None:
    register(client)
    user_id = client.get("/api/v1/auth/me").json()["id"]
    stale = TokenService(SECRET).create_access_token(
        uuid.UUID(user_id), now=datetime.now(UTC) - timedelta(minutes=16)
    )
    refresh = client.cookies.get("refresh_token") or ""
    client.cookies.clear()
    client.cookies.set("access_token", stale)
    client.cookies.set("refresh_token", refresh, path="/api/v1/auth")
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.json()["code"] == "access_token_expired"

    assert client.post("/api/v1/auth/refresh").status_code == 204
    assert client.get("/api/v1/auth/me").json()["id"] == user_id


def test_refresh_rotates_the_refresh_token(client: TestClient) -> None:
    register(client)
    first = client.cookies.get("refresh_token")
    response = client.post("/api/v1/auth/refresh")
    assert response.status_code == 204
    second = client.cookies.get("refresh_token")
    assert second and second != first
    assert client.get("/api/v1/auth/me").status_code == 200


def test_reusing_a_refresh_token_ends_every_session(client: TestClient) -> None:
    register(client)
    stolen = client.cookies.get("refresh_token") or ""
    assert client.post("/api/v1/auth/refresh").status_code == 204
    current = client.cookies.get("refresh_token") or ""

    client.cookies.clear()
    client.cookies.set("refresh_token", stolen, path="/api/v1/auth")
    reuse = client.post("/api/v1/auth/refresh")
    assert reuse.status_code == 401
    assert reuse.json()["code"] == "not_authenticated"

    # The legitimate token was revoked with it.
    client.cookies.clear()
    client.cookies.set("refresh_token", current, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh").status_code == 401


def test_refresh_needs_a_known_token(client: TestClient) -> None:
    assert client.post("/api/v1/auth/refresh").status_code == 401
    client.cookies.set("refresh_token", "made-up", path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh").status_code == 401


async def test_expired_refresh_token_is_rejected(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    tokens = TokenService(SECRET)
    async with sessions() as db:
        user = await UserRepository(db).add(User(email="e@example.org", auth_provider="dev_local"))
        issued = await auth_sessions.issue(db, tokens, user.id)
        stored = await RefreshTokenRepository(db).get_by_hash(
            hash_refresh_token(issued.refresh_token)
        )
        assert stored is not None
        stored.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await db.commit()
    async with sessions() as db:
        with pytest.raises(auth_sessions.RefreshRejected, match="expired"):
            await auth_sessions.rotate(db, tokens, issued.refresh_token)


def test_logout_revokes_and_clears(client: TestClient) -> None:
    register(client)
    refresh = client.cookies.get("refresh_token") or ""
    response = client.post("/api/v1/auth/logout")
    assert response.status_code == 204
    cleared = response.headers.get_list("set-cookie")
    assert any(c.startswith('access_token=""') or c.startswith("access_token=;") for c in cleared)
    assert any("refresh_token=" in c and "Max-Age=0" in c for c in cleared)
    assert client.get("/api/v1/auth/me").status_code == 401

    client.cookies.set("refresh_token", refresh, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh").status_code == 401


def test_logout_without_a_session_still_succeeds(client: TestClient) -> None:
    assert client.post("/api/v1/auth/logout").status_code == 204


def test_secure_cookies_in_production() -> None:
    response = Response()
    issued = auth_sessions.IssuedSession(uuid.uuid4(), "access", "refresh")
    auth_sessions.set_cookies(response, issued, secure=True)
    assert all("Secure" in c for c in response.headers.getlist("set-cookie"))


# --- tokens and passwords ----------------------------------------------------


def test_access_token_round_trip_and_rejections() -> None:
    tokens = TokenService(SECRET)
    user_id = uuid.uuid4()
    assert tokens.read_access_token(tokens.create_access_token(user_id)) == user_id

    with pytest.raises(TokenExpired):
        tokens.read_access_token(
            tokens.create_access_token(user_id, now=datetime.now(UTC) - timedelta(hours=1))
        )
    now = datetime.now(UTC)
    forged = {
        "wrong type": {"sub": str(user_id), "iss": "citeguard", "typ": "refresh"},
        "wrong issuer": {"sub": str(user_id), "iss": "someone", "typ": "access"},
        "bad subject": {"sub": "not-a-uuid", "iss": "citeguard", "typ": "access"},
    }
    for claims in forged.values():
        token = jwt.encode(
            {**claims, "iat": now, "exp": now + timedelta(minutes=5)}, SECRET, algorithm="HS256"
        )
        with pytest.raises(TokenInvalid):
            tokens.read_access_token(token)
    unsigned = jwt.encode({"sub": str(user_id)}, "", algorithm="none")
    with pytest.raises(TokenInvalid):
        tokens.read_access_token(unsigned)


def test_password_hashes_are_argon2id() -> None:
    hashed = hash_password("correct horse")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "correct horse")
    assert not verify_password(hashed, "wrong")
    assert not verify_password(None, "anything")
    assert not verify_password("not a hash", "anything")


# --- Google provisioning (the redirect flow is verified in W4-06) ------------


async def test_google_provisioning(sessions: async_sessionmaker[AsyncSession]) -> None:
    strategy = GoogleStrategy(Settings(database_url=UNREACHABLE_DB, **PROD), SECRET)  # type: ignore[arg-type]
    info = {"sub": "g-1", "email": "Grace@Example.org", "email_verified": True, "name": "Grace"}
    async with sessions() as db:
        created = await strategy.provision(db, info)
        await db.commit()
        assert (created.email, created.auth_provider, created.external_sub) == (
            "grace@example.org",
            "google",
            "g-1",
        )
        # Same Google account, changed email: still the same user.
        again = await strategy.provision(db, {**info, "email": "new@example.org"})
        assert again.id == created.id

        await UserRepository(db).add(
            User(email="taken@example.org", auth_provider="dev_local", password_hash="x")
        )
        with pytest.raises(GoogleLoginFailed) as taken:
            await strategy.provision(db, {**info, "sub": "g-2", "email": "taken@example.org"})
        assert taken.value.code == "email_in_use"

        for unverified in ({**info, "email_verified": False}, {**info, "sub": None}, {}):
            with pytest.raises(GoogleLoginFailed) as failed:
                await strategy.provision(db, unverified)
            assert failed.value.code == "email_not_verified"


def test_google_failure_redirects_to_the_login_page() -> None:
    strategy = GoogleStrategy(Settings(database_url=UNREACHABLE_DB, **PROD), SECRET)  # type: ignore[arg-type]
    response = strategy.fail("email_in_use")
    assert response.status_code == 303
    assert response.headers["location"] == "http://localhost:5173/login?error=email_in_use"
