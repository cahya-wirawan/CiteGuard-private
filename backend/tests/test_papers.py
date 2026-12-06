"""Uploading reference papers: the row, the stored PDF and the queued ingest
command, against a real PostgreSQL and RabbitMQ; and listing them with their
ingestion state for the corpus view (W3-07)."""

import asyncio
import hashlib
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import aio_pika
import pytest
from app.db.models import Paper, PaperChunk
from app.db.repositories import PaperRepository
from app.db.session import create_engine, create_session_factory
from app.factory import create_app
from app.messaging.topology import INGEST_PAPER, declare_topology
from app.papers.storage import NotAPdf, PaperStorage, PdfTooLarge
from app.settings import Settings
from citeguard_contracts import IngestPaperRequested
from fastapi.testclient import TestClient
from httpx2 import Cookies
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.engine import URL

pytestmark = pytest.mark.usefixtures("clean_env")

SECRET = "s" * 40
PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
UNREACHABLE_MQ = "amqp://citeguard:x@127.0.0.1:1/"


def build(database: URL, rabbitmq_url: str, storage: Path, **overrides: Any) -> TestClient:
    settings = Settings(
        database_url=database.render_as_string(hide_password=False),
        rabbitmq_url=rabbitmq_url,
        paper_storage_dir=storage,
        jwt_secret_key=SecretStr(SECRET),
        **overrides,
    )
    return TestClient(create_app(settings))


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    return tmp_path / "papers"


@pytest.fixture
def api(migrated_database: URL, rabbitmq: str, storage: Path) -> Iterator[TestClient]:
    with build(migrated_database, rabbitmq, storage) as client:
        yield client


def login(api: TestClient, email: str) -> Cookies:
    api.cookies.clear()
    response = api.post(
        "/api/v1/auth/dev/register", json={"email": email, "password": "correct horse"}
    )
    assert response.status_code == 201, response.text
    return Cookies(api.cookies)


def new_project(api: TestClient) -> str:
    response = api.post("/api/v1/projects", json={"title": "Thesis"})
    assert response.status_code == 201, response.text
    project_id: str = response.json()["id"]
    return project_id


def upload(
    api: TestClient,
    project_id: str,
    content: bytes = PDF,
    content_type: str = "application/pdf",
    **fields: str,
) -> Any:
    data = {"cite_key": "vaswani2017attention", **fields}
    return api.post(
        f"/api/v1/projects/{project_id}/papers",
        files={"file": ("paper.pdf", content, content_type)},
        data=data,
    )


def queued(rabbitmq: str) -> list[aio_pika.abc.AbstractIncomingMessage]:
    """Takes every message in q.ingest.paper."""

    async def drain() -> list[aio_pika.abc.AbstractIncomingMessage]:
        connection = await aio_pika.connect(rabbitmq)
        async with connection:
            channel = await connection.channel()
            queue = (await declare_topology(channel)).queues[INGEST_PAPER.name]
            messages = []
            while (message := await queue.get(timeout=2, fail=False)) is not None:
                await message.ack()
                messages.append(message)
            return messages

    return asyncio.run(drain())


def papers(database: URL) -> list[Paper]:
    async def load() -> list[Paper]:
        engine = create_engine(database)
        try:
            async with create_session_factory(engine)() as session:
                return list((await session.scalars(select(Paper))).all())
        finally:
            await engine.dispose()

    return asyncio.run(load())


def stored_files(storage: Path) -> list[Path]:
    return [p for p in storage.rglob("*") if p.is_file()] if storage.exists() else []


def test_upload_creates_a_row_a_pdf_and_a_queued_message(
    api: TestClient, migrated_database: URL, rabbitmq: str, storage: Path
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    response = upload(api, project_id, title=" Attention Is All You Need ", year="2017", doi="")
    assert response.status_code == 201, response.text
    body = response.json()
    sha256 = hashlib.sha256(PDF).hexdigest()
    assert body["cite_key"] == "vaswani2017attention"
    assert body["title"] == "Attention Is All You Need"
    assert body["pub_year"] == 2017
    assert body["doi"] is None
    assert body["doc_sha256"] == sha256
    assert body["ingest_status"] == "PENDING"

    [row] = papers(migrated_database)
    assert str(row.id) == body["id"]
    assert str(row.project_id) == project_id
    assert row.ingest_status == "PENDING"

    [message] = queued(rabbitmq)
    command = IngestPaperRequested.model_validate_json(message.body)
    assert command.paper_id == row.id
    assert str(command.project_id) == project_id
    assert command.lightrag_workspace == f"p{row.project_id.hex}"
    assert command.doc_sha256 == sha256
    assert command.pdf_path == f"{project_id}/{row.id}.pdf"
    assert message.message_id == str(row.id)
    assert (storage / command.pdf_path).read_bytes() == PDF
    # Only the final PDF remains: the staging copy was moved, not copied.
    assert stored_files(storage) == [storage / command.pdf_path]


def test_another_users_project_is_not_found(
    api: TestClient, migrated_database: URL, rabbitmq: str, storage: Path
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    login(api, "bob@example.org")
    response = upload(api, project_id)
    assert response.status_code == 404
    assert response.json()["code"] == "project_not_found"
    assert papers(migrated_database) == []
    assert queued(rabbitmq) == []
    assert stored_files(storage) == []


def test_upload_needs_a_login(api: TestClient) -> None:
    api.cookies.clear()
    response = upload(api, "0190d6f2-0000-7000-8000-000000000000")
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("content", "content_type", "fields", "status", "code"),
    [
        (PDF, "text/plain", {}, 415, "unsupported_media_type"),
        (b"<html>not a pdf</html>", "application/pdf", {}, 422, "not_a_pdf"),
        (b"", "application/pdf", {}, 422, "not_a_pdf"),
        (PDF, "application/pdf", {"cite_key": "has space"}, 422, "validation_failed"),
        (PDF, "application/pdf", {"year": "17"}, 422, "validation_failed"),
    ],
)
def test_invalid_uploads_are_refused_and_leave_nothing(
    api: TestClient,
    migrated_database: URL,
    rabbitmq: str,
    storage: Path,
    content: bytes,
    content_type: str,
    fields: dict[str, str],
    status: int,
    code: str,
) -> None:
    login(api, "alice@example.org")
    response = upload(api, new_project(api), content, content_type, **fields)
    assert response.status_code == status, response.text
    assert response.json()["code"] == code
    assert papers(migrated_database) == []
    assert queued(rabbitmq) == []
    assert stored_files(storage) == []


def test_a_duplicate_cite_key_is_a_conflict(
    api: TestClient, migrated_database: URL, rabbitmq: str, storage: Path
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    assert upload(api, project_id).status_code == 201
    response = upload(api, project_id)
    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_cite_key"
    assert len(papers(migrated_database)) == 1
    assert len(queued(rabbitmq)) == 1
    assert len(stored_files(storage)) == 1
    # The same key in another project is fine.
    assert upload(api, new_project(api)).status_code == 201


def test_size_limits(migrated_database: URL, rabbitmq: str, storage: Path) -> None:
    with build(migrated_database, rabbitmq, storage, paper_max_mb=1) as api:
        login(api, "alice@example.org")
        project_id = new_project(api)
        megabyte = 1024 * 1024
        # Over the PDF limit but within the request limit: the route refuses it.
        response = upload(api, project_id, PDF + b"0" * (megabyte - len(PDF) + 1))
        assert response.status_code == 413
        assert response.json()["code"] == "pdf_too_large"
        # Far over: FastAPI stops reading the body.
        response = upload(api, project_id, PDF + b"0" * (2 * megabyte))
        assert response.status_code == 413
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["code"] == "body_too_large"
        # A chunked body has no Content-Length; it is cut off once it passes the limit.
        response = api.post(
            f"/api/v1/projects/{project_id}/papers",
            content=iter([b"x" * megabyte] * 3),
            headers={"content-type": "multipart/form-data; boundary=x"},
        )
        assert response.status_code == 413
        assert response.json()["code"] == "body_too_large"
        # Exactly at the limit is accepted.
        response = upload(api, project_id, PDF + b"0" * (megabyte - len(PDF)))
        assert response.status_code == 201, response.text
    assert len(papers(migrated_database)) == 1
    assert len(stored_files(storage)) == 1


def test_without_rabbitmq_nothing_is_kept(migrated_database: URL, storage: Path) -> None:
    with build(migrated_database, UNREACHABLE_MQ, storage) as api:
        login(api, "alice@example.org")
        response = upload(api, new_project(api))
    assert response.status_code == 503
    assert response.json()["code"] == "broker_unavailable"
    assert "127.0.0.1" not in response.text
    assert papers(migrated_database) == []
    assert stored_files(storage) == []


def test_ready_checks_the_database_and_rabbitmq(
    api: TestClient, migrated_database: URL, storage: Path
) -> None:
    response = api.get("/api/v1/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "rabbitmq": "ok"}}
    with build(migrated_database, UNREACHABLE_MQ, storage) as client:
        response = client.get("/api/v1/health/ready")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "rabbitmq": "unavailable"}


def test_staging_checks_the_pdf(tmp_path: Path) -> None:
    import io

    storage = PaperStorage(tmp_path)
    with pytest.raises(NotAPdf):
        storage.stage(io.BytesIO(b"GIF89a"), 100)
    with pytest.raises(PdfTooLarge):
        storage.stage(io.BytesIO(PDF), len(PDF) - 1)
    staged = storage.stage(io.BytesIO(PDF), len(PDF))
    assert staged.size == len(PDF)
    assert staged.sha256 == hashlib.sha256(PDF).hexdigest()
    # Only the accepted upload is left in staging.
    assert list((tmp_path / ".staging").iterdir()) == [staged.path]


# ---------------------------------------------------------------- the corpus list


def seed_chunks(database: URL, project_id: str) -> None:
    """Moves the project's papers on as the ingest worker would: the first INDEXED
    with three chunks on two of its five pages, the second FAILED, the rest stay
    PENDING."""

    async def seed() -> None:
        engine = create_engine(database)
        try:
            async with create_session_factory(engine)() as session, session.begin():
                repository = PaperRepository(session)
                rows = await repository.list_for_project(uuid.UUID(project_id))
                indexed, failed = rows[0], rows[1]
                session.add_all(
                    PaperChunk(
                        paper_id=indexed.id,
                        page_number=1 + index // 2,
                        chunk_index=index,
                        content=f"chunk {index}",
                        embedding=[1.0] + [0.0] * 1023,
                    )
                    for index in range(3)
                )
                await repository.set_ingest_status(indexed.id, "INDEXED", page_count=5)
                await repository.set_graph_status(indexed.id, "FAILED", error="graph failed")
                await repository.set_ingest_status(
                    failed.id, "FAILED", error="the PDF has no extractable text"
                )
        finally:
            await engine.dispose()

    asyncio.run(seed())


def test_the_list_shows_each_papers_ingestion_state(
    api: TestClient, migrated_database: URL
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    assert api.get(f"/api/v1/projects/{project_id}/papers").json() == {"items": []}
    for key in ("lee2024", "chen2023", "zhou2025"):
        response = upload(api, project_id, cite_key=key, title=f"Paper {key}", year="2024")
        assert response.status_code == 201, response.text
        uploaded = response.json()
        assert uploaded["chunk_count"] == 0
        assert uploaded["page_count"] is None and uploaded["ingest_error"] is None
        assert uploaded["graph_status"] == "PENDING" and uploaded["graph_error"] is None
    seed_chunks(migrated_database, project_id)

    response = api.get(f"/api/v1/projects/{project_id}/papers")
    assert response.status_code == 200
    items = response.json()["items"]
    # By cite key.
    assert [item["cite_key"] for item in items] == ["chen2023", "lee2024", "zhou2025"]
    states = {
        item["cite_key"]: (
            item["ingest_status"],
            item["page_count"],
            item["chunk_count"],
            item["ingest_error"],
            item["graph_status"],
            item["graph_error"],
        )
        for item in items
    }
    # A failed graph leaves the paper INDEXED: it is still searchable.
    assert states == {
        "chen2023": ("INDEXED", 5, 3, None, "FAILED", "graph failed"),
        "lee2024": ("FAILED", None, 0, "the PDF has no extractable text", "PENDING", None),
        "zhou2025": ("PENDING", None, 0, None, "PENDING", None),
    }
    assert items[0]["title"] == "Paper chen2023" and items[0]["pub_year"] == 2024


def test_the_list_belongs_to_the_projects_owner(migrated_database: URL, storage: Path) -> None:
    # Listing needs no broker.
    with build(migrated_database, UNREACHABLE_MQ, storage) as api:
        login(api, "alice@example.org")
        project_id = new_project(api)
        assert api.get(f"/api/v1/projects/{project_id}/papers").status_code == 200
        login(api, "bob@example.org")
        response = api.get(f"/api/v1/projects/{project_id}/papers")
        assert response.status_code == 404
        assert response.json()["code"] == "project_not_found"
        missing = api.get("/api/v1/projects/0190d6f2-0000-7000-8000-000000000000/papers")
        assert missing.status_code == 404
        api.cookies.clear()
        assert api.get(f"/api/v1/projects/{project_id}/papers").status_code == 401


# ------------------------------------------- papers approved from the bibliography


def import_papers(api: TestClient, project_id: str, *items: dict[str, Any]) -> Any:
    return api.post(f"/api/v1/projects/{project_id}/papers/import", json={"papers": list(items)})


ARXIV = {"cite_key": "lindqvist2021", "pdf_url": "https://arxiv.org/pdf/2105.01234",
         "title": "Dense Retrieval for Claim Verification", "year": 2021}  # fmt: skip
OPEN = {"cite_key": "okafor2019", "pdf_url": "https://journal.example/42.pdf", "doi": "10.1234/x"}


def test_import_creates_pending_rows_and_download_commands(
    api: TestClient, migrated_database: URL, rabbitmq: str, storage: Path
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    response = import_papers(api, project_id, ARXIV, OPEN)
    assert response.status_code == 201, response.text
    items = response.json()["items"]
    assert [
        (i["cite_key"], i["ingest_status"], i["doc_sha256"], i["source_url"]) for i in items
    ] == [
        ("lindqvist2021", "PENDING", None, ARXIV["pdf_url"]),
        ("okafor2019", "PENDING", None, OPEN["pdf_url"]),
    ]
    commands = [IngestPaperRequested.model_validate_json(m.body) for m in queued(rabbitmq)]
    assert {(c.cite_key, c.source_url, c.doc_sha256) for c in commands} == {
        ("lindqvist2021", ARXIV["pdf_url"], None), ("okafor2019", OPEN["pdf_url"], None),
    }  # fmt: skip
    assert all(c.pdf_path == f"{project_id}/{c.paper_id}.pdf" for c in commands)
    rows = {paper.cite_key: paper for paper in papers(migrated_database)}
    assert rows["lindqvist2021"].pub_year == 2021 and rows["okafor2019"].doi == "10.1234/x"
    assert stored_files(storage) == []  # the ingest worker downloads them
    listed = api.get(f"/api/v1/projects/{project_id}/papers").json()["items"]
    assert {p["cite_key"]: p["source_url"] for p in listed} == {
        "lindqvist2021": ARXIV["pdf_url"], "okafor2019": OPEN["pdf_url"],
    }  # fmt: skip


def test_an_import_is_all_or_nothing(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    assert upload(api, project_id, cite_key="okafor2019").status_code == 201
    queued(rabbitmq)
    conflict = import_papers(api, project_id, ARXIV, OPEN)
    assert (conflict.status_code, conflict.json()["code"]) == (409, "duplicate_cite_key")
    twice = import_papers(api, project_id, ARXIV, ARXIV)
    assert (twice.status_code, twice.json()["code"]) == (422, "duplicate_cite_key")
    for bad in (
        {**ARXIV, "pdf_url": "http://arxiv.org/pdf/2105.01234"},
        {**ARXIV, "pdf_url": "https://user:pw@arxiv.org/pdf/2105.01234"},
        {**ARXIV, "pdf_url": "file:///etc/passwd"},
        {**ARXIV, "cite_key": "bad key"},
        {**ARXIV, "unexpected": 1},
    ):
        assert import_papers(api, project_id, bad).status_code == 422, bad
    assert (
        api.post(f"/api/v1/projects/{project_id}/papers/import", json={"papers": []}).status_code
        == 422
    )
    assert [p.cite_key for p in papers(migrated_database)] == ["okafor2019"]
    assert queued(rabbitmq) == []
    # Another user's project is not found.
    login(api, "bob@example.org")
    assert import_papers(api, project_id, ARXIV).status_code == 404


def test_an_import_without_rabbitmq_keeps_nothing(migrated_database: URL, storage: Path) -> None:
    with build(migrated_database, UNREACHABLE_MQ, storage) as api:
        login(api, "alice@example.org")
        response = import_papers(api, new_project(api), ARXIV)
    assert (response.status_code, response.json()["code"]) == (503, "broker_unavailable")
    assert papers(migrated_database) == []
