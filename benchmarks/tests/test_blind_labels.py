"""Blind labelling of the corrupted twins and Cohen's kappa (W2-14), on a
fictional data set built in the test: invented papers, claims and quotes. The
"labellers" here are the test itself; nothing calls a model."""

import csv
import json
from pathlib import Path
from typing import Any

import pytest
from citeguard_bench.__main__ import main
from citeguard_bench.blind import (
    BLIND,
    COLUMNS,
    BlindRow,
    cohen_kappa,
    make_sheet,
    read_sheets,
    score,
)
from citeguard_bench.corrupt import apply, plan, read_corruptions, write_corruptions
from citeguard_bench.dataset import validate
from citeguard_bench.schema import ClaimRecord
from pydantic import ValidationError

PAPERS = ["arden2021", "brook2022", "calder2023", "dunmore2023", "elwood2024", "fenn2024"]
MEMBERS = ["A", "B", "C", "D"]


def build(directory: Path, claims: int = 12) -> Path:
    """Papers, ground-truth claims, then the twins: planned, written, reviewed, applied."""
    directory.mkdir()
    (directory / "papers.csv").write_text(
        "cite_key,arxiv_id,title,year,licence,sha256\n"
        + "".join(
            f"{key},{2101 + i}.0000{i}v1,A Fictional Paper {i},{key[-4:]},CC-BY-4.0,\n"
            for i, key in enumerate(PAPERS)
        )
    )
    (directory / "references.bib").write_text(
        "".join(f"@article{{{key},\n  title = {{A Fictional Paper}},\n}}\n" for key in PAPERS)
    )
    lines = ["% Fictional chapter for the blind-labelling tests.", "\\chapter{Background}"]
    records = []
    for n in range(1, claims + 1):
        key = PAPERS[n % len(PAPERS)]
        value = f"{70 + n}.4"
        text = (
            f"The fictional No.{n} tagger reaches {value} F1 on the Wren corpus \\citep{{{key}}}."
        )
        lines.append(text)
        records.append({
            "claim_id": f"C{n:03d}a", "pair_id": f"C{n:03d}", "file": "chapter_clean.tex",
            "line": len(lines), "claim_text": text, "cite_key": key, "label": "SUPPORTED",
            "is_numeric": True, "gold_quote": f"Fictional evidence {n}: {value} F1.",
            "gold_page": 2, "gold_section": str(1 + n % 3), "gold_in_table": n % 2 == 0,
            "gold_value_paper": value, "gold_value_claim": value,
            "graph_conflict_expected": False, "annotator": MEMBERS[n % 4],
        })  # fmt: skip
    (directory / "chapter_clean.tex").write_text("\n".join(lines) + "\n")
    (directory / "claims.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    plan(directory, seed=1)
    entries = read_corruptions(directory)
    annotators = {r["pair_id"]: r["annotator"] for r in records}
    for entry in entries:
        if entry.claim_text is None and not entry.written:
            number = int(entry.pair_id[1:])
            entry.claim_text = lines[number + 1].replace("reaches", "reaches in every setting")
            entry.drafted_by = "B" if annotators[entry.pair_id] != "B" else "C"
        entry.reviewer = "D" if annotators[entry.pair_id] != "D" else "A"
    write_corruptions(directory, entries)
    assert not apply(directory).errors
    return directory


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return build(tmp_path / "data")


def twins(directory: Path) -> dict[str, ClaimRecord]:
    records = [json.loads(line) for line in (directory / "claims.jsonl").read_text().splitlines()]
    return {
        r["claim_id"]: ClaimRecord.model_validate(r) for r in records if r["claim_id"][-1] == "b"
    }


def sheet_rows(directory: Path, labeller: str) -> list[dict[str, str]]:
    with (directory / BLIND / f"{labeller}.csv").open(newline="") as handle:
        return list(csv.DictReader(handle))


def fill(directory: Path, labeller: str, choose: Any) -> None:
    """What the labeller does: write a label into every empty row."""
    rows = sheet_rows(directory, labeller)
    for row in rows:
        if not row["label"]:
            row["label"] = choose(row)
    with (directory / BLIND / f"{labeller}.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def all_sheets(directory: Path) -> None:
    """Give every twin to an allowed labeller, C first, then the others."""
    for labeller in ["C", "A", "B", "D"]:
        make_sheet(directory, labeller)


# --- kappa ------------------------------------------------------------------------


def test_cohen_kappa() -> None:
    assert cohen_kappa([("SUPPORTED", "SUPPORTED"), ("NOT_FOUND", "NOT_FOUND")]) == 1.0
    # Textbook case: 20 items, two labels, agreement 0.70, chance 0.50 → kappa 0.40.
    pairs = (
        [("CONTRADICTED", "CONTRADICTED")] * 7
        + [("NOT_FOUND", "NOT_FOUND")] * 7
        + [("CONTRADICTED", "NOT_FOUND")] * 3
        + [("NOT_FOUND", "CONTRADICTED")] * 3
    )
    assert cohen_kappa(pairs) == pytest.approx(0.4)
    assert cohen_kappa([]) is None
    assert cohen_kappa([("NOT_FOUND", "NOT_FOUND")] * 3) is None  # one label: undefined


# --- sheets -----------------------------------------------------------------------


def test_a_sheet_holds_only_twins_its_labeller_may_label(data: Path) -> None:
    drafted = {e.pair_id: e.drafted_by for e in read_corruptions(data)}
    added = make_sheet(data, "C")
    rows = sheet_rows(data, "C")
    assert rows and [r["claim_id"] for r in rows] == added.added
    known = twins(data)
    for row in rows:
        twin = known[row["claim_id"]]
        assert "C" not in {twin.annotator, twin.verifier, drafted[twin.pair_id]}
        assert (row["claim_text"], row["cite_key"]) == (twin.claim_text, twin.cite_key)
        # Nothing in the sheet gives the expected label away.
        assert row["label"] == row["expected"] == ""
    assert "failure_mode" not in rows[0]
    assert added.not_allowed == len(known) - len(rows)

    again = make_sheet(data, "C")
    assert again.added == [] and again.total == len(rows)
    others = make_sheet(data, "A")
    assert not set(others.added) & set(added.added)


def test_a_twin_waits_for_its_review(data: Path) -> None:
    entries = read_corruptions(data)
    entries[0].reviewer = None
    write_corruptions(data, entries)
    assert not apply(data).errors
    added = make_sheet(data, "C")
    assert added.unreviewed == 1
    assert f"{entries[0].pair_id}b" not in added.added


# --- scoring ----------------------------------------------------------------------


def test_scoring_records_the_expected_label_once_and_measures_kappa(data: Path) -> None:
    all_sheets(data)
    known = twins(data)
    # Everyone agrees except on one twin, which C calls SUPPORTED.
    wrong = sheet_rows(data, "C")[0]["claim_id"]
    for labeller in MEMBERS:
        fill(data, labeller, lambda row: "SUPPORTED" if row["claim_id"] == wrong
             else known[row["claim_id"]].label)  # fmt: skip

    scored = score(data)
    assert scored.labelled == scored.twins == len(known)
    assert scored.recorded == len(known) and scored.problems == []
    assert scored.agreement.agreed == len(known) - 1
    assert [claim_id for _, claim_id, _ in scored.disagreements] == [wrong]
    pairs = [(known[c].label, known[c].label) for c in known if c != wrong]
    assert scored.agreement.kappa == pytest.approx(
        cohen_kappa([*pairs, ("SUPPORTED", known[wrong].label)])
    )
    assert score(data).recorded == 0  # recorded once

    line = next(p for p in validate(data).progress if "blind labels" in p)
    assert line.startswith("[ ]") and "1 disagreements unresolved" in line
    assert any("blind labels" in e for e in validate(data, final=True).errors)


def test_a_resolution_must_match_the_final_label_and_keeps_the_kappa(data: Path) -> None:
    all_sheets(data)
    known = twins(data)
    wrong = sheet_rows(data, "C")[0]["claim_id"]
    for labeller in MEMBERS:
        fill(data, labeller, lambda row: "SUPPORTED" if row["claim_id"] == wrong
             else known[row["claim_id"]].label)  # fmt: skip
    before = score(data).agreement.kappa
    reviewer = known[wrong].verifier
    resolver = next(m for m in MEMBERS if m not in {"C", reviewer})

    # The third member sides with C: the expected label must follow.
    rows = sheet_rows(data, "C")
    rows[0] |= {"resolved_by": resolver, "resolution": "PARTIALLY_SUPPORTED"}
    with (data / BLIND / "C.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    assert any("set label in corruptions.jsonl" in p for p in score(data).problems)

    entries = read_corruptions(data)
    next(e for e in entries if f"{e.pair_id}b" == wrong).label = "PARTIALLY_SUPPORTED"
    write_corruptions(data, entries)
    assert not apply(data).errors
    after = score(data)
    assert after.problems == [] and after.agreement.kappa == before  # measured, not rewritten
    line = next(p for p in validate(data).progress if "blind labels" in p)
    assert line.startswith("[x]") and "0 disagreements unresolved" in line
    assert not [e for e in validate(data, final=True).errors if "blind" in e]


def test_rows_that_break_the_procedure_are_reported(data: Path) -> None:
    all_sheets(data)
    known = twins(data)
    fill(data, "C", lambda row: known[row["claim_id"]].label)
    rows = sheet_rows(data, "C")
    pair = rows[0]["claim_id"]
    annotator = known[pair].annotator
    # The same twin in a second sheet, held by the member who wrote its claim, with
    # a claim text that no longer matches.
    stolen = dict(rows[0]) | {"label": "", "claim_text": rows[0]["claim_text"] + " Changed."}
    with (data / BLIND / f"{annotator}.csv").open("a", newline="") as handle:
        csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n").writerow(stolen)
    problems = "\n".join(score(data).problems)
    assert f"{pair} is in more than one sheet" in problems
    assert "may not label it blind" in problems
    assert "the claim changed" in problems

    with pytest.raises(ValidationError, match="only to a scored disagreement"):
        BlindRow.model_validate(rows[1] | {"resolved_by": "B", "resolution": rows[1]["label"]})
    (data / BLIND / "notes.txt").write_text("not a sheet")
    assert any("sheets are named" in e for e in read_sheets(data).errors)


def test_the_command_line(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--data", str(data), "blind", "sheet", "--labeller", "C"]) == 0
    assert "Do not open claims.jsonl" in capsys.readouterr().out
    known = twins(data)
    fill(data, "C", lambda row: known[row["claim_id"]].label.lower().replace("_", " "))
    assert main(["--data", str(data), "blind", "score"]) == 0
    out = capsys.readouterr().out
    assert "scored" in out and "blind / expected" in out
    assert all(r["label"] == known[r["claim_id"]].label for r in sheet_rows(data, "C"))
