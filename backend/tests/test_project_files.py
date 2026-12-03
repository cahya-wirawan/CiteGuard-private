"""A project's thesis files, read-only (W3-03): the list an audit starts from and
the chapter text the workbench shows, against a real PostgreSQL."""

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from app.factory import create_app
from app.settings import Settings
from fastapi.testclient import TestClient
from httpx2 import Cookies
from pydantic import SecretStr
from sqlalchemy.engine import URL

pytestmark = pytest.mark.usefixtures("clean_env")

SECRET = "s" * 40
SAMPLE = Path(__file__).resolve().parents[2] / "mcp-servers/latex-mcp/tests/fixtures/sample"


def build(database: URL, projects_root: Path | None) -> TestClient:
    settings = Settings(
        database_url=database.render_as_string(hide_password=False),
        jwt_secret_key=SecretStr(SECRET),
        projects_root=projects_root,
    )
    return TestClient(create_app(settings))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "projects"


@pytest.fixture
def api(migrated_database: URL, root: Path) -> Iterator[TestClient]:
    with build(migrated_database, root) as client:
        yield client


def login(api: TestClient, email: str) -> Cookies:
    api.cookies.clear()
    response = api.post(
        "/api/v1/auth/dev/register", json={"email": email, "password": "correct horse"}
    )
    assert response.status_code == 201, response.text
    return Cookies(api.cookies)


def thesis(api: TestClient, root: Path) -> tuple[str, Path]:
    """A project whose directory holds the latex-mcp sample thesis."""
    response = api.post("/api/v1/projects", json={"title": "Thesis"})
    assert response.status_code == 201, response.text
    project_id: str = response.json()["id"]
    directory = root / project_id
    (directory / "chapters").mkdir(parents=True)
    for relative in ("chapters/related-work.tex", "references.bib"):
        (directory / relative).write_bytes((SAMPLE / relative).read_bytes())
    return project_id, directory


def test_the_files_an_audit_can_start_from_are_listed(api: TestClient, root: Path) -> None:
    login(api, "alice@example.org")
    project_id, directory = thesis(api, root)
    (directory / "notes.txt").write_text("not a chapter")
    (directory / ".git").mkdir()
    (directory / ".git" / "hidden.tex").write_text("never listed")
    (directory / "appendix.md").write_text("# Appendix\n")

    response = api.get(f"/api/v1/projects/{project_id}/files")

    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["path"] for item in body["items"]] == [
        "appendix.md",
        "references.bib",
        "chapters/related-work.tex",
    ]
    assert body["truncated"] is False
    tex = body["items"][2]
    assert tex["size"] == (SAMPLE / "chapters/related-work.tex").stat().st_size


def test_a_project_without_a_directory_has_no_files(api: TestClient) -> None:
    login(api, "alice@example.org")
    project_id = api.post("/api/v1/projects", json={"title": "Empty"}).json()["id"]

    response = api.get(f"/api/v1/projects/{project_id}/files")

    assert response.status_code == 200, response.text
    assert response.json() == {"items": [], "truncated": False}


def test_a_chapter_is_returned_byte_for_byte(api: TestClient, root: Path) -> None:
    login(api, "alice@example.org")
    project_id, directory = thesis(api, root)
    crlf = directory / "chapters" / "windows.tex"
    crlf.write_bytes(b"First line.\r\nSecond \\cite{k}.\r\n")

    sample = api.get(
        f"/api/v1/projects/{project_id}/files/source",
        params={"path": "./chapters\\related-work.tex"},
    )
    windows = api.get(
        f"/api/v1/projects/{project_id}/files/source", params={"path": "chapters/windows.tex"}
    )

    assert sample.status_code == 200, sample.text
    data = (SAMPLE / "chapters/related-work.tex").read_bytes()
    assert sample.json() == {
        "path": "chapters/related-work.tex",
        "content": data.decode(),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    assert windows.json()["content"] == "First line.\r\nSecond \\cite{k}.\r\n"


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("../other/chapters/x.tex", 422, "invalid_path"),
        ("/etc/passwd.tex", 422, "invalid_path"),
        ("chapters/related-work.pdf", 422, "invalid_path"),
        ("chapters/missing.tex", 404, "file_not_found"),
        ("escape.tex", 404, "file_not_found"),
        ("latin1.tex", 422, "not_utf8"),
        ("big.tex", 413, "file_too_large"),
    ],
)
def test_bad_or_unreadable_paths_are_refused(
    api: TestClient, root: Path, tmp_path: Path, path: str, status: int, code: str
) -> None:
    login(api, "alice@example.org")
    project_id, directory = thesis(api, root)
    outside = tmp_path / "secret.tex"
    outside.write_text("outside the project")
    os.symlink(outside, directory / "escape.tex")
    (directory / "latin1.tex").write_bytes("Caf\xe9".encode("latin-1"))
    with (directory / "big.tex").open("wb") as handle:
        handle.truncate(5 * 1024 * 1024 + 1)

    response = api.get(f"/api/v1/projects/{project_id}/files/source", params={"path": path})

    assert response.status_code == status, response.text
    assert response.json()["code"] == code


def test_a_symlink_out_of_the_project_is_not_listed(
    api: TestClient, root: Path, tmp_path: Path
) -> None:
    login(api, "alice@example.org")
    project_id, directory = thesis(api, root)
    outside = tmp_path / "secret.tex"
    outside.write_text("outside the project")
    os.symlink(outside, directory / "escape.tex")

    listed = api.get(f"/api/v1/projects/{project_id}/files").json()["items"]

    assert "escape.tex" not in [item["path"] for item in listed]


def test_another_users_project_files_look_missing(api: TestClient, root: Path) -> None:
    login(api, "alice@example.org")
    project_id, _ = thesis(api, root)
    login(api, "bob@example.org")

    listing = api.get(f"/api/v1/projects/{project_id}/files")
    source = api.get(
        f"/api/v1/projects/{project_id}/files/source",
        params={"path": "chapters/related-work.tex"},
    )

    assert (listing.status_code, listing.json()["code"]) == (404, "project_not_found")
    assert (source.status_code, source.json()["code"]) == (404, "project_not_found")


def test_without_a_projects_root_the_files_are_unavailable(migrated_database: URL) -> None:
    with build(migrated_database, None) as api:
        login(api, "alice@example.org")
        project_id = api.post("/api/v1/projects", json={"title": "Thesis"}).json()["id"]

        listing = api.get(f"/api/v1/projects/{project_id}/files")
        source = api.get(
            f"/api/v1/projects/{project_id}/files/source", params={"path": "chapters/x.tex"}
        )

    assert (listing.status_code, listing.json()["code"]) == (503, "projects_unavailable")
    assert (source.status_code, source.json()["code"]) == (503, "projects_unavailable")


def test_the_files_need_a_login(api: TestClient) -> None:
    api.cookies.clear()
    response = api.get(f"/api/v1/projects/{'0' * 8}-0000-7000-8000-{'0' * 12}/files")
    assert response.status_code == 401
