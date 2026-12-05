"""The benchmark format: record rules, cross-file checks, targets and fetching.

The fixture in tests/fixtures/mini is fictional (invented papers, claims and
quotes); the tests never download anything."""

import csv
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest
from citeguard_bench.__main__ import main
from citeguard_bench.dataset import Targets, longest_shared_run, validate
from citeguard_bench.fetch import fetch
from citeguard_bench.schema import ClaimRecord, PaperRecord
from pydantic import ValidationError

MINI = Path(__file__).parent / "fixtures" / "mini"
DATA = Path(__file__).resolve().parents[1] / "data"


@pytest.fixture
def data(tmp_path: Path) -> Path:
    target = tmp_path / "data"
    shutil.copytree(MINI, target)
    return target


def records(directory: Path) -> list[dict[str, Any]]:
    lines = (directory / "claims.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def write_records(directory: Path, items: list[dict[str, Any]]) -> None:
    (directory / "claims.jsonl").write_text("".join(json.dumps(r) + "\n" for r in items))


def clean_record() -> dict[str, Any]:
    return dict(records(MINI)[0])


# --- the committed data ------------------------------------------------------


def test_the_committed_data_matches_the_format() -> None:
    report = validate(DATA)
    assert report.ok, report.errors


def test_the_fixture_matches_the_format() -> None:
    report = validate(MINI)
    assert report.ok, report.errors
    assert report.warnings == []
    assert len(report.claims) == 3


# --- single records ------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"claim_id": "C002a"}, "does not belong to pair C001"),
        ({"file": "chapter_corrupted.tex"}, "belongs in chapter_clean.tex"),
        ({"label": "NOT_FOUND"}, "SUPPORTED by definition"),
        ({"failure_mode": "numeric_drift"}, "has no failure_mode"),
        ({"gold_value_claim": None}, "needs gold_value_paper and gold_value_claim"),
        ({"is_numeric": False}, "only recorded for numeric claims"),
        ({"graph_conflict": None}, "exactly when graph_conflict_expected"),
        ({"verifier": "D"}, "different member than the annotator"),
        ({"annotator": "E"}, "annotator"),
        ({"gold_page": 0}, "gold_page"),
        ({"cite_key": "Almeida 2024"}, "cite_key"),
        ({"claim_id": "17a"}, "claim_id"),
        ({"unexpected": 1}, "Extra inputs"),
    ],
)
def test_record_rules(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ClaimRecord.model_validate(clean_record() | change)


def corrupted(**change: Any) -> dict[str, Any]:
    return records(MINI)[2] | change


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"failure_mode": None}, "needs a failure_mode"),
        ({"gold_value_claim": "81.4"}, "must change the value"),
        ({"failure_mode": "citation_key_swap"}, "exactly for citation-key swaps"),
        (
            {"failure_mode": "citation_key_swap", "gold_cite_key": "almeida2024"},
            "must differ from the swapped-in",
        ),
        ({"file": "chapter_clean.tex"}, "belongs in chapter_corrupted.tex"),
    ],
)
def test_corrupted_record_rules(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ClaimRecord.model_validate(corrupted(**change))


def test_a_citation_key_swap_records_the_true_paper() -> None:
    record = ClaimRecord.model_validate(
        corrupted(
            failure_mode="citation_key_swap",
            label="NOT_FOUND",
            cite_key="okafor2023",
            gold_cite_key="almeida2024",
            is_numeric=False,
            gold_value_paper=None,
            gold_value_claim=None,
        )
    )
    assert record.gold_cite_key == "almeida2024"


@pytest.mark.parametrize(
    ("arxiv_id", "valid"),
    [
        ("2401.00001v2", True),
        ("hep-th/9901001v1", True),
        ("2401.00001", False),  # the version is required: it fixes the PDF
        ("arXiv:2401.00001v2", False),
    ],
)
def test_paper_ids_carry_a_version(arxiv_id: str, valid: bool) -> None:
    row = {
        "cite_key": "almeida2024",
        "arxiv_id": arxiv_id,
        "title": "T",
        "year": 2024,
        "licence": "CC-BY-4.0",
    }
    if valid:
        assert PaperRecord.model_validate(row).pdf_url == f"https://arxiv.org/pdf/{arxiv_id}"
    else:
        with pytest.raises(ValidationError):
            PaperRecord.model_validate(row)


# --- across files --------------------------------------------------------------


def test_claim_text_must_be_the_chapter_line(data: Path) -> None:
    items = records(data)
    items[1]["line"] = 4  # the blank line between the two claims
    write_records(data, items)
    errors = validate(data).errors
    assert any("C002a: claim_text differs from chapter_clean.tex:4" in e for e in errors)


def test_the_line_must_cite_exactly_the_claimed_paper(data: Path) -> None:
    chapter = data / "chapter_clean.tex"
    chapter.write_text(
        chapter.read_text().replace("\\citep{okafor2023}", "\\citep{okafor2023, almeida2024}")
    )
    items = records(data)
    items[1]["claim_text"] = chapter.read_text().splitlines()[4]
    write_records(data, items)
    errors = validate(data).errors
    assert any("must cite exactly okafor2023" in e for e in errors)


def test_unknown_papers_and_missing_bib_entries(data: Path) -> None:
    items = records(data)
    items[0]["graph_conflict"]["cite_key"] = "nobody2020"
    write_records(data, items)
    (data / "references.bib").write_text(
        "@article{almeida2024, title={T}}\n@misc{extra2022, title={X}}\n"
    )
    errors = validate(data).errors
    assert "C001a: graph_conflict.cite_key nobody2020 is not in papers.csv" in errors
    assert "references.bib: no entry for okafor2023" in errors
    assert "references.bib: extra2022 is not in papers.csv" in errors


def test_duplicates_are_errors(data: Path) -> None:
    items = records(data)
    write_records(data, items + [items[1]])
    with (data / "papers.csv").open("a") as handle:
        handle.write("okafor2023,2312.00002v3,Again,2023,CC-BY-4.0,\n")
    errors = validate(data).errors
    assert "claims.jsonl: claim_id C002a appears 2 times" in errors
    assert "papers.csv: cite_key okafor2023 appears 2 times" in errors
    assert "papers.csv: arXiv paper 2312.00002 appears 2 times" in errors


def test_a_corrupted_claim_needs_its_twin(data: Path) -> None:
    write_records(data, records(data)[1:])
    assert "C001b: its ground-truth twin C001a is missing" in validate(data).errors


def test_a_missing_chapter_is_reported(data: Path) -> None:
    (data / "chapter_corrupted.tex").unlink()
    errors = validate(data).errors
    assert "chapter_corrupted.tex: missing, but claims.jsonl refers to it" in errors


def test_bad_lines_report_their_position(data: Path) -> None:
    with (data / "claims.jsonl").open("a") as handle:
        handle.write("{not json\n")
        handle.write(json.dumps(clean_record() | {"label": "MAYBE"}) + "\n")
    errors = validate(data).errors
    assert any(e.startswith("claims.jsonl:4: not JSON") for e in errors)
    assert any(e.startswith("claims.jsonl:5: label") for e in errors)


def test_wrong_csv_columns(data: Path) -> None:
    (data / "papers.csv").write_text("key,arxiv\nx,y\n")
    assert any("the columns must be" in e for e in validate(data).errors)


# --- warnings --------------------------------------------------------------------


def test_copying_the_quote_is_flagged(data: Path) -> None:
    items = records(data)
    items[1]["gold_quote"] = (
        "We find that retrieval quality degrades steadily as the context grows beyond "
        "sixteen thousand tokens."
    )
    write_records(data, items)
    report = validate(data)
    assert report.ok
    assert any("C002a: shares 13 consecutive words" in w for w in report.warnings)


def test_values_missing_from_their_text_are_flagged(data: Path) -> None:
    items = records(data)
    items[0]["gold_quote"] = "The adapter model obtains strong results on ReadSet."
    write_records(data, items)
    warnings = validate(data).warnings
    assert any("gold_value_paper 81.4 is not in gold_quote" in w for w in warnings)


def test_a_non_default_label_is_flagged(data: Path) -> None:
    items = records(data)
    items[2]["label"] = "NOT_FOUND"
    write_records(data, items)
    warnings = validate(data).warnings
    assert any(
        "numeric_drift is labelled NOT_FOUND, not the default CONTRADICTED" in w for w in warnings
    )


def test_longest_shared_run_ignores_citations_and_case() -> None:
    claim = "Recall falls Monotonically for every retriever \\citep{okafor2023}."
    assert longest_shared_run(claim, "recall falls monotonically for every retriever we test") == 6
    assert longest_shared_run("81.4 EM", "obtains 81.4 EM") == 2


# --- targets -----------------------------------------------------------------------


def test_targets_are_progress_until_final(data: Path) -> None:
    report = validate(data)
    assert report.ok
    assert "[ ] ground-truth claims: 2 of 90, 1 verified" in report.progress
    final = validate(data, final=True)
    assert any(e.startswith("target not met: ground-truth claims") for e in final.errors)


def test_targets_met() -> None:
    small = Targets(
        papers=(2, 2), ground_truth=2, numeric=1, per_paper=(1, 1), in_table=0, graph_conflicts=1,
        corruptions={"numeric_drift": 1},  # the fixture's one reviewed twin
        blind_labels=False,  # tested in test_blind_labels.py
    )  # fmt: skip
    items = records(MINI)
    report = validate(MINI, final=True, targets=small)
    # One ground-truth claim is not yet verified.
    assert report.errors == ["target not met: ground-truth claims: 2 of 2, 1 verified"]
    assert items[1]["claim_id"] == "C002a"


def test_claims_from_one_section_only_are_flagged(data: Path) -> None:
    items = records(data)
    second = clean_record() | {
        "claim_id": "C003a",
        "pair_id": "C003",
        "line": 7,
        "graph_conflict_expected": False,
        "graph_conflict": None,
    }
    chapter = data / "chapter_clean.tex"
    chapter.write_text(chapter.read_text() + "\n" + second["claim_text"] + "\n")
    write_records(data, items + [second])
    warnings = validate(data).warnings
    assert "almeida2024: all claims come from section 4" in warnings


# --- fetch -----------------------------------------------------------------------------

PDF = b"%PDF-1.7 fictional bytes"
PDF_HASH = hashlib.sha256(PDF).hexdigest()


def arxiv(body: bytes = PDF, status: int = 200) -> tuple[httpx.Client, list[str]]:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(status, content=body)

    return httpx.Client(transport=httpx.MockTransport(handler)), requested


def set_hash(directory: Path, cite_key: str, digest: str) -> None:
    path = directory / "papers.csv"
    rows = list(csv.DictReader(path.open()))
    for row in rows:
        if row["cite_key"] == cite_key:
            row["sha256"] = digest
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def papers(directory: Path) -> list[PaperRecord]:
    return validate(directory).papers


def test_fetch_records_missing_hashes(data: Path) -> None:
    client, requested = arxiv()
    sleeps: list[float] = []
    result = fetch(data, papers(data), client, record_hashes=True, sleep=sleeps.append)
    assert result.recorded == ["almeida2024", "okafor2023"]
    assert requested == ["https://arxiv.org/pdf/2401.00001v2", "https://arxiv.org/pdf/2312.00002v1"]
    assert sleeps == [3.0]  # arXiv: one request every three seconds
    assert {p.sha256 for p in papers(data)} == {PDF_HASH}
    assert (data / "pdfs" / "almeida2024.pdf").read_bytes() == PDF
    # Only the empty cells changed.
    assert (data / "papers.csv").read_text().count(
        "Sparse Adapters for Fictional Reading Comprehension"
    ) == 1


def test_fetch_without_hashes_refuses(data: Path) -> None:
    client, requested = arxiv()
    result = fetch(data, papers(data), client)
    assert requested == []
    assert result.errors[0] == "almeida2024: no sha256 in papers.csv; run with --record-hashes"


def test_fetch_rejects_a_changed_pdf(data: Path) -> None:
    set_hash(data, "almeida2024", "0" * 64)
    client, _ = arxiv()
    result = fetch(data, papers(data)[:1], client, sleep=lambda _: None)
    assert "sha256 mismatch" in result.errors[0]
    assert not (data / "pdfs" / "almeida2024.pdf").exists()


def test_fetch_skips_verified_files_and_rejects_non_pdfs(data: Path) -> None:
    set_hash(data, "almeida2024", PDF_HASH)
    set_hash(data, "okafor2023", PDF_HASH)
    (data / "pdfs").mkdir()
    (data / "pdfs" / "almeida2024.pdf").write_bytes(PDF)
    client, requested = arxiv(body=b"<html>not found</html>", status=404)
    result = fetch(data, papers(data), client, sleep=lambda _: None)
    assert result.present == ["almeida2024"]
    assert requested == ["https://arxiv.org/pdf/2312.00002v1"]
    assert result.errors == [
        "okafor2023: https://arxiv.org/pdf/2312.00002v1 answered 404 without a PDF"
    ]


# --- command line ----------------------------------------------------------------------------


def test_validate_command_exit_codes(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--data", str(data), "validate"]) == 0
    assert "The data matches the format." in capsys.readouterr().out
    assert main(["--data", str(data), "validate", "--final"]) == 1
    assert "target not met" in capsys.readouterr().err


def test_evaluator_uses_the_shared_quote_normalisation() -> None:
    from citeguard_bench import quotes
    from citeguard_contracts import quotes as shared

    assert quotes.normalize_quote is shared.normalize_quote
    assert quotes.quote_occurs_in is shared.quote_occurs_in
