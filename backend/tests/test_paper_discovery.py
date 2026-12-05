"""Finding a chapter's cited papers (W4-01): the cite keys from latex-mcp, the
lookups through academic-search-mcp, and the routes that serve them.

latex-mcp runs in-process on the sample thesis; academic-search-mcp runs
in-process on fake sources, so no scholarly API is called.
"""

import asyncio
import shutil
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from academic_search_mcp.server import build_server as build_academic
from academic_search_mcp.sources import Sources, UpstreamError
from app.api import discovery as routes
from app.db.models import Paper
from app.db.session import create_engine, create_session_factory
from app.factory import create_app
from app.papers.discovery import (
    CitedEntry,
    DiscoveryError,
    LookupRequest,
    LookupResult,
    McpServer,
    cited_entries,
    look_up,
    title_key,
)
from app.settings import Settings
from citeguard_contracts import CandidateCitation, ExternalPaperRecord
from fastapi.testclient import TestClient
from fastmcp.utilities.tests import ASGIServer, asgi_server
from latex_mcp.server import build_server as build_latex
from pydantic import SecretStr
from sqlalchemy.engine import URL

SAMPLE = Path(__file__).resolve().parents[2] / "mcp-servers/latex-mcp/tests/fixtures/sample"
PROJECT = "0190a5f1-0000-7000-8000-0000000000d1"
TOKEN = "test-token"


def server(served: ASGIServer) -> McpServer:
    return McpServer(served.url, TOKEN, lambda headers: served.http_client(headers=headers))


@pytest.fixture
async def latex(tmp_path: Path) -> AsyncIterator[McpServer]:
    shutil.copytree(SAMPLE, tmp_path / PROJECT)
    async with asgi_server(build_latex(TOKEN, projects_root=tmp_path)) as served:
        yield server(served)


def record(identifier: str, **fields: Any) -> ExternalPaperRecord:
    return ExternalPaperRecord(
        identifier=identifier, source="openalex", title=fields.pop("title", "A Paper"), **fields
    )


class FakeSources:
    """What OpenAlex, Semantic Scholar and arXiv would answer, by request."""

    def __init__(self) -> None:
        self.works: dict[str, ExternalPaperRecord] = {}
        self.hits: list[CandidateCitation] = []
        self.calls: list[str] = []
        self.fail = False

    async def openalex_work(self, path: str, identifier: str) -> ExternalPaperRecord | None:
        self.calls.append(f"openalex {path}")
        if self.fail:
            raise UpstreamError("OpenAlex answered 500")
        return self.works.get(path.lower())

    async def semantic_scholar_paper(
        self, path: str, identifier: str
    ) -> ExternalPaperRecord | None:
        self.calls.append(f"s2 {path}")
        return None

    async def arxiv_paper(self, arxiv_id: str) -> ExternalPaperRecord | None:
        self.calls.append(f"arxiv {arxiv_id}")
        return None

    async def search(self, query: str, year_min: int | None, limit: int) -> list[CandidateCitation]:
        self.calls.append(f"search {query}")
        return self.hits[:limit]


@pytest.fixture
def sources() -> FakeSources:
    return FakeSources()


@pytest.fixture
async def academic(sources: FakeSources) -> AsyncIterator[McpServer]:
    async with asgi_server(build_academic(TOKEN, sources=cast(Sources, sources))) as served:
        yield server(served)


# --- cited_entries ------------------------------------------------------------------


async def test_the_cited_keys_come_in_order_with_their_bib_entries(latex: McpServer) -> None:
    entries = await cited_entries(latex, PROJECT, "chapters/related-work.tex", "references.bib")
    by_key = {entry.cite_key: entry for entry in entries}
    assert [entry.cite_key for entry in entries] == list(dict.fromkeys(by_key))
    assert set(by_key) >= {"okafor2019", "lindqvist2021", "marsh2022", "novak2020", "dubois2023"}
    assert by_key["okafor2019"].doi == "10.1234/jcs.2019.042"
    assert by_key["lindqvist2021"].arxiv_id == "2105.01234"
    assert by_key["lindqvist2021"].title == "Dense Retrieval for Claim Verification"
    assert by_key["dubois2023"].in_bib and by_key["dubois2023"].year == 2023


async def test_without_a_bib_or_with_a_missing_key_the_entry_is_bare(
    latex: McpServer, tmp_path: Path
) -> None:
    bare = await cited_entries(latex, PROJECT, "chapters/related-work.tex", None)
    assert bare and all(not entry.in_bib and entry.title is None for entry in bare)
    bib = tmp_path / PROJECT / "references.bib"
    bib.write_text(bib.read_text().replace("@misc{marsh2022", "@misc{gone2022"))
    entries = await cited_entries(latex, PROJECT, "chapters/related-work.tex", "references.bib")
    assert {e.cite_key: e.in_bib for e in entries}["marsh2022"] is False


async def test_an_unreadable_chapter_or_bib_is_an_error(latex: McpServer) -> None:
    with pytest.raises(DiscoveryError, match="no such file") as missing:
        await cited_entries(latex, PROJECT, "chapters/missing.tex", None)
    assert not missing.value.unreachable
    with pytest.raises(DiscoveryError, match="no such file"):
        await cited_entries(latex, PROJECT, "chapters/related-work.tex", "missing.bib")
    nowhere = McpServer("http://127.0.0.1:9/mcp", TOKEN)
    with pytest.raises(DiscoveryError) as unreachable:
        await cited_entries(nowhere, PROJECT, "chapters/related-work.tex", None)
    assert unreachable.value.unreachable


# --- look_up ------------------------------------------------------------------------


async def test_an_arxiv_paper_comes_from_arxiv(academic: McpServer, sources: FakeSources) -> None:
    sources.works["doi:10.48550/arxiv.2105.01234"] = record(
        "2105.01234", title="Dense Retrieval for Claim Verification", year=2021,
        open_access_pdf_url="https://example.org/elsewhere.pdf",
    )  # fmt: skip
    found = await look_up(academic, LookupRequest(arxiv_id="2105.01234", doi="10.1/x"))
    assert found == LookupResult(
        found=True, match="arxiv", title="Dense Retrieval for Claim Verification", year=2021,
        arxiv_id="2105.01234", pdf_url="https://arxiv.org/pdf/2105.01234", pdf_source="arxiv",
    )  # fmt: skip


async def test_a_doi_gives_the_open_access_copy_or_none(
    academic: McpServer, sources: FakeSources
) -> None:
    sources.works["doi:10.1234/jcs.2019.042"] = record(
        "10.1234/jcs.2019.042", doi="10.1234/jcs.2019.042",
        open_access_pdf_url="https://journal.example/42.pdf",
    )  # fmt: skip
    sources.works["doi:10.1234/closed"] = record("10.1234/closed", doi="10.1234/closed")
    sources.works["doi:10.1234/http"] = record(
        "10.1234/http", open_access_pdf_url="http://insecure.example/x.pdf"
    )
    open_copy = await look_up(academic, LookupRequest(doi="10.1234/jcs.2019.042"))
    assert (open_copy.match, open_copy.pdf_url, open_copy.pdf_source) == (
        "doi", "https://journal.example/42.pdf", "open_access",
    )  # fmt: skip
    closed = await look_up(academic, LookupRequest(doi="10.1234/closed"))
    assert closed.found and closed.pdf_url is None and closed.pdf_source is None
    # Only https links are offered for download.
    assert (await look_up(academic, LookupRequest(doi="10.1234/http"))).pdf_url is None
    assert await look_up(academic, LookupRequest(doi="10.1234/unknown")) == LookupResult(
        found=False
    )


async def test_a_title_matches_only_when_it_is_the_same_title(
    academic: McpServer, sources: FakeSources
) -> None:
    sources.hits = [
        CandidateCitation(source="openalex", title="Fusion retrieval: when lexical beats dense?",
                          arxiv_id="2203.04567", relevance=1.0),
    ]  # fmt: skip
    sources.works["doi:10.48550/arxiv.2203.04567"] = record("2203.04567", title="Fusion Retrieval")
    found = await look_up(
        academic, LookupRequest(title="Fusion Retrieval: When Lexical Beats Dense")
    )
    assert (found.match, found.pdf_url) == ("title", "https://arxiv.org/pdf/2203.04567")
    other = await look_up(academic, LookupRequest(title="Fusion Retrieval for Something Else"))
    assert other == LookupResult(found=False)
    assert await look_up(academic, LookupRequest(title="Short")) == LookupResult(found=False)
    assert sum(call.startswith("search") for call in sources.calls) == 2


async def test_an_upstream_failure_is_an_error(academic: McpServer, sources: FakeSources) -> None:
    sources.fail = True
    with pytest.raises(DiscoveryError, match="OpenAlex answered 500") as failed:
        await look_up(academic, LookupRequest(doi="10.1234/x"))
    assert not failed.value.unreachable


def test_titles_compare_without_case_or_punctuation() -> None:
    assert title_key("A {Taxonomy} of Citation-Errors!") == title_key(
        "a taxonomy of citation errors"
    )


# --- the routes ---------------------------------------------------------------------


SECRET = "s" * 40


@pytest.fixture
def api(migrated_database: URL, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for name in ("LATEX_MCP_URL", "LATEX_MCP_TOKEN", "ACADEMIC_MCP_URL", "ACADEMIC_MCP_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(
        database_url=migrated_database.render_as_string(hide_password=False),
        jwt_secret_key=SecretStr(SECRET),
        latex_mcp_url="http://latex/mcp", latex_mcp_token=SecretStr("t"),
        academic_mcp_url="http://academic/mcp", academic_mcp_token=SecretStr("t"),
    )  # fmt: skip
    with TestClient(create_app(settings)) as client:
        client.post(
            "/api/v1/auth/dev/register",
            json={"email": "a@example.org", "password": "correct horse"},
        )
        yield client


def project(api: TestClient) -> str:
    project_id: str = api.post("/api/v1/projects", json={"title": "Thesis"}).json()["id"]
    return project_id


def add_paper(database: URL, project_id: str, cite_key: str) -> None:
    async def add() -> None:
        engine = create_engine(database.render_as_string(hide_password=False))
        async with create_session_factory(engine)() as session, session.begin():
            session.add(
                Paper(project_id=uuid.UUID(project_id), cite_key=cite_key, doc_sha256="0" * 64)
            )
        await engine.dispose()

    asyncio.run(add())


def test_discover_marks_the_papers_already_in_the_corpus(
    api: TestClient, migrated_database: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str, str | None]] = []

    async def fake(
        latex: McpServer, project_id: str, file_path: str, bib: str | None
    ) -> list[CitedEntry]:
        seen.append((project_id, file_path, bib))
        return [
            CitedEntry(cite_key="a2020", in_bib=True, title="A"),
            CitedEntry(cite_key="b2021", in_bib=False),
        ]

    monkeypatch.setattr(routes, "cited_entries", fake)
    project_id = project(api)
    add_paper(migrated_database, project_id, "a2020")
    response = api.post(
        f"/api/v1/projects/{project_id}/papers/discover",
        json={"file_path": "./uploads/1/c.tex", "bib_path": "uploads/1/r.bib"},
    )
    assert response.status_code == 200, response.text
    entries = response.json()["entries"]
    assert [e["cite_key"] for e in entries] == ["a2020", "b2021"]
    assert entries[0]["in_corpus"] is True
    assert entries[1]["in_corpus"] is False
    assert seen == [(project_id, "uploads/1/c.tex", "uploads/1/r.bib")]


def test_discover_explains_what_went_wrong(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors = iter([DiscoveryError("no such file: c.tex"), DiscoveryError("down", unreachable=True)])

    async def fake(*args: Any) -> list[CitedEntry]:
        raise next(errors)

    monkeypatch.setattr(routes, "cited_entries", fake)
    project_id = project(api)
    url = f"/api/v1/projects/{project_id}/papers/discover"
    bad = api.post(url, json={"file_path": "c.tex"})
    down = api.post(url, json={"file_path": "c.tex"})
    for body, status, code in [
        ({"file_path": "../c.tex"}, 422, "validation_failed"),
        ({"file_path": "c.md"}, 422, "validation_failed"),
    ]:
        refused = api.post(url, json=body)
        assert (refused.status_code, refused.json()["code"]) == (status, code)
    assert (bad.status_code, bad.json()["code"], bad.json()["detail"]) == (
        422, "chapter_unreadable", "no such file: c.tex",
    )  # fmt: skip
    assert (down.status_code, down.json()["code"]) == (503, "discovery_unavailable")


def test_lookup_validates_identifiers_and_maps_failures(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[LookupRequest] = []
    outcomes: Iterator[LookupResult | DiscoveryError] = iter([
        LookupResult(found=True, match="arxiv", pdf_url="https://arxiv.org/pdf/2105.01234"),
        DiscoveryError("OpenAlex answered 500"),
        DiscoveryError("down", unreachable=True),
    ])  # fmt: skip

    async def fake(academic: McpServer, request: LookupRequest) -> LookupResult:
        asked.append(request)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(routes, "look_up", fake)
    url = f"/api/v1/projects/{project(api)}/papers/lookup"
    ok = api.post(url, json={"arxiv_id": "arXiv:2105.01234", "doi": " ", "title": "T"})
    failed = api.post(url, json={"doi": "10.1234/x"})
    down = api.post(url, json={"title": "Some title of a paper"})
    assert ok.json()["pdf_source"] is None and ok.json()["match"] == "arxiv"
    assert asked[0] == LookupRequest(arxiv_id="2105.01234", doi=None, title="T")
    assert (failed.status_code, failed.json()["code"]) == (502, "lookup_failed")
    assert (down.status_code, down.json()["code"]) == (503, "discovery_unavailable")
    for body in ({}, {"doi": "not a doi"}, {"arxiv_id": "12345"}, {"title": "  "}):
        assert api.post(url, json=body).status_code == 422, body


def test_without_the_mcp_servers_discovery_is_unavailable(migrated_database: URL) -> None:
    settings = Settings(
        database_url=migrated_database.render_as_string(hide_password=False),
        jwt_secret_key=SecretStr(SECRET),
    )
    with TestClient(create_app(settings)) as api:
        api.post(
            "/api/v1/auth/dev/register",
            json={"email": "a@example.org", "password": "correct horse"},
        )
        project_id = project(api)
        discover = api.post(
            f"/api/v1/projects/{project_id}/papers/discover", json={"file_path": "c.tex"}
        )
        lookup = api.post(f"/api/v1/projects/{project_id}/papers/lookup", json={"doi": "10.1234/x"})
        other = api.post(
            f"/api/v1/projects/{uuid.uuid4()}/papers/lookup", json={"doi": "10.1234/x"}
        )
    assert (discover.status_code, discover.json()["code"]) == (503, "discovery_unavailable")
    assert (lookup.status_code, lookup.json()["code"]) == (503, "discovery_unavailable")
    assert other.status_code == 404


def test_production_refuses_the_development_mcp_tokens() -> None:
    with pytest.raises(ValueError, match="LATEX_MCP_TOKEN.*ACADEMIC_MCP_TOKEN"):
        Settings(
            environment="production", auth_mode="prod", jwt_secret_key=SecretStr(SECRET),
            google_client_id="id", google_client_secret=SecretStr("s"),
            google_redirect_uri="https://x/cb", database_url="postgresql+asyncpg://u:p@db/x",
            rabbitmq_url="amqp://u:p@mq/", neo4j_password=SecretStr("strong"),
            latex_mcp_token=SecretStr("dev_latex_token"),
            academic_mcp_token=SecretStr("dev_academic_token"),
        )  # fmt: skip
