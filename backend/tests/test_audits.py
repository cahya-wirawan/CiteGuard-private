"""The audits API (W2-12): starting a run and reading its report, against a real
PostgreSQL and RabbitMQ.

"Done when" of W2-12: the report for a finished run contains every claim, its
quote and page, and its patch (`test_a_finished_run_reports_every_claim_quote_and_patch`).
That run is created through the API, audited by the W2-11 worker
(`ChapterAuditor`) with a scripted extractor and claim runner in place of the
agents, and fetched through the API. Its report is also the recorded fixture
the frontend renders (W2-15), `frontend/src/test/fixtures/audit-report.json`,
compared here after replacing IDs and times; `UPDATE_GOLDEN=1` rewrites it.
The author keeps one finding of that run as a remembered exception (W3-05), so
the fixture has a suppressed claim too.
"""

import asyncio
import json
import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import aio_pika
import pytest
from app.agents.claim_extractor import ExtractionRequest, GroundedClaims
from app.api.paths import project_relative
from app.audit.chapter import ChapterAuditor, Outcome
from app.db.models import AuditRun, Project
from app.db.repositories import AuditRunRepository, AuthorMemoryRepository
from app.db.session import create_engine, create_session_factory
from app.factory import create_app
from app.messaging.topology import AUDIT_CHAPTER, declare_topology
from app.pipeline.fingerprint import claim_fingerprint
from app.pipeline.state import ClaimResult, ClaimTask
from app.settings import Settings
from app.tracing import Tracing
from citeguard_contracts import (
    AblationProfile,
    AuditChapterRequested,
    AuditReport,
    CandidateCitation,
    ClaimLineage,
    ClaimVerificationVerdict,
    EvidenceCitation,
    ExtractedClaim,
    ExtractedClaimBatch,
    GraphNode,
    ProgressEvent,
    ProjectGraph,
    ReportPatch,
)
from citeguard_contracts import RevisionPatch as PatchContract
from fastapi.testclient import TestClient
from httpx2 import Cookies
from latex_mcp.diff import replace_lines
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.engine import URL

pytestmark = pytest.mark.usefixtures("clean_env")

SECRET = "s" * 40
UNREACHABLE_MQ = "amqp://citeguard:x@127.0.0.1:1/"
REPO = Path(__file__).resolve().parents[2]
SAMPLE_CHAPTER = REPO / "mcp-servers/latex-mcp/tests/fixtures/sample/chapters/related-work.tex"
FIXTURES = REPO / "frontend/src/test/fixtures"
REPORT_FIXTURE = FIXTURES / "audit-report.json"
CHAPTER = "chapters/related-work.tex"


def build(
    database: URL, rabbitmq_url: str, tmp_path: Path, projects_root: Path | None = None
) -> TestClient:
    settings = Settings(
        database_url=database.render_as_string(hide_password=False),
        rabbitmq_url=rabbitmq_url,
        paper_storage_dir=tmp_path / "papers",
        jwt_secret_key=SecretStr(SECRET),
        projects_root=projects_root,
    )
    return TestClient(create_app(settings))


@pytest.fixture
def api(migrated_database: URL, rabbitmq: str, tmp_path: Path) -> Iterator[TestClient]:
    with build(migrated_database, rabbitmq, tmp_path) as client:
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


def start(api: TestClient, project_id: str, **body: Any) -> Any:
    return api.post(
        f"/api/v1/projects/{project_id}/audits",
        json={"file_path": CHAPTER, "bib_path": "references.bib"} | body,
    )


def queued(rabbitmq: str) -> list[aio_pika.abc.AbstractIncomingMessage]:
    """Takes every message in q.audit.chapter."""

    async def drain() -> list[aio_pika.abc.AbstractIncomingMessage]:
        connection = await aio_pika.connect(rabbitmq)
        async with connection:
            channel = await connection.channel()
            queue = (await declare_topology(channel)).queues[AUDIT_CHAPTER.name]
            messages = []
            while (message := await queue.get(timeout=2, fail=False)) is not None:
                await message.ack()
                messages.append(message)
            return messages

    return asyncio.run(drain())


def runs(database: URL) -> list[AuditRun]:
    async def load() -> list[AuditRun]:
        engine = create_engine(database)
        try:
            async with create_session_factory(engine)() as session:
                return list((await session.scalars(select(AuditRun))).all())
        finally:
            await engine.dispose()

    return asyncio.run(load())


# --- creating a run ------------------------------------------------------------------


def test_create_queues_a_run_and_publishes_its_command(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)

    response = start(
        api,
        project_id,
        file_path="./chapters\\related-work.tex",
        section_heading="  Open Problems ",
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert response.headers["location"] == f"/api/v1/audits/{body['id']}/report"
    assert body["project_id"] == project_id
    assert body["status"] == "QUEUED"
    assert body["file_path"] == CHAPTER
    assert body["section_heading"] == "Open Problems"
    assert body["bib_path"] == "references.bib"
    assert body["ablation_profile"] == "full"
    assert uuid.UUID(body["id"]).version == 7

    [row] = runs(migrated_database)
    assert str(row.id) == body["id"]
    assert (row.status, row.file_path, row.ablation_profile) == ("QUEUED", CHAPTER, "full")

    [message] = queued(rabbitmq)
    assert message.message_id == body["id"]
    command = AuditChapterRequested.model_validate_json(message.body)
    assert str(command.audit_run_id) == body["id"]
    assert str(command.project_id) == project_id
    assert command.file_path == CHAPTER
    assert command.section_heading == "Open Problems"
    assert command.bib_path == "references.bib"
    assert command.ablation_profile is AblationProfile.FULL


@pytest.mark.parametrize(
    ("value", "normal"),
    [
        ("chapters/intro.tex", "chapters/intro.tex"),
        ("./chapters//intro.tex", "chapters/intro.tex"),
        ("chapters\\intro.md", "chapters/intro.md"),
        (" Intro.TEX ", "Intro.TEX"),
    ],
)
def test_chapter_paths_are_normalised(value: str, normal: str) -> None:
    assert project_relative(value, (".tex", ".md")) == normal


@pytest.mark.parametrize(
    "value",
    [
        "",
        "  ",
        ".",
        "/data/projects/x/chapters/intro.tex",
        "~/thesis/intro.tex",
        "../intro.tex",
        "chapters/../../intro.tex",
        "chapters\\..\\..\\intro.tex",
        "chapters/intro.pdf",
        "chapters/intro",
        ".tex",
        "chapters/intro\x00.tex",
    ],
)
def test_bad_chapter_paths_are_refused(value: str) -> None:
    with pytest.raises(ValueError, match="path|file"):
        project_relative(value, (".tex", ".md"))


@pytest.mark.parametrize(
    "body",
    [
        {"file_path": "../secret.tex"},
        {"file_path": "chapters/intro.docx"},
        {"bib_path": "references.txt"},
        {"bib_path": "/etc/references.bib"},
        {"ablation_profile": "unsanitized"},
        {"section_heading": "x" * 301},
    ],
)
def test_bad_requests_are_refused_before_anything_is_kept(
    api: TestClient, migrated_database: URL, rabbitmq: str, body: dict[str, Any]
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)

    response = start(api, project_id, **body)

    assert response.status_code == 422, response.text
    assert runs(migrated_database) == []
    assert queued(rabbitmq) == []


def test_another_users_project_cannot_be_audited(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    login(api, "mallory@example.org")

    response = start(api, project_id)

    assert response.status_code == 404
    assert response.json()["code"] == "project_not_found"
    assert runs(migrated_database) == []
    assert queued(rabbitmq) == []


def test_starting_needs_a_login(api: TestClient) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    api.cookies.clear()

    assert start(api, project_id).status_code == 401


def test_without_rabbitmq_nothing_is_kept_and_the_answer_is_503(
    migrated_database: URL, tmp_path: Path
) -> None:
    with build(migrated_database, UNREACHABLE_MQ, tmp_path) as api:
        login(api, "alice@example.org")
        project_id = new_project(api)

        response = start(api, project_id)

    assert response.status_code == 503
    assert response.json()["code"] == "broker_unavailable"
    assert runs(migrated_database) == []


def test_with_the_project_directory_a_missing_chapter_is_refused(
    migrated_database: URL, rabbitmq: str, tmp_path: Path
) -> None:
    """With PROJECTS_ROOT (W3-03) the API sees the thesis and refuses a chapter
    that is not there, instead of queueing a run that would fail."""
    root = tmp_path / "projects"
    with build(migrated_database, rabbitmq, tmp_path, projects_root=root) as api:
        login(api, "alice@example.org")
        project_id = new_project(api)
        chapter = root / project_id / CHAPTER
        chapter.parent.mkdir(parents=True)

        missing = start(api, project_id)
        chapter.write_bytes(SAMPLE_CHAPTER.read_bytes())
        present = start(api, project_id)

    assert (missing.status_code, missing.json()["code"]) == (422, "chapter_not_found")
    assert present.status_code == 202, present.text
    assert len(runs(migrated_database)) == 1


# --- the report ----------------------------------------------------------------------

DOC_LINDQVIST = "4c" * 32
DOC_MARSH = "9e" * 32
DOC_NOVAK = "a1" * 32
DOC_OKAFOR = "0f" * 32


def sentence(first: int, last: int) -> str:
    lines = SAMPLE_CHAPTER.read_text().splitlines()
    return " ".join(line.strip() for line in lines[first - 1 : last])


def extracted(key: str, first: int, last: int) -> ExtractedClaim:
    return ExtractedClaim(
        claim_text=sentence(first, last), cite_key=key, line_start=first, line_end=last
    )


# The claims of the fictional sample chapter (latex-mcp's test fixture), in
# document order, as the claim extractor would ground them.
SAMPLE_CLAIMS = [
    extracted("okafor2019", 6, 6),
    extracted("lindqvist2021", 8, 8),
    extracted("okafor2019", 8, 8),
    extracted("lindqvist2021", 14, 16),
    extracted("marsh2022", 14, 16),
    extracted("novak2020", 22, 23),
    extracted("novak2020", 40, 40),
    extracted("dubois2023", 44, 44),
]


def evidence(task: ClaimTask, doc: str, page: int, chunk: int) -> EvidenceCitation:
    return EvidenceCitation(
        doc_sha256=doc,
        cite_key=task.cite_key,
        page_number=page,
        chunk_id=str(uuid.UUID(f"0193a6f0-0000-7000-8000-{chunk:012d}")),
    )


def result(task: ClaimTask, verdict: dict[str, Any], **fields: Any) -> ClaimResult:
    return ClaimResult(
        claim_id=task.claim_id,
        cite_key=task.cite_key,
        claim_fingerprint=fields.pop("fingerprint", task.fingerprint()),
        verdict=ClaimVerificationVerdict(
            claim_id=str(task.claim_id), cite_key=task.cite_key, **verdict
        ),
        **fields,
    )


def diff(line_start: int, line_end: int, replacement: str) -> str:
    return replace_lines(SAMPLE_CHAPTER.read_text(), CHAPTER, line_start, line_end, replacement)


def scripted(task: ClaimTask) -> ClaimResult:
    """Each claim's outcome, chosen to show every case the report has: a cache
    hit, an ungrounded verdict, a numeric contradiction with a diff, a graph
    conflict, and a missing paper with a citation-only patch."""
    match (task.cite_key, task.claim.line_start):
        case ("okafor2019", 6):
            return result(task, {
                "status": "SUPPORTED",
                "exact_source_quote": "Citation auditing dates back to the earliest citation "
                                      "indexes of the 1960s.",
                "evidence_ref": evidence(task, DOC_OKAFOR, 2, 1),
                "reasoning": "The paper traces citation auditing to early citation indexes.",
                "confidence": 0.91,
            })  # fmt: skip
        case ("lindqvist2021", 8):
            return result(task, {
                "status": "SUPPORTED",
                "exact_source_quote": "Our verifier compares each claim with the passage of "
                                      "the cited paper that it paraphrases.",
                "evidence_ref": evidence(task, DOC_LINDQVIST, 1, 2),
                "reasoning": "The cited system compares claims with the cited text.",
                "confidence": 0.88,
            }, cache_hit=True)  # fmt: skip
        case ("okafor2019", 8):
            return result(task, {
                "status": "PARTIALLY_SUPPORTED",
                "exact_source_quote": "Later systems compared claims with the cited text.",
                "evidence_ref": evidence(task, DOC_OKAFOR, 5, 3),
                "reasoning": "The taxonomy mentions such systems but does not describe them.",
                "confidence": 0.52,
            }, ungrounded=True, ungrounded_reason="the quote is not verbatim in the retrieved "
                                                  "chunks")  # fmt: skip
        case ("lindqvist2021", 14):
            return result(task, {
                "status": "SUPPORTED",
                "exact_source_quote": "the dense retriever reaches 71.3% recall@10 on the "
                                      "Scholarly Claims test split",
                "evidence_ref": evidence(task, DOC_LINDQVIST, 4, 4),
                "reasoning": "The number and the benchmark match the paper's results table.",
                "confidence": 0.95,
            })  # fmt: skip
        case ("marsh2022", 14):
            patch = PatchContract(
                file_path=CHAPTER, line_start=15, line_end=15,
                unified_diff=diff(15, 15, "\\citep[p.~4]{lindqvist2021}, while lexical "
                                          "retrieval reaches \\SI{62.4}{\\percent}"),
                rationale="Marsh et al. report 62.4% for BM25 on the same split, not 64.8%.",
            )  # fmt: skip
            return result(task, {
                "status": "CONTRADICTED",
                "exact_source_quote": "BM25 reaches a recall@10 of 62.4% on the same split.",
                "evidence_ref": evidence(task, DOC_MARSH, 6, 5),
                "numeric_mismatch": "thesis=64.8% vs paper=62.4%",
                "reasoning": "The paper reports 62.4% for lexical retrieval, the thesis 64.8%.",
                "confidence": 0.93,
            }, patch=patch.model_dump(mode="json"))  # fmt: skip
        case ("novak2020", 22):
            return result(task, {
                "status": "SUPPORTED",
                "exact_source_quote": "Table 3 reports 91.8 where the abstract states 94.2.",
                "evidence_ref": evidence(task, DOC_NOVAK, 7, 6),
                "graph_conflict_detected": True,
                "reasoning": "The paper describes this discrepancy; a later corpus paper "
                             "reports a different value for the same table.",
                "confidence": 0.81,
            })  # fmt: skip
        case ("novak2020", 40):
            return result(task, {
                "status": "SUPPORTED",
                "exact_source_quote": "Quotes that cross a page break remain an open problem.",
                "evidence_ref": evidence(task, DOC_NOVAK, 11, 7),
                "reasoning": "The paper names page breaks as unsolved for quote grounding.",
                "confidence": 0.86,
            })  # fmt: skip
        case ("dubois2023", 44):
            patch = PatchContract(
                file_path=None, line_start=44, line_end=44,
                candidate_citations=[CandidateCitation(
                    source="openalex", title="A Survey of Citation Verification Systems",
                    authors=["Ines Varga", "Tomasz Lind"], year=2024,
                    doi="10.5555/fictional.2024.031", relevance=0.74,
                )],
                rationale="dubois2023 is not in the corpus; this survey covers the same question.",
            )  # fmt: skip
            return result(task, {
                "status": "NOT_FOUND",
                "reasoning": "The cited book has not been uploaded, so there is no evidence.",
                "confidence": 0.4,
            }, fingerprint=None, patch=patch.model_dump(mode="json"))  # fmt: skip
    raise AssertionError(f"no script for {task.cite_key} on line {task.claim.line_start}")


class ScriptedExtractor:
    async def extract(self, request: ExtractionRequest) -> GroundedClaims:
        batch = ExtractedClaimBatch(file_path=request.file_path, claims=SAMPLE_CLAIMS)
        return GroundedClaims(batch, [])


class ScriptedRunner:
    async def run(self, task: ClaimTask) -> ClaimResult:
        return scripted(task)

    async def close(self) -> None:
        pass


class Events:
    async def publish(self, event: ProgressEvent) -> None:
        pass


def audit(database: URL, command: AuditChapterRequested) -> Outcome:
    """What the audit worker does with the command, with the agents scripted."""

    async def run() -> Outcome:
        engine = create_engine(database)
        try:
            sessions = create_session_factory(engine)
            auditor = ChapterAuditor(
                sessions, ScriptedExtractor(), lambda _: ScriptedRunner(), Events(), concurrency=1
            )
            return await auditor.audit(command)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def remember_before_the_run(database: URL, project_id: str, key: str, line: int) -> None:
    """A remembered exception kept from an earlier audit of the project: the claim
    on `line` citing `key` (no paper is indexed here, so its document hash is empty)."""
    claim = next(c for c in SAMPLE_CLAIMS if (c.cite_key, c.line_start) == (key, line))

    async def run() -> None:
        engine = create_engine(database)
        try:
            async with create_session_factory(engine)() as session, session.begin():
                project = await session.get(Project, uuid.UUID(project_id))
                assert project is not None
                await AuthorMemoryRepository(session).remember_suppression(
                    project.id,
                    project.owner_id,
                    claim_fingerprint(claim.claim_text, key, ""),
                    f"Remembered exception for [{key}] on line {line}.",
                    None,
                )
        finally:
            await engine.dispose()

    asyncio.run(run())


def finished_run(
    api: TestClient, database: URL, rabbitmq: str, remember: tuple[str, int] | None = None
) -> str:
    project_id = new_project(api)
    if remember is not None:
        remember_before_the_run(database, project_id, *remember)
    response = start(api, project_id, section_heading="Retrieval for Verification")
    assert response.status_code == 202, response.text
    [message] = queued(rabbitmq)
    assert audit(database, AuditChapterRequested.model_validate_json(message.body)) == (
        Outcome.COMPLETED
    )
    run_id: str = response.json()["id"]
    return run_id


def test_a_finished_run_reports_every_claim_quote_and_patch(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    run_id = finished_run(api, migrated_database, rabbitmq, remember=("dubois2023", 44))

    response = api.get(f"/api/v1/audits/{run_id}/report")

    assert response.status_code == 200, response.text
    report = AuditReport.model_validate(response.json())
    assert str(report.run_id) == run_id
    assert report.status == "COMPLETED"
    assert report.file_path == CHAPTER
    assert report.section_heading == "Retrieval for Verification"
    assert report.ablation_profile is AblationProfile.FULL
    assert report.started_at is not None and report.completed_at is not None
    assert report.error is None
    assert report.summary is not None
    assert (report.summary.claims_total, report.summary.cache_hits) == (8, 1)
    # The citation-only patch of dubois2023 was suppressed by a remembered exception.
    assert (report.summary.patches, report.summary.ungrounded) == (1, 1)
    assert report.summary.suppressed == 1

    # Every claim, in document order, with its quote and page.
    assert [(c.cite_key, c.line_start, c.line_end) for c in report.claims] == [
        (c.cite_key, c.line_start, c.line_end) for c in SAMPLE_CLAIMS
    ]
    assert [c.claim_text for c in report.claims] == [c.claim_text for c in SAMPLE_CLAIMS]
    for claim in report.claims:
        if claim.status == "NOT_FOUND":
            assert claim.exact_source_quote is None and claim.evidence_ref is None
        else:
            assert claim.exact_source_quote and claim.evidence_ref is not None
            assert claim.evidence_ref.page_number >= 1
    by_key = {(c.cite_key, c.line_start): c for c in report.claims}
    assert by_key["lindqvist2021", 8].cache_hit
    assert by_key["okafor2019", 8].ungrounded
    assert by_key["okafor2019", 8].ungrounded_reason
    assert by_key["novak2020", 22].graph_conflict_detected
    assert by_key["lindqvist2021", 14].evidence_ref.page_number == 4  # type: ignore[union-attr]

    # Its patches: a diff of the contradicted number, and a citation-only one.
    contradicted = by_key["marsh2022", 14]
    assert contradicted.numeric_mismatch == "thesis=64.8% vs paper=62.4%"
    assert contradicted.patch is not None
    assert contradicted.patch.file_path == CHAPTER
    assert (contradicted.patch.line_start, contradicted.patch.line_end) == (15, 15)
    assert contradicted.patch.unified_diff is not None
    assert "+\\citep[p.~4]{lindqvist2021}, while lexical retrieval reaches \\SI{62.4}" in (
        contradicted.patch.unified_diff
    )
    assert contradicted.patch.review_state == "PENDING"
    missing = by_key["dubois2023", 44]
    assert missing.patch is not None
    assert missing.patch.unified_diff is None and missing.patch.file_path is None
    assert [c.doi for c in missing.patch.candidate_citations] == ["10.5555/fictional.2024.031"]
    assert sum(c.patch is not None for c in report.claims) == 2
    # Remembered: the verdict is as found, the patch is stored already dismissed.
    assert missing.status == "NOT_FOUND" and missing.suppressed_by is not None
    assert missing.patch.review_state == "DISMISSED" and missing.patch.reviewed_at is not None
    assert missing.patch.remembered and not contradicted.patch.remembered
    assert [c.cite_key for c in report.claims if c.suppressed_by] == ["dubois2023"]

    check_recorded_fixture(response.json())


def test_a_queued_run_reports_what_it_will_audit(api: TestClient, rabbitmq: str) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    run_id = start(api, project_id).json()["id"]

    report = AuditReport.model_validate(api.get(f"/api/v1/audits/{run_id}/report").json())

    assert report.status == "QUEUED"
    assert report.file_path == CHAPTER
    assert report.claims == [] and report.summary is None and report.error is None
    assert report.started_at is None and report.trace_id is None


def test_a_failed_run_reports_its_error(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    run_id = start(api, project_id).json()["id"]

    async def fail() -> None:
        engine = create_engine(migrated_database)
        try:
            async with create_session_factory(engine)() as session, session.begin():
                runs = AuditRunRepository(session)
                await runs.mark_failed(uuid.UUID(run_id), "ToolInputError: no such file", {})
        finally:
            await engine.dispose()

    asyncio.run(fail())
    report = AuditReport.model_validate(api.get(f"/api/v1/audits/{run_id}/report").json())

    assert report.status == "FAILED"
    assert report.error == "ToolInputError: no such file"
    assert report.summary is None and report.completed_at is not None


class TraceLinks:
    """Stands in for the LangFuse client behind `app.state.tracing`."""

    def get_trace_url(self, *, trace_id: str) -> str:
        return f"https://cloud.langfuse.com/project/p1/traces/{trace_id}"


def test_the_report_links_the_runs_trace(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    run_id = start(api, new_project(api)).json()["id"]
    url = f"/api/v1/audits/{run_id}/report"
    untraced = AuditReport.model_validate(api.get(url).json())
    assert untraced.trace_id is None and untraced.trace_url is None

    async def started_by_a_traced_worker() -> None:
        engine = create_engine(migrated_database)
        try:
            async with create_session_factory(engine)() as session, session.begin():
                await AuditRunRepository(session).mark_running(uuid.UUID(run_id), "ab" * 16)
        finally:
            await engine.dispose()

    asyncio.run(started_by_a_traced_worker())
    # Without tracing in the API, the report names the trace but cannot link it.
    assert api.get(url).json()["trace_url"] is None
    cast(Any, api.app).state.tracing = Tracing(client=cast(Any, TraceLinks()), host="unused")
    report = AuditReport.model_validate(api.get(url).json())
    assert report.trace_id == "ab" * 16
    assert report.trace_url == f"https://cloud.langfuse.com/project/p1/traces/{'ab' * 16}"


def test_another_users_run_looks_like_a_missing_one(api: TestClient, rabbitmq: str) -> None:
    login(api, "alice@example.org")
    run_id = start(api, new_project(api)).json()["id"]
    login(api, "mallory@example.org")

    foreign = api.get(f"/api/v1/audits/{run_id}/report")
    missing = api.get(f"/api/v1/audits/{uuid.uuid4()}/report")

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["code"] == missing.json()["code"] == "audit_not_found"
    assert foreign.json()["detail"] == missing.json()["detail"]


def test_the_report_needs_a_login(api: TestClient, rabbitmq: str) -> None:
    login(api, "alice@example.org")
    run_id = start(api, new_project(api)).json()["id"]
    api.cookies.clear()

    assert api.get(f"/api/v1/audits/{run_id}/report").status_code == 401


# --- reviewing patches (W3-04) ---------------------------------------------------------


def patches_of(api: TestClient, run_id: str) -> dict[str, dict[str, Any]]:
    """The run's patches by cite key, as a fresh GET of the report (a reload) shows them."""
    response = api.get(f"/api/v1/audits/{run_id}/report")
    assert response.status_code == 200, response.text
    return {c["cite_key"]: c["patch"] for c in response.json()["claims"] if c["patch"]}


def review(api: TestClient, patch_id: str, body: Any) -> Any:
    return api.patch(f"/api/v1/patches/{patch_id}", json=body)


def test_accepting_and_dismissing_persist_across_reloads(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    run_id = finished_run(api, migrated_database, rabbitmq)
    before = patches_of(api, run_id)
    diff, citation_only = before["marsh2022"], before["dubois2023"]
    assert diff["review_state"] == citation_only["review_state"] == "PENDING"
    assert diff["reviewed_at"] is None

    accepted = review(api, diff["patch_id"], {"review_state": "ACCEPTED"})
    dismissed = review(api, citation_only["patch_id"], {"review_state": "DISMISSED"})

    assert accepted.status_code == dismissed.status_code == 200, accepted.text
    # The answer is the patch as the report shows it, with the decision.
    answer = ReportPatch.model_validate(accepted.json())
    assert answer.review_state == "ACCEPTED" and answer.reviewed_at is not None
    assert answer.model_dump(mode="json", exclude={"review_state", "reviewed_at"}) == {
        k: v for k, v in diff.items() if k not in ("review_state", "reviewed_at")
    }
    after = patches_of(api, run_id)
    assert after["marsh2022"]["review_state"] == "ACCEPTED"
    assert after["marsh2022"]["reviewed_at"] == accepted.json()["reviewed_at"]
    assert after["dubois2023"]["review_state"] == "DISMISSED"
    assert after["dubois2023"]["unified_diff"] is None

    # A decision can be changed or undone, and repeating one is harmless.
    assert review(api, diff["patch_id"], {"review_state": "DISMISSED"}).status_code == 200
    assert review(api, diff["patch_id"], {"review_state": "DISMISSED"}).status_code == 200
    undone = review(api, citation_only["patch_id"], {"review_state": "PENDING"})
    assert undone.status_code == 200
    assert undone.json()["review_state"] == "PENDING" and undone.json()["reviewed_at"] is None
    final = patches_of(api, run_id)
    assert final["marsh2022"]["review_state"] == "DISMISSED"
    assert final["dubois2023"]["review_state"] == "PENDING"
    assert final["dubois2023"]["reviewed_at"] is None


def test_another_users_patch_looks_like_a_missing_one(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    alice = login(api, "alice@example.org")
    run_id = finished_run(api, migrated_database, rabbitmq)
    patch_id = patches_of(api, run_id)["marsh2022"]["patch_id"]
    login(api, "mallory@example.org")

    foreign = review(api, patch_id, {"review_state": "DISMISSED"})
    missing = review(api, str(uuid.uuid4()), {"review_state": "DISMISSED"})

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["code"] == missing.json()["code"] == "patch_not_found"
    assert foreign.json()["detail"] == missing.json()["detail"]
    api.cookies = alice
    assert patches_of(api, run_id)["marsh2022"]["review_state"] == "PENDING"


@pytest.mark.parametrize(
    "body",
    [
        {"review_state": "APPLIED"},
        {"review_state": "accepted"},
        {},
        # Only a dismissed patch can be remembered as an exception (W3-05).
        {"review_state": "ACCEPTED", "remember": True},
        {"review_state": "PENDING", "remember": True},
        {"review_state": "DISMISSED", "remember": "yes please"},
        {"review_state": "DISMISSED", "remember": True, "forever": True},
    ],
)
def test_bad_reviews_are_refused(
    api: TestClient, migrated_database: URL, rabbitmq: str, body: dict[str, Any]
) -> None:
    login(api, "alice@example.org")
    run_id = finished_run(api, migrated_database, rabbitmq)
    patch_id = patches_of(api, run_id)["marsh2022"]["patch_id"]

    response = review(api, patch_id, body)

    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"
    assert patches_of(api, run_id)["marsh2022"]["review_state"] == "PENDING"


def test_reviewing_needs_a_login(api: TestClient) -> None:
    response = review(api, str(uuid.uuid4()), {"review_state": "ACCEPTED"})
    assert response.status_code == 401


# --- remembered exceptions (W3-05) ---------------------------------------------------


def memories_of(api: TestClient, project_id: str) -> list[dict[str, Any]]:
    response = api.get(f"/api/v1/projects/{project_id}/memories")
    assert response.status_code == 200, response.text
    return cast(list[dict[str, Any]], response.json())


def project_of(api: TestClient, run_id: str) -> str:
    return cast(str, api.get(f"/api/v1/audits/{run_id}/report").json()["project_id"])


def test_dismissing_with_remember_keeps_an_exception_until_it_is_forgotten(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    run_id = finished_run(api, migrated_database, rabbitmq)
    project_id = project_of(api, run_id)
    patch = patches_of(api, run_id)["marsh2022"]
    assert patch["remembered"] is False and memories_of(api, project_id) == []

    answer = review(api, patch["patch_id"], {"review_state": "DISMISSED", "remember": True})

    assert answer.status_code == 200, answer.text
    assert answer.json()["review_state"] == "DISMISSED" and answer.json()["remembered"] is True
    assert patches_of(api, run_id)["marsh2022"]["remembered"] is True  # after a reload
    [memory] = memories_of(api, project_id)
    assert memory["memory_type"] == "SUPPRESSION" and memory["claim_fingerprint"]
    assert "[marsh2022]" in memory["content"] and "contradicted" in memory["content"]
    # Remembering again, or dismissing without saying, keeps the one memory.
    assert review(api, patch["patch_id"], {"review_state": "DISMISSED", "remember": True}).json()[
        "remembered"
    ]
    assert review(api, patch["patch_id"], {"review_state": "DISMISSED"}).json()["remembered"]
    assert len(memories_of(api, project_id)) == 1

    # remember=false forgets it and keeps the dismissal.
    kept = review(api, patch["patch_id"], {"review_state": "DISMISSED", "remember": False})
    assert kept.json()["review_state"] == "DISMISSED" and kept.json()["remembered"] is False
    assert memories_of(api, project_id) == []

    # Undoing the dismissal forgets it too, and so does accepting the fix.
    for state in ("PENDING", "ACCEPTED"):
        review(api, patch["patch_id"], {"review_state": "DISMISSED", "remember": True})
        undone = review(api, patch["patch_id"], {"review_state": state})
        assert undone.json()["remembered"] is False
        assert memories_of(api, project_id) == []


def test_a_memory_can_be_listed_and_deleted_by_its_author_only(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    alice = login(api, "alice@example.org")
    run_id = finished_run(api, migrated_database, rabbitmq)
    project_id = project_of(api, run_id)
    patch = patches_of(api, run_id)["dubois2023"]
    review(api, patch["patch_id"], {"review_state": "DISMISSED", "remember": True})
    [memory] = memories_of(api, project_id)
    url = f"/api/v1/projects/{project_id}/memories/{memory['memory_id']}"

    login(api, "mallory@example.org")
    assert api.get(f"/api/v1/projects/{project_id}/memories").status_code == 404
    assert api.delete(url).status_code == 404
    own_project = new_project(api)
    foreign = api.delete(f"/api/v1/projects/{own_project}/memories/{memory['memory_id']}")
    assert foreign.status_code == 404 and foreign.json()["code"] == "memory_not_found"

    api.cookies = alice
    assert memories_of(api, project_id) == [memory]
    assert api.delete(url).status_code == 204
    assert memories_of(api, project_id) == []
    assert patches_of(api, run_id)["dubois2023"]["remembered"] is False
    assert api.delete(url).status_code == 404


# --- the recorded fixture --------------------------------------------------------------

UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIMES = {
    "created_at": "2026-11-30T09:14:02.381000Z",
    "started_at": "2026-11-30T09:14:02.904000Z",
    "completed_at": "2026-11-30T09:15:47.120000Z",
}
REMEMBERED_AT = "2026-11-24T16:40:09.512000Z"


# --- the project's runs (W3-03) --------------------------------------------------------


def test_a_projects_runs_are_listed_newest_first(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    finished = finished_run(api, migrated_database, rabbitmq)
    project_id = project_of(api, finished)
    queued_run = start(api, project_id, section_heading="Background").json()["id"]

    response = api.get(f"/api/v1/projects/{project_id}/audits")

    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["id"] for item in items] == [queued_run, finished]
    newest, oldest = items
    assert (newest["status"], newest["section_heading"], newest["claims_total"]) == (
        "QUEUED",
        "Background",
        None,
    )
    assert newest["started_at"] is None and newest["error"] is None
    assert (oldest["status"], oldest["file_path"], oldest["claims_total"]) == (
        "COMPLETED",
        CHAPTER,
        8,
    )
    assert oldest["completed_at"] is not None

    login(api, "mallory@example.org")
    foreign = api.get(f"/api/v1/projects/{project_id}/audits")
    assert (foreign.status_code, foreign.json()["code"]) == (404, "project_not_found")


def recorded(report: dict[str, Any]) -> dict[str, Any]:
    """The report with stable IDs and times: each UUID is replaced, in order of
    first appearance, by a fixed UUID v7, so references between fields hold."""
    fixed = report | {k: TIMES[k] for k in TIMES if report.get(k)}
    fixed["summary"] = fixed["summary"] | {"seconds": 104.2}
    fixed["claims"] = [
        claim
        | ({"suppressed_by": claim["suppressed_by"] | {"remembered_at": REMEMBERED_AT}}
           if claim["suppressed_by"] else {})
        | ({"patch": claim["patch"] | {"reviewed_at": TIMES["completed_at"]}}
           if claim["patch"] and claim["patch"]["reviewed_at"] else {})
        for claim in fixed["claims"]
    ]  # fmt: skip
    return cast(dict[str, Any], stable_ids(fixed))


def stable_ids(document: Any) -> Any:
    """Each UUID replaced, in order of first appearance, by a fixed UUID v7."""
    names: dict[str, str] = {}

    def rename(match: re.Match[str]) -> str:
        value = match.group(0)
        if value.startswith("0193a6f0-"):  # the scripted chunk and paper IDs are stable
            return value
        return names.setdefault(value, f"0193a6f1-{len(names) + 1:04x}-7000-8000-000000000000")

    return json.loads(UUID_PATTERN.sub(rename, json.dumps(document)))


def check_recorded_fixture(report: dict[str, Any]) -> None:
    check_golden(REPORT_FIXTURE, recorded(report))


def check_golden(path: Path, document: Any) -> None:
    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    if os.environ.get("UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert path.read_text() == text, "run with UPDATE_GOLDEN=1 to record it again"


def test_the_recorded_fixture_is_a_valid_report() -> None:
    report = AuditReport.model_validate_json(REPORT_FIXTURE.read_text())
    assert report.status == "COMPLETED" and len(report.claims) == len(SAMPLE_CLAIMS)


def test_the_fixture_chapter_is_the_sample_chapter() -> None:
    """The frontend renders the report over its own copy of the chapter."""
    assert (FIXTURES / "related-work.tex").read_text() == SAMPLE_CHAPTER.read_text()


# --- the knowledge-graph views (W3-08) --------------------------------------------------
#
# "Done when" of W3-08: the seeded contradiction is visible from the claim it
# affects (`test_a_claims_lineage_shows_the_seeded_contradiction`). The sample
# chapter's papers are written into the project's graph as the ingest worker
# writes them (W2-03): `MetricExtractor` with a scripted model reads the chunks,
# and `GraphStore` writes the papers, their results, the citations and the
# CONTRADICTS edges. marsh2022 re-measures novak2020's TabQuote on QuoteBench
# (89.5 against 91.8) and cites it. LightRAG is not involved: the views read the
# typed graph only. The paper IDs are fixed (in creation order, as UUID v7 are),
# so that the recorded lineage is stable.

LINEAGE_FIXTURE = FIXTURES / "claim-lineage.json"
GRAPH_FIXTURE = FIXTURES / "project-graph.json"


def graph_paper_id(number: int) -> uuid.UUID:
    return uuid.UUID(f"0193a6f0-0001-7000-8000-{number:012d}")


def chunk_id(number: int) -> uuid.UUID:
    """The chunk IDs the scripted verdicts cite (`evidence`)."""
    return uuid.UUID(f"0193a6f0-0000-7000-8000-{number:012d}")


# (cite key, document hash, title, year, [(chunk number, page, text)]), in upload order.
GRAPH_PAPERS = [
    ("okafor2019", DOC_OKAFOR, "A Taxonomy of Citation Errors in Theses", 2019, [
        (1, 2, "Citation auditing dates back to the earliest citation indexes of the 1960s."),
        (3, 5, "Later systems compared claims with the cited text."),
    ]),
    ("lindqvist2021", DOC_LINDQVIST, "Dense Retrieval for Claim Verification", 2021, [
        (2, 1, "Our verifier compares each claim with the passage of the cited paper that "
               "it paraphrases."),
        (4, 4, "Table 2: the dense retriever reaches 71.3% recall@10 on the Scholarly Claims "
               "test split."),
    ]),
    ("novak2020", DOC_NOVAK, "Numbers in Tables are Hard to Quote", 2020, [
        (6, 7, "Table 3 reports 91.8 where the abstract states 94.2. TabQuote reaches 91.8 "
               "exact-match accuracy on the QuoteBench test split."),
        (7, 11, "Quotes that cross a page break remain an open problem."),
    ]),
    ("marsh2022", DOC_MARSH, "Fusion Retrieval: When Lexical Beats Dense", 2022, [
        (5, 6, "BM25 reaches a recall@10 of 62.4% on the same split. Re-running TabQuote on "
               "QuoteBench gives 89.5 exact-match accuracy on the test split, below the 91.8 "
               "of Numbers in Tables are Hard to Quote."),
    ]),
]  # fmt: skip


def reported(method: str, role: str, dataset: str, metric: str, value: str, unit: str | None
             ) -> dict[str, Any]:  # fmt: skip
    return {
        "method": method, "role": role, "dataset": dataset, "dataset_version": None,
        "metric": metric, "value": value, "unit": unit, "split": "test",
    }  # fmt: skip


# What the scripted fast model extracts from a passage containing the key.
GRAPH_RESULTS = {
    "71.3% recall@10": [
        reported("dense retriever", "proposes", "Scholarly Claims", "recall@10", "71.3", "%"),
    ],
    "TabQuote reaches 91.8": [
        reported("TabQuote", "proposes", "QuoteBench", "exact-match accuracy", "91.8", None),
    ],
    "BM25 reaches": [
        reported("BM25", "evaluates", "Scholarly Claims", "recall@10", "62.4", "%"),
        reported("TabQuote", "evaluates", "QuoteBench", "exact-match accuracy", "89.5", None),
    ],
}


class ScriptedResults:
    """The fast model's result extraction (W2-03), answered from GRAPH_RESULTS."""

    async def complete(
        self,
        messages: Any,
        response_format: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        passage = str(messages[-1]["content"])
        results = [r for key, rs in GRAPH_RESULTS.items() if key in passage for r in rs]
        return json.dumps({"results": results})


NEO4J_URI = os.environ.get("NEO4J_URI") or "bolt://127.0.0.1:7687"
NEO4J_AUTH = (
    os.environ.get("NEO4J_USERNAME") or "neo4j",
    os.environ.get("NEO4J_PASSWORD") or "citeguard_neo4j_dev",
)


@pytest.fixture
def graph_workspaces() -> Iterator[list[str]]:
    """Neo4j for these synchronous tests: the workspaces put in the list are
    deleted afterwards. Skipped locally without Neo4j, failing in CI."""
    from neo4j import GraphDatabase
    from neo4j.exceptions import Neo4jError, ServiceUnavailable

    with GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH) as driver:
        try:
            driver.verify_connectivity()
        except (OSError, ServiceUnavailable, Neo4jError) as error:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"Neo4j is not reachable at {NEO4J_URI} ({error})")
        workspaces: list[str] = []
        try:
            yield workspaces
        finally:
            if workspaces:
                driver.execute_query(
                    "MATCH (n) WHERE n.workspace IN $names DETACH DELETE n", names=workspaces
                )


def workspace_of(database: URL, project_id: str) -> str:
    async def load() -> str:
        engine = create_engine(database)
        try:
            async with create_session_factory(engine)() as session:
                project = await session.get(Project, uuid.UUID(project_id))
                assert project is not None
                return project.lightrag_workspace
        finally:
            await engine.dispose()

    return asyncio.run(load())


def seed_graph(workspace: str, project_id: str) -> None:
    """The sample chapter's papers in the project's graph, as the ingest worker
    writes them (W2-03), with the result extraction scripted."""
    from app.graph.metrics import MetricExtractor
    from app.graph.store import ChunkNode, GraphStore, PaperNode
    from neo4j import AsyncGraphDatabase

    async def run() -> None:
        driver = AsyncGraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
        try:
            store = GraphStore(driver)
            await store.ensure_schema()
            extractor = MetricExtractor(ScriptedResults())
            for number, (key, doc, title, year, chunks) in enumerate(GRAPH_PAPERS, start=1):
                facts = await extractor.extract(
                    [(index, text) for index, (_, _, text) in enumerate(chunks)], title
                )
                await store.write_paper(
                    workspace,
                    PaperNode(
                        graph_paper_id(number), uuid.UUID(project_id), doc, key, title, year, None
                    ),  # fmt: skip
                    [
                        ChunkNode(chunk_id(chunk), page, index)
                        for index, (chunk, page, _) in enumerate(chunks)
                    ],
                    facts,
                )
            # marsh2022 names the titles of lindqvist2021 and novak2020 (W2-03 CITES).
            await store.set_citations(
                workspace, graph_paper_id(4), [str(graph_paper_id(2)), str(graph_paper_id(3))], []
            )
            assert await store.refresh_contradictions(workspace) == 1
        finally:
            await driver.close()

    asyncio.run(run())


def lineage_of(api: TestClient, run_id: uuid.UUID | str, claim_id: uuid.UUID | str) -> Any:
    return api.get(f"/api/v1/audits/{run_id}/claims/{claim_id}/lineage")


def nodes_by_id(lineage: ClaimLineage) -> dict[str, GraphNode]:
    return {node.node_id: node for node in lineage.nodes}


def test_a_claims_lineage_shows_the_seeded_contradiction(
    api: TestClient, migrated_database: URL, rabbitmq: str, graph_workspaces: list[str]
) -> None:
    login(api, "alice@example.org")
    run_id = finished_run(api, migrated_database, rabbitmq, remember=("dubois2023", 44))
    report_json = api.get(f"/api/v1/audits/{run_id}/report").json()
    report = AuditReport.model_validate(report_json)
    workspace = workspace_of(migrated_database, str(report.project_id))
    graph_workspaces.append(workspace)
    seed_graph(workspace, str(report.project_id))
    by_key = {(c.cite_key, c.line_start): c for c in report.claims}

    claim = by_key["novak2020", 22]
    assert claim.graph_conflict_detected
    response = lineage_of(api, run_id, claim.claim_id)

    assert response.status_code == 200, response.text
    lineage = ClaimLineage.model_validate(response.json())
    nodes = nodes_by_id(lineage)
    novak, marsh = f"paper:{graph_paper_id(3)}", f"paper:{graph_paper_id(4)}"
    assert lineage.claim_id == claim.claim_id and lineage.graph_conflict_detected
    assert lineage.paper == novak and nodes[novak].cite_key == "novak2020"
    assert lineage.chunk == f"chunk:{chunk_id(6)}" and nodes[lineage.chunk].page_number == 7
    assert not lineage.truncated
    # The contradiction: from the later paper to the earlier, with both values.
    [conflict] = [e for e in lineage.edges if e.relation == "CONTRADICTS"]
    assert (conflict.source, conflict.target) == (marsh, novak)
    assert (conflict.method, conflict.dataset, conflict.metric, conflict.split) == (
        "TabQuote", "QuoteBench", "exact-match accuracy", "test"
    )  # fmt: skip
    assert (conflict.value, conflict.other_value) == ("89.5", "91.8")
    # The two results that disagree, each with the page it is reported on.
    results = {
        (n.cite_key, n.value_text, n.page_number)
        for n in lineage.nodes
        if n.kind == "METRIC_RESULT" and n.method == "TabQuote"
    }
    assert results == {("novak2020", "91.8", 7), ("marsh2022", "89.5", 6)}
    # The evidence chunk's own result is joined to it; marsh2022 cites novak2020.
    novak_result = next(
        n.node_id for n in lineage.nodes if n.kind == "METRIC_RESULT" and n.value_text == "91.8"
    )
    relations = {(e.source, e.target, e.relation) for e in lineage.edges}
    assert (novak_result, lineage.chunk, "EXTRACTED_FROM") in relations
    assert (novak, lineage.chunk, "CONTAINS") in relations
    assert (marsh, novak, "CITES") in relations
    assert (novak, "method:tabquote", "PROPOSES") in relations
    # Every edge joins two nodes of the answer.
    assert all(e.source in nodes and e.target in nodes for e in lineage.edges)

    # From the contradicted paper's side, the same edge, outgoing.
    marsh_lineage = ClaimLineage.model_validate(
        lineage_of(api, run_id, by_key["marsh2022", 14].claim_id).json()
    )
    assert [(e.source, e.target) for e in marsh_lineage.edges if e.relation == "CONTRADICTS"] == [
        (marsh, novak)
    ]
    # A cited paper that is not in the graph has no lineage.
    missing = ClaimLineage.model_validate(
        lineage_of(api, run_id, by_key["dubois2023", 44].claim_id).json()
    )
    assert (missing.paper, missing.chunk, missing.nodes, missing.edges) == (None, None, [], [])

    # The workbench's recorded lineage of every claim, with the report's IDs.
    check_recorded_fixture(report_json)
    lineages = {str(c.claim_id): lineage_of(api, run_id, c.claim_id).json() for c in report.claims}
    document = stable_ids({"report": report_json, "lineages": lineages})
    check_golden(LINEAGE_FIXTURE, document["lineages"])


def test_another_users_claim_lineage_looks_like_a_missing_one(
    api: TestClient, migrated_database: URL, rabbitmq: str
) -> None:
    login(api, "alice@example.org")
    run_id = finished_run(api, migrated_database, rabbitmq)
    claim_id = api.get(f"/api/v1/audits/{run_id}/report").json()["claims"][0]["claim_id"]

    missing_claim = lineage_of(api, run_id, uuid.uuid4())
    assert missing_claim.status_code == 404
    assert missing_claim.json()["code"] == "claim_not_found"
    missing_run = lineage_of(api, uuid.uuid4(), claim_id)
    assert missing_run.status_code == 404 and missing_run.json()["code"] == "audit_not_found"

    login(api, "mallory@example.org")
    foreign = lineage_of(api, run_id, claim_id)
    assert foreign.status_code == 404 and foreign.json()["code"] == "audit_not_found"
    api.cookies.clear()
    assert lineage_of(api, run_id, claim_id).status_code == 401


def test_without_neo4j_the_graph_views_answer_503_and_the_report_still_works(
    migrated_database: URL, rabbitmq: str, tmp_path: Path
) -> None:
    settings = Settings(
        database_url=migrated_database.render_as_string(hide_password=False),
        rabbitmq_url=rabbitmq,
        paper_storage_dir=tmp_path / "papers",
        jwt_secret_key=SecretStr(SECRET),
        neo4j_uri="bolt://127.0.0.1:1",
    )
    with TestClient(create_app(settings)) as api:
        login(api, "alice@example.org")
        run_id = finished_run(api, migrated_database, rabbitmq)
        report = api.get(f"/api/v1/audits/{run_id}/report")
        assert report.status_code == 200
        claim_id = report.json()["claims"][0]["claim_id"]

        lineage = lineage_of(api, run_id, claim_id)
        graph = api.get(f"/api/v1/projects/{report.json()['project_id']}/graph")

    for response in (lineage, graph):
        assert response.status_code == 503, response.text
        assert response.json()["code"] == "graph_unavailable"
        assert "bolt" not in response.text  # the reason is logged, not returned


def test_the_project_graph_has_the_relations_asked_for(
    api: TestClient, migrated_database: URL, rabbitmq: str, graph_workspaces: list[str]
) -> None:
    login(api, "alice@example.org")
    project_id = new_project(api)
    other_project = new_project(api)
    workspace = workspace_of(migrated_database, project_id)
    graph_workspaces.append(workspace)
    seed_graph(workspace, project_id)
    url = f"/api/v1/projects/{project_id}/graph"

    everything = ProjectGraph.model_validate(api.get(url).json())
    assert everything.relations == ["CITES", "CONTRADICTS", "REPORTED_METRIC"]
    papers = sorted(n.cite_key or "" for n in everything.nodes if n.kind == "PAPER")
    assert papers == ["lindqvist2021", "marsh2022", "novak2020", "okafor2019"]
    relations = {e.relation for e in everything.edges}
    assert {"CITES", "CONTRADICTS", "REPORTED_METRIC", "PROPOSES", "EVALUATES"} <= relations
    values = sorted(n.value_text or "" for n in everything.nodes if n.kind == "METRIC_RESULT")
    assert values == ["62.4", "71.3", "89.5", "91.8"]
    nodes = {n.node_id for n in everything.nodes}
    assert all(e.source in nodes and e.target in nodes for e in everything.edges)
    assert not everything.truncated
    # The explorer's recorded data (/dev/graph).
    check_golden(GRAPH_FIXTURE, stable_ids(api.get(url).json()))

    cites = ProjectGraph.model_validate(api.get(url, params={"relation": "CITES"}).json())
    assert cites.relations == ["CITES"]
    assert {e.relation for e in cites.edges} == {"CITES"}
    assert {n.kind for n in cites.nodes} == {"PAPER"}
    conflicts = ProjectGraph.model_validate(
        api.get(url, params=[("relation", "CONTRADICTS"), ("relation", "CITES")]).json()
    )
    assert conflicts.relations == ["CITES", "CONTRADICTS"]
    [edge] = [e for e in conflicts.edges if e.relation == "CONTRADICTS"]
    assert (edge.value, edge.other_value) == ("89.5", "91.8")

    # Another project of the same author has a graph of its own.
    empty = ProjectGraph.model_validate(api.get(f"/api/v1/projects/{other_project}/graph").json())
    assert (empty.nodes, empty.edges) == ([], [])
    assert api.get(url, params={"relation": "SUPERSEDES"}).status_code == 422
    login(api, "mallory@example.org")
    foreign = api.get(url)
    assert foreign.status_code == 404 and foreign.json()["code"] == "project_not_found"
