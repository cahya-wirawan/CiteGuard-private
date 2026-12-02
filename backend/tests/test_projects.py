"""The projects API and its ownership check, against a real PostgreSQL."""

import re
import uuid
from collections.abc import Iterator

import pytest
from app.api.projects import workspace_name
from app.factory import create_app
from app.settings import Settings
from fastapi.testclient import TestClient
from httpx2 import Cookies
from pydantic import SecretStr
from sqlalchemy.engine import URL

pytestmark = pytest.mark.usefixtures("clean_env")

SECRET = "s" * 40


@pytest.fixture
def api(migrated_database: URL) -> Iterator[TestClient]:
    """One client for the whole test: the app has one database engine, bound to
    the event loop of the client that started it."""
    settings = Settings(
        database_url=migrated_database.render_as_string(hide_password=False),
        jwt_secret_key=SecretStr(SECRET),
    )
    with TestClient(create_app(settings)) as client:
        yield client


class User:
    """A registered user's cookies; `as_user` puts them into the shared client."""

    def __init__(self, api: TestClient, email: str) -> None:
        self.api = api
        api.cookies.clear()
        response = api.post(
            "/api/v1/auth/dev/register", json={"email": email, "password": "correct horse"}
        )
        assert response.status_code == 201, response.text
        self.cookies = Cookies(api.cookies)

    def __call__(self) -> TestClient:
        self.api.cookies = Cookies(self.cookies)
        return self.api


@pytest.fixture
def alice(api: TestClient) -> User:
    return User(api, "alice@example.org")


@pytest.fixture
def bob(api: TestClient, alice: User) -> User:
    return User(api, "bob@example.org")


def create(client: TestClient, title: str = "Master's thesis") -> dict[str, str]:
    response = client.post("/api/v1/projects", json={"title": title})
    assert response.status_code == 201, response.text
    body: dict[str, str] = response.json()
    assert response.headers["location"] == f"/api/v1/projects/{body['id']}"
    return body


def test_create_get_list_and_rename(alice: User) -> None:
    first = create(alice(), "  Chapter audits  ")
    assert first["title"] == "Chapter audits"
    assert set(first) == {"id", "title", "created_at"}
    second = create(alice(), "Second")

    assert alice().get(f"/api/v1/projects/{first['id']}").json() == first
    listed = alice().get("/api/v1/projects").json()["items"]
    assert [p["id"] for p in listed] == [first["id"], second["id"]]

    renamed = alice().patch(f"/api/v1/projects/{first['id']}", json={"title": "Renamed"})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Renamed"
    assert alice().get(f"/api/v1/projects/{first['id']}").json()["title"] == "Renamed"
    # An empty patch changes nothing.
    assert alice().patch(f"/api/v1/projects/{first['id']}", json={}).json()["title"] == "Renamed"


def test_another_users_project_is_not_found(alice: User, bob: User) -> None:
    project = create(alice())
    url = f"/api/v1/projects/{project['id']}"

    for response in (bob().get(url), bob().patch(url, json={"title": "Taken over"})):
        assert response.status_code == 404
        assert response.json()["code"] == "project_not_found"
    assert bob().get("/api/v1/projects").json() == {"items": []}

    # Bob changed nothing, and gets the same answer as for a project that does not exist.
    assert alice().get(url).json()["title"] == project["title"]
    missing = bob().get(f"/api/v1/projects/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert missing.json() == bob().get(url).json()


def test_projects_need_a_login(api: TestClient) -> None:
    for response in (
        api.get("/api/v1/projects"),
        api.post("/api/v1/projects", json={"title": "x"}),
        api.get(f"/api/v1/projects/{uuid.uuid4()}"),
    ):
        assert response.status_code == 401
        assert response.json()["code"] == "not_authenticated"


@pytest.mark.parametrize(
    "body",
    [{}, {"title": ""}, {"title": "   "}, {"title": "x" * 201}, {"title": "x", "owner_id": "y"}],
)
def test_create_validates_its_input(alice: User, body: dict[str, str]) -> None:
    response = alice().post("/api/v1/projects", json=body)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"


def test_malformed_project_id_is_a_validation_error(alice: User) -> None:
    response = alice().get("/api/v1/projects/not-a-uuid")
    assert response.status_code == 422


def test_workspace_names_suit_lightrag() -> None:
    # Lowercase letters and digits, starting with a letter, at most 41 characters.
    for _ in range(100):
        name = workspace_name(uuid.uuid4())
        assert re.fullmatch(r"[a-z][a-z0-9]{0,40}", name), name
    project_id = uuid.UUID("01a2381e-6f50-7550-a2cb-5d802d9f2edb")
    assert workspace_name(project_id) == "p01a2381e6f507550a2cb5d802d9f2edb"
