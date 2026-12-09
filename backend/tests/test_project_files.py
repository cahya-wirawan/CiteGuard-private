"""A project's thesis files (W3-03, W4-01): the list an audit starts from, the
chapter text the workbench shows, and uploaded chapters, against a real PostgreSQL."""

import asyncio
import hashlib
import io
import os
import re
import uuid
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from app.api.files import chapter_exists
from app.db.models import AuditRun, Project
from app.db.session import create_engine, create_session_factory
from app.factory import create_app
from app.settings import Settings
from app.thesis.uploads import MAX_VERSIONS, ThesisUploads, UploadedFile, UploadRejected
from fastapi.testclient import TestClient
from httpx2 import Cookies
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.engine import URL

pytestmark = pytest.mark.usefixtures("clean_env")

SECRET = "s" * 40
SAMPLE = Path(__file__).resolve().parents[2] / "mcp-servers/latex-mcp/tests/fixtures/sample"


def build(
    database: URL, projects_root: Path | None, uploads_root: Path | None = None
) -> TestClient:
    settings = Settings(
        database_url=database.render_as_string(hide_password=False),
        jwt_secret_key=SecretStr(SECRET),
        projects_root=projects_root,
        thesis_uploads_root=uploads_root,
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


# --- uploads (POST /projects/{id}/files) -------------------------------------

CHAPTER = (SAMPLE / "chapters/related-work.tex").read_bytes()
BIB = (SAMPLE / "references.bib").read_bytes()


@pytest.fixture
def uploads_api(migrated_database: URL, tmp_path: Path) -> Iterator[TestClient]:
    with build(migrated_database, tmp_path / "projects", tmp_path / "uploads") as client:
        yield client


def new_project(api: TestClient) -> str:
    response = api.post("/api/v1/projects", json={"title": "Thesis"})
    assert response.status_code == 201, response.text
    project_id: str = response.json()["id"]
    return project_id


def upload(api: TestClient, project_id: str, **files: tuple[str, bytes]) -> Any:
    return api.post(
        f"/api/v1/projects/{project_id}/files",
        files={field: (name, data, "text/plain") for field, (name, data) in files.items()},
    )


def test_an_uploaded_chapter_and_bib_can_be_listed_and_read(
    uploads_api: TestClient, tmp_path: Path
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)

    response = upload(
        uploads_api, project_id,
        chapter=("Related Work (v2).tex", CHAPTER), bibliography=("refs.bib", BIB),
    )  # fmt: skip

    assert response.status_code == 201, response.text
    body = response.json()
    chapter, bib = body["chapter"]["path"], body["bibliography"]["path"]
    assert re.fullmatch(r"uploads/\d{8}-\d{6}/Related-Work-v2\.tex", chapter)
    assert bib == chapter.rsplit("/", 1)[0] + "/refs.bib"
    assert body["chapter"]["size"] == len(CHAPTER)
    stored = tmp_path / "uploads" / project_id / chapter
    assert stored.read_bytes() == CHAPTER
    listing = uploads_api.get(f"/api/v1/projects/{project_id}/files").json()
    assert [item["path"] for item in listing["items"]] == [chapter, bib]
    source = uploads_api.get(
        f"/api/v1/projects/{project_id}/files/source", params={"path": chapter}
    ).json()
    assert source["content"].encode() == CHAPTER
    assert source["sha256"] == hashlib.sha256(CHAPTER).hexdigest()


def test_each_upload_is_a_new_version_listed_first(uploads_api: TestClient, tmp_path: Path) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    # The project directory is listed after the uploads, without its own uploads/.
    checkout = tmp_path / "projects" / project_id
    (checkout / "uploads").mkdir(parents=True)
    (checkout / "uploads" / "shadowed.tex").write_bytes(CHAPTER)
    (checkout / "main.tex").write_bytes(CHAPTER)

    first = upload(uploads_api, project_id, chapter=("chapter.tex", CHAPTER)).json()
    second = upload(uploads_api, project_id, chapter=("chapter.tex", b"Edited.\n")).json()

    assert first["bibliography"] is None
    assert first["chapter"]["path"] != second["chapter"]["path"]
    listing = uploads_api.get(f"/api/v1/projects/{project_id}/files").json()
    assert [item["path"] for item in listing["items"]] == [
        second["chapter"]["path"],
        first["chapter"]["path"],
        "main.tex",
    ]
    old = uploads_api.get(
        f"/api/v1/projects/{project_id}/files/source", params={"path": first["chapter"]["path"]}
    ).json()
    assert old["content"].encode() == CHAPTER


@pytest.mark.parametrize(
    ("files", "status", "code"),
    [
        ({"chapter": ("notes.txt", b"text")}, 422, "invalid_file_type"),
        ({"chapter": ("chapter.md", b"# text")}, 422, "invalid_file_type"),
        (
            {"chapter": ("chapter.tex", b"x"), "bibliography": ("r.tex", b"x")},
            422,
            "invalid_file_type",
        ),
        ({"chapter": ("chapter.tex", b"  \n")}, 422, "empty_file"),
        ({"chapter": ("chapter.tex", "Grüße".encode("latin-1"))}, 422, "not_utf8"),
        ({"chapter": ("chapter.tex", b"x" * (5 * 1024 * 1024 + 1))}, 413, "file_too_large"),
    ],
)
def test_bad_uploads_are_refused_and_nothing_is_stored(
    uploads_api: TestClient,
    tmp_path: Path,
    files: dict[str, tuple[str, bytes]],
    status: int,
    code: str,
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    response = upload(uploads_api, project_id, **files)
    assert (response.status_code, response.json()["code"]) == (status, code), response.text
    assert not (tmp_path / "uploads" / project_id).exists()


def test_a_path_in_the_name_is_dropped(uploads_api: TestClient, tmp_path: Path) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    response = upload(uploads_api, project_id, chapter=("../../etc/x.tex", CHAPTER))
    path = response.json()["chapter"]["path"]
    assert path.endswith("/x.tex") and ".." not in path
    assert (tmp_path / "uploads" / project_id / path).is_file()


def test_uploads_belong_to_their_project(uploads_api: TestClient) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    path = upload(uploads_api, project_id, chapter=("c.tex", CHAPTER)).json()["chapter"]["path"]
    login(uploads_api, "bob@example.org")
    theirs = upload(uploads_api, project_id, chapter=("c.tex", CHAPTER))
    source = uploads_api.get(f"/api/v1/projects/{project_id}/files/source", params={"path": path})
    assert (theirs.status_code, theirs.json()["code"]) == (404, "project_not_found")
    assert (source.status_code, source.json()["code"]) == (404, "project_not_found")
    uploads_api.cookies.clear()
    assert upload(uploads_api, project_id, chapter=("c.tex", CHAPTER)).status_code == 401


def test_without_an_uploads_root_uploads_are_unavailable(api: TestClient, root: Path) -> None:
    login(api, "alice@example.org")
    project_id, _ = thesis(api, root)
    response = upload(api, project_id, chapter=("c.tex", CHAPTER))
    assert (response.status_code, response.json()["code"]) == (503, "uploads_unavailable")
    # Without uploads, uploads/ in the project directory is an ordinary directory.
    (root / project_id / "uploads").mkdir()
    (root / project_id / "uploads" / "x.tex").write_bytes(CHAPTER)
    paths = [
        item["path"] for item in api.get(f"/api/v1/projects/{project_id}/files").json()["items"]
    ]
    assert "uploads/x.tex" in paths


def test_with_only_uploads_the_files_are_listed(migrated_database: URL, tmp_path: Path) -> None:
    with build(migrated_database, None, tmp_path / "uploads") as api:
        login(api, "alice@example.org")
        project_id = new_project(api)
        assert api.get(f"/api/v1/projects/{project_id}/files").json()["items"] == []
        path = upload(api, project_id, chapter=("c.tex", CHAPTER)).json()["chapter"]["path"]
        listing = api.get(f"/api/v1/projects/{project_id}/files").json()
        checkout = api.get(
            f"/api/v1/projects/{project_id}/files/source", params={"path": "chapters/x.tex"}
        )
    assert [item["path"] for item in listing["items"]] == [path]
    assert (checkout.status_code, checkout.json()["code"]) == (503, "projects_unavailable")


async def test_an_uploaded_chapter_counts_as_present_for_an_audit(tmp_path: Path) -> None:
    settings = Settings(
        jwt_secret_key=SecretStr(SECRET), projects_root=None, thesis_uploads_root=tmp_path
    )
    project_id = "0190a5f1-0000-7000-8000-000000000001"
    paths = ThesisUploads(tmp_path).store(uuid.UUID(project_id), [UploadedFile("c.tex", CHAPTER)])
    assert await chapter_exists(settings, project_id, paths[0]) is True
    assert await chapter_exists(settings, project_id, "uploads/19990101-000000/c.tex") is False
    # The project directory is not configured, so a checkout path cannot be checked.
    assert await chapter_exists(settings, project_id, "chapters/c.tex") is None


def test_the_number_of_versions_is_bounded(tmp_path: Path) -> None:
    uploads = ThesisUploads(tmp_path)
    project = uuid.UUID("0190a5f1-0000-7000-8000-000000000001")
    for n in range(MAX_VERSIONS):
        (tmp_path / str(project) / "uploads" / f"v{n}").mkdir(parents=True)
    with pytest.raises(UploadRejected, match="already has"):
        uploads.store(project, [UploadedFile("c.tex", CHAPTER)])
    same_second = ThesisUploads(tmp_path / "other")
    now = datetime(2026, 12, 5, 18, 30, 12, tzinfo=UTC)
    first = same_second.store(project, [UploadedFile("c.tex", CHAPTER)], now)
    second = same_second.store(project, [UploadedFile("c.tex", CHAPTER)], now)
    assert first == ["uploads/20261205-183012/c.tex"]
    assert second == ["uploads/20261205-183012-2/c.tex"]


# --- a whole project as a zip (POST /projects/{id}/files/archive) -----------


def zipped(entries: dict[str, bytes], **options: Any) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, **options) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def upload_project(api: TestClient, project_id: str, data: bytes, name: str = "thesis.zip") -> Any:
    return api.post(
        f"/api/v1/projects/{project_id}/files/archive",
        files={"archive": (name, data, "application/zip")},
    )


def test_a_project_keeps_its_text_files_and_folders(
    uploads_api: TestClient, tmp_path: Path
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    archive = zipped({
        "main.tex": b"\\input{chapters/related-work}\n",
        "chapters/related-work.tex": CHAPTER,
        "chapters/notes.md": b"# Notes\n",
        "references.bib": BIB,
        "figures/plot.png": b"\x89PNG",
        "thesis.cls": b"% class\n",
        ".git/config": b"[core]\n",
        "__MACOSX/chapters/._related-work.tex": b"\x00\x05",
        "chapters/latin1.tex": "Grüße".encode("latin-1"),
        "chapters/empty.tex": b"\n",
    })  # fmt: skip

    response = upload_project(uploads_api, project_id, archive)

    assert response.status_code == 201, response.text
    body = response.json()
    paths = [item["path"] for item in body["items"]]
    version = paths[0].rsplit("/", 1)[0]
    assert re.fullmatch(r"uploads/\d{8}-\d{6}", version)
    # Listing order: the version's own files, then its folders.
    assert paths == [
        f"{version}/main.tex",
        f"{version}/references.bib",
        f"{version}/chapters/notes.md",
        f"{version}/chapters/related-work.tex",
    ]
    assert {(s["path"], s["reason"]) for s in body["skipped"]} == {
        ("chapters/latin1.tex", "not_utf8"),
        ("chapters/empty.tex", "empty"),
    }
    assert body["ignored"] == 4
    stored = tmp_path / "uploads" / project_id / version / "chapters" / "related-work.tex"
    assert stored.read_bytes() == CHAPTER
    listing = uploads_api.get(f"/api/v1/projects/{project_id}/files").json()
    assert [item["path"] for item in listing["items"]] == paths
    source = uploads_api.get(
        f"/api/v1/projects/{project_id}/files/source", params={"path": paths[3]}
    ).json()
    assert source["content"].encode() == CHAPTER


def test_a_zipped_folder_loses_its_top_level_name(uploads_api: TestClient) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    archive = zipped({"My Thesis/main.tex": CHAPTER, "My Thesis/chapters/a b.tex": CHAPTER})
    paths = [
        item["path"] for item in upload_project(uploads_api, project_id, archive).json()["items"]
    ]
    assert [path.split("/", 2)[2] for path in paths] == ["main.tex", "chapters/a-b.tex"]


def test_hostile_entry_names_are_never_used_as_paths(
    uploads_api: TestClient, tmp_path: Path
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../../escape.tex", CHAPTER)
        archive.writestr("/etc/absolute.tex", CHAPTER)
        archive.writestr("C:/windows.tex", CHAPTER)
        archive.writestr("a/../../up.tex", CHAPTER)
        link = zipfile.ZipInfo("link.tex")
        link.external_attr = (0o120777) << 16
        archive.writestr(link, "/etc/passwd")
        archive.writestr("Chapter.tex", CHAPTER)
        archive.writestr("chapter.TEX", CHAPTER)
        archive.writestr("ok.tex", CHAPTER)

    body = upload_project(uploads_api, project_id, buffer.getvalue()).json()

    assert [item["path"].split("/", 2)[2] for item in body["items"]] == ["Chapter.tex", "ok.tex"]
    assert {(s["path"], s["reason"]) for s in body["skipped"]} == {
        ("../../escape.tex", "unsafe_path"),
        ("/etc/absolute.tex", "unsafe_path"),
        ("C:/windows.tex", "unsafe_path"),
        ("a/../../up.tex", "unsafe_path"),
        ("link.tex", "symlink"),
        ("chapter.TEX", "duplicate"),
    }
    written = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.tex"))
    assert all(path.startswith(f"uploads/{project_id}/uploads/") for path in written)
    assert len(written) == 2


def test_a_file_that_expands_past_the_limit_is_read_no_further(
    uploads_api: TestClient, tmp_path: Path
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    # 6 MB of one byte compresses to a few kilobytes.
    archive = zipped({"bomb.tex": b"a" * (6 * 1024 * 1024), "ok.tex": CHAPTER})
    assert len(archive) < 100_000
    body = upload_project(uploads_api, project_id, archive).json()
    assert [s["reason"] for s in body["skipped"]] == ["too_large"]
    assert [item["path"].rsplit("/", 1)[1] for item in body["items"]] == ["ok.tex"]


@pytest.mark.parametrize(
    ("name", "data", "status", "code"),
    [
        ("thesis.tar.gz", b"\x1f\x8b", 422, "invalid_file_type"),
        ("thesis.zip", b"not a zip", 422, "invalid_archive"),
        (
            "thesis.zip",
            zipped({"figure.png": b"\x89PNG", "notes.txt": b"x"}),
            422,
            "no_thesis_files",
        ),
        ("thesis.zip", zipped({f"f{n}.png": b"" for n in range(5001)}), 422, "too_many_files"),
    ],
)
def test_bad_projects_are_refused_and_nothing_is_stored(
    uploads_api: TestClient, tmp_path: Path, name: str, data: bytes, status: int, code: str
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    response = upload_project(uploads_api, project_id, data, name)
    assert (response.status_code, response.json()["code"]) == (status, code), response.text
    assert not (tmp_path / "uploads" / project_id).exists()


def test_project_uploads_need_their_project_and_an_uploads_root(
    uploads_api: TestClient, api: TestClient, root: Path
) -> None:
    archive = zipped({"main.tex": CHAPTER})
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    login(uploads_api, "bob@example.org")
    theirs = upload_project(uploads_api, project_id, archive)
    assert (theirs.status_code, theirs.json()["code"]) == (404, "project_not_found")
    uploads_api.cookies.clear()
    assert upload_project(uploads_api, project_id, archive).status_code == 401

    login(api, "carol@example.org")
    own, _ = thesis(api, root)
    unavailable = upload_project(api, own, archive)
    assert (unavailable.status_code, unavailable.json()["code"]) == (503, "uploads_unavailable")


def test_deleting_a_projects_last_file_in_a_folder_removes_the_folder(
    uploads_api: TestClient, tmp_path: Path
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    archive = zipped({"main.tex": CHAPTER, "chapters/a.tex": CHAPTER})
    paths = [
        item["path"] for item in upload_project(uploads_api, project_id, archive).json()["items"]
    ]
    version = tmp_path / "uploads" / project_id / paths[0].rsplit("/", 1)[0]

    assert delete(uploads_api, project_id, paths[1]).status_code == 204
    assert not (version / "chapters").exists() and (version / "main.tex").is_file()
    assert delete(uploads_api, project_id, paths[0]).status_code == 204
    assert not version.exists()


def test_unsafe_upload_names_are_refused_by_the_store() -> None:
    for name in ("../x.tex", "a//b.tex", ".hidden/x.tex", "a b.tex", "/x.tex"):
        with pytest.raises(ValueError, match="unsafe upload name"):
            UploadedFile(name, CHAPTER)


# --- deleting uploads (DELETE /projects/{id}/files) --------------------------


def delete(api: TestClient, project_id: str, path: str) -> Any:
    return api.delete(f"/api/v1/projects/{project_id}/files", params={"path": path})


def test_an_uploaded_file_is_deleted_and_its_empty_version_with_it(
    uploads_api: TestClient, tmp_path: Path
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    body = upload(
        uploads_api, project_id, chapter=("c.tex", CHAPTER), bibliography=("r.bib", BIB)
    ).json()
    chapter, bib = body["chapter"]["path"], body["bibliography"]["path"]
    version = tmp_path / "uploads" / project_id / chapter.rsplit("/", 1)[0]

    assert delete(uploads_api, project_id, chapter).status_code == 204
    assert not (version / "c.tex").exists() and (version / "r.bib").is_file()
    listing = uploads_api.get(f"/api/v1/projects/{project_id}/files").json()
    assert [item["path"] for item in listing["items"]] == [bib]
    gone = delete(uploads_api, project_id, chapter)
    assert (gone.status_code, gone.json()["code"]) == (404, "file_not_found")

    assert delete(uploads_api, project_id, bib).status_code == 204
    assert not version.exists()
    assert (tmp_path / "uploads" / project_id / "uploads").is_dir()


def test_only_uploaded_files_can_be_deleted(uploads_api: TestClient, tmp_path: Path) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    checkout = tmp_path / "projects" / project_id
    checkout.mkdir(parents=True)
    (checkout / "main.tex").write_bytes(CHAPTER)
    path = upload(uploads_api, project_id, chapter=("c.tex", CHAPTER)).json()["chapter"]["path"]
    for target, status, code in [
        ("main.tex", 422, "not_uploaded"),
        ("uploads/../main.tex", 422, "invalid_path"),
        ("uploads", 422, "invalid_path"),
        ("uploads/19990101-000000/c.tex", 404, "file_not_found"),
    ]:
        response = delete(uploads_api, project_id, target)
        assert (response.status_code, response.json()["code"]) == (status, code), target
    assert (checkout / "main.tex").is_file()
    login(uploads_api, "bob@example.org")
    theirs = delete(uploads_api, project_id, path)
    assert (theirs.status_code, theirs.json()["code"]) == (404, "project_not_found")
    assert (tmp_path / "uploads" / project_id / path).is_file()


def test_a_file_a_running_audit_reads_is_kept(
    uploads_api: TestClient, migrated_database: URL, tmp_path: Path
) -> None:
    login(uploads_api, "alice@example.org")
    project_id = new_project(uploads_api)
    body = upload(
        uploads_api, project_id, chapter=("c.tex", CHAPTER), bibliography=("r.bib", BIB)
    ).json()
    chapter, bib = body["chapter"]["path"], body["bibliography"]["path"]

    async def add_run(status: str) -> None:
        engine = create_engine(migrated_database.render_as_string(hide_password=False))
        async with create_session_factory(engine)() as session, session.begin():
            owner = await session.scalar(
                select(Project.owner_id).where(Project.id == uuid.UUID(project_id))
            )
            session.add(AuditRun(
                project_id=uuid.UUID(project_id), triggered_by=owner, status=status,
                file_path=chapter, bib_path=bib, ablation_profile="full",
            ))  # fmt: skip
        await engine.dispose()

    asyncio.run(add_run("RUNNING"))
    for path in (chapter, bib):
        response = delete(uploads_api, project_id, path)
        assert (response.status_code, response.json()["code"]) == (409, "file_in_use"), path
    assert (tmp_path / "uploads" / project_id / chapter).is_file()


def test_without_an_uploads_root_nothing_is_deleted(api: TestClient, root: Path) -> None:
    login(api, "alice@example.org")
    project_id, directory = thesis(api, root)
    response = delete(api, project_id, "uploads/x/c.tex")
    assert (response.status_code, response.json()["code"]) == (503, "uploads_unavailable")
