"""The corruption generator (W2-14) on a fictional data set built in the test:
invented papers, claims and quotes. Nothing here calls a model."""

import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from citeguard_bench.__main__ import main
from citeguard_bench.corrupt import (
    CORRUPTED,
    CORRUPTIONS,
    Corruption,
    Number,
    apply,
    apportion,
    drift_value,
    plan,
    read_corruptions,
    relative_change,
    write_corruptions,
)
from citeguard_bench.dataset import Targets, swap_key, validate
from citeguard_bench.schema import CORRUPTION_TARGETS, ClaimRecord
from pydantic import ValidationError

PAPERS = ["arden2021", "brook2022", "calder2023", "dunmore2023", "elwood2024", "fenn2024"]
# (text before the value, value, text after, numeric) per claim; {key} is the citation.
SHAPES = [
    ("The tagger reaches ", "81.4", "\\% accuracy on the fictional Wren corpus \\citep{{{key}}}."),
    ("Its F1 on the fictional Moss split is ", "0.87", " \\citep{{{key}}}."),
    ("The model was trained with a batch size of ", "256", " sequences \\citep{{{key}}}."),
    ("The index holds ", "12,480", " passages from the fictional Ash collection \\citep{{{key}}}."),
    ("", None, "Retrieval quality drops as documents grow longer \\citep{{{key}}}."),
    (
        "",
        None,
        "Pretraining on the fictional Fern corpus helps low-resource tagging \\citep{{{key}}}.",
    ),
]
MEMBERS = ["A", "B", "C", "D"]


def claim_text(number: int, key: str) -> tuple[str, str | None]:
    before, value, after = SHAPES[number % len(SHAPES)]
    text = f"{before}{value or ''}{after.format(key=key)}"
    return text.replace("fictional", f"fictional No.{number}"), value


def build(directory: Path, claims: int = 18) -> Path:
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
    lines = ["% Fictional chapter for the generator's tests.", "% Second comment line.", ""]
    lines.append("\\chapter{Background}")
    records = []
    for n in range(1, claims + 1):
        key = PAPERS[n % len(PAPERS)]
        text, value = claim_text(n, key)
        if n % 7 == 0:
            lines.append("\\section{More}")
        lines.append(text)
        record: dict[str, Any] = {
            "claim_id": f"C{n:03d}a", "pair_id": f"C{n:03d}", "file": "chapter_clean.tex",
            "line": len(lines), "claim_text": text, "cite_key": key, "label": "SUPPORTED",
            "is_numeric": value is not None,
            "gold_quote": f"Fictional evidence sentence {n} reporting {value or 'a trend'}.",
            "gold_page": 2, "gold_section": str(1 + n % 3), "gold_in_table": n % 2 == 0,
            "graph_conflict_expected": False, "annotator": MEMBERS[n % 4],
        }  # fmt: skip
        if value is not None:
            record |= {"gold_value_paper": value, "gold_value_claim": value}
        if n == 2:
            # A contradiction probe: its conflicting paper must not be a swap target.
            record |= {
                "graph_conflict_expected": True,
                "graph_conflict": {"cite_key": PAPERS[0], "quote": "Fictional 0.80.", "page": 3},
            }
        records.append(record)
    (directory / "chapter_clean.tex").write_text("\n".join(lines) + "\n")
    (directory / "claims.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return directory


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return build(tmp_path / "data")


def clean_claims(directory: Path) -> dict[str, ClaimRecord]:
    claims = [json.loads(line) for line in (directory / "claims.jsonl").read_text().splitlines()]
    return {c["pair_id"]: ClaimRecord.model_validate(c) for c in claims if c["claim_id"][-1] == "a"}


def write_by_hand(directory: Path, reviewer: bool = True) -> None:
    """What the person does after `plan`: writes each hand-made corruption."""
    claims = clean_claims(directory)
    entries = read_corruptions(directory)
    for entry in entries:
        claim = claims[entry.pair_id]
        if entry.claim_text is None and not entry.written:
            entry.claim_text = claim.claim_text.replace("The", "Every", 1).replace(
                " \\citep", " in every setting \\citep", 1
            )
            entry.drafted_by = "B" if claim.annotator != "B" else "C"
        if reviewer:
            entry.reviewer = "D" if claim.annotator != "D" else "A"
    write_corruptions(directory, entries)


# --- the split ---------------------------------------------------------------------


def test_the_split_is_the_protocols_at_90_and_scales() -> None:
    assert apportion(90) == CORRUPTION_TARGETS
    for total in (0, 1, 7, 18, 45, 89):
        assert sum(apportion(total).values()) == total
    assert apportion(18) == {
        "numeric_drift": 5, "polarity_inversion": 2, "scope_inflation": 3,
        "citation_key_swap": 4, "fabricated_metric": 4,
    }  # fmt: skip


# --- numeric drift -------------------------------------------------------------------


def numeric(text: str, value: str) -> ClaimRecord:
    return ClaimRecord(
        claim_id="C001a", pair_id="C001", file="chapter_clean.tex", line=1,
        claim_text=f"{text} \\citep{{arden2021}}.", cite_key="arden2021", label="SUPPORTED",
        is_numeric=True, gold_quote="q", gold_page=1, gold_section="1", gold_in_table=False,
        gold_value_paper=value, gold_value_claim=value, annotator="A",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("It reaches 81.4\\% accuracy", "81.4"),
        ("Its F1 is 0.87", "0.87"),
        ("A batch size of 256 sequences", "256"),
        ("The index holds 12,480 passages", "12,480"),
        ("It reaches 99.2\\% recall", "99.2"),
    ],
)
def test_a_drift_keeps_precision_format_and_range(text: str, value: str) -> None:
    claim = numeric(text, value)
    old = Number.parse(value)
    assert old is not None
    for seed in range(30):
        new_text = drift_value(claim, random.Random(seed))
        assert new_text is not None
        new = Number.parse(new_text)
        assert new is not None
        assert (new.decimals, new.grouped) == (old.decimals, old.grouped)
        assert 0.02 <= relative_change(old.value, new.value) <= 0.15
        if "\\%" in text:
            assert new.value <= 100
        if value == "0.87":
            assert new.value <= 1


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Three layers, 3 in all", "3"),  # 2% to 15% of 3 rounds back to 3
        ("It scores 0.5 and 0.5 again", "0.5"),  # the number is not unique in the claim
        ("A 16k-token context", "16k"),  # not a plain number
        ("A loss of 0", "0"),
    ],
)
def test_claims_that_cannot_carry_a_drift(text: str, value: str) -> None:
    assert drift_value(numeric(text, value), random.Random(0)) is None


# --- plan ------------------------------------------------------------------------------


def test_plan_assigns_the_scaled_split_deterministically(data: Path, tmp_path: Path) -> None:
    result = plan(data, seed=7)
    assert result.unassigned == []
    assert Counter(e.failure_mode for e in read_corruptions(data)) == apportion(18)
    first = (data / CORRUPTIONS).read_text()

    again = build(tmp_path / "again")
    plan(again, seed=7)
    assert (again / CORRUPTIONS).read_text() == first
    other = build(tmp_path / "other")
    plan(other, seed=8)
    assert (other / CORRUPTIONS).read_text() != first


def test_plan_fills_the_scripted_modes_and_leaves_the_rest_to_a_person(data: Path) -> None:
    plan(data, seed=3)
    claims = clean_claims(data)
    for entry in read_corruptions(data):
        claim = claims[entry.pair_id]
        if entry.failure_mode == "numeric_drift":
            assert claim.is_numeric and entry.value and entry.drafted_by == "script"
        elif entry.failure_mode == "citation_key_swap":
            assert entry.swap_to not in {claim.cite_key, None}
            if claim.graph_conflict is not None:
                assert entry.swap_to != claim.graph_conflict.cite_key
        else:
            assert entry.claim_text is None and not entry.written and entry.drafted_by is None


def test_plan_keeps_what_a_person_changed(data: Path) -> None:
    plan(data, seed=3)
    entries = read_corruptions(data)
    manual = next(e for e in entries if not e.written)
    manual.claim_text = "Written by hand \\citep{arden2021}."
    swap = next(e for e in entries if e.failure_mode == "citation_key_swap")
    swap.swap_to = next(k for k in PAPERS if k not in {swap.swap_to})
    write_corruptions(data, entries)
    before = (data / CORRUPTIONS).read_text()
    result = plan(data, seed=99)
    assert result.added == [] and result.kept == 18
    assert (data / CORRUPTIONS).read_text() == before


def test_plan_assigns_only_new_claims(tmp_path: Path) -> None:
    small = build(tmp_path / "small", claims=9)
    plan(small, seed=1)
    kept = {e.pair_id: e for e in read_corruptions(small)}
    bigger = build(tmp_path / "bigger", claims=18)
    (bigger / CORRUPTIONS).write_text((small / CORRUPTIONS).read_text())
    result = plan(bigger, seed=1)
    assert len(result.added) == 9 and result.kept == 9
    after = {e.pair_id: e for e in read_corruptions(bigger)}
    assert all(after[pair] == entry for pair, entry in kept.items())


# --- apply ---------------------------------------------------------------------------


def test_apply_writes_a_chapter_and_records_that_validate(data: Path) -> None:
    plan(data, seed=5)
    write_by_hand(data)
    clean_jsonl = (data / "claims.jsonl").read_text()
    result = apply(data)
    assert result.errors == [] and result.unwritten == [] and len(result.twins) == 18

    report = validate(data)
    assert report.ok, report.errors
    twins = [c for c in report.claims if not c.is_clean]
    clean = clean_claims(data)
    assert len(twins) == 18
    assert (data / "claims.jsonl").read_text().startswith(clean_jsonl)  # unchanged, in front
    chapter = (data / CORRUPTED).read_text().splitlines()
    assert len(chapter) == len((data / "chapter_clean.tex").read_text().splitlines())
    assert chapter[0].startswith("% bench-v1, corrupted twins")
    for twin in twins:
        base = clean[twin.pair_id]
        assert twin.line == base.line and chapter[twin.line - 1] == twin.claim_text
        assert twin.claim_text != base.claim_text
        assert twin.gold_quote == base.gold_quote and twin.annotator == base.annotator
        if twin.failure_mode == "citation_key_swap":
            assert twin.label == "NOT_FOUND" and twin.gold_cite_key == base.cite_key
            assert twin.claim_text == swap_key(base.claim_text, base.cite_key, twin.cite_key)
        if twin.failure_mode == "numeric_drift":
            assert twin.label == "CONTRADICTED"
            assert twin.gold_value_claim != base.gold_value_claim

    # Applying again gives the same files.
    files = {name: (data / name).read_text() for name in ("claims.jsonl", CORRUPTED)}
    apply(data)
    assert {name: (data / name).read_text() for name in files} == files


def test_unwritten_corruptions_leave_their_lines_blank(data: Path) -> None:
    plan(data, seed=5)
    result = apply(data)
    assert result.errors == []
    manual = {e.pair_id for e in read_corruptions(data) if not e.written}
    assert set(result.unwritten) == manual and len(result.twins) == 18 - len(manual)
    chapter = (data / CORRUPTED).read_text().splitlines()
    for pair in manual:
        assert chapter[clean_claims(data)[pair].line - 1] == ""
    assert validate(data).ok


def broken(data: Path, mode: str, **change: Any) -> list[str]:
    plan(data, seed=5)
    write_by_hand(data)
    entries = read_corruptions(data)
    entry = next(e for e in entries if e.failure_mode == mode)
    for name, value in change.items():
        setattr(entry, name, value)
    write_corruptions(data, entries)
    before = (data / "claims.jsonl").read_text()
    result = apply(data)
    assert (data / "claims.jsonl").read_text() == before  # nothing written
    assert not (data / CORRUPTED).exists()
    return result.errors


def test_apply_refuses_a_drift_outside_the_rules(data: Path) -> None:
    claims = clean_claims(data)
    plan(data, seed=5)
    drift = next(e for e in read_corruptions(data) if e.failure_mode == "numeric_drift")
    value = claims[drift.pair_id].gold_value_claim
    assert value is not None
    number = Number.parse(value)
    assert number is not None
    too_far = number.format(number.value * 1.5)
    assert "2% to 15%" in broken(data, "numeric_drift", value=too_far)[0]


def test_apply_refuses_a_drift_that_changes_the_precision(data: Path) -> None:
    plan(data, seed=5)
    drift = next(e for e in read_corruptions(data) if e.failure_mode == "numeric_drift")
    base = Number.parse(clean_claims(data)[drift.pair_id].gold_value_claim or "")
    assert base is not None
    # 5% away, but with one more decimal place (and without thousands commas).
    finer = f"{base.value * 1.05:.{base.decimals + 1}f}"
    assert "precision" in broken(data, "numeric_drift", value=finer)[0]


@pytest.mark.parametrize(("swap_to", "message"), [("zorn2020", "not in papers.csv")])
def test_apply_refuses_an_unknown_swap_target(data: Path, swap_to: str, message: str) -> None:
    assert message in broken(data, "citation_key_swap", swap_to=swap_to)[0]


def test_apply_refuses_a_hand_written_twin_that_cites_another_paper(data: Path) -> None:
    errors = broken(data, "polarity_inversion", claim_text="It got worse \\citep{zorn2020}.")
    assert "must cite exactly" in errors[0]


def test_apply_refuses_a_twin_identical_to_its_claim(data: Path) -> None:
    plan(data, seed=5)
    entry = next(e for e in read_corruptions(data) if e.failure_mode == "scope_inflation")
    original = clean_claims(data)[entry.pair_id].claim_text
    assert "still the ground-truth claim" in broken(data, "scope_inflation", claim_text=original)[0]


def test_the_reviewer_is_not_the_claims_author(data: Path) -> None:
    plan(data, seed=5)
    entry = next(e for e in read_corruptions(data) if e.failure_mode == "fabricated_metric")
    author = clean_claims(data)[entry.pair_id].annotator
    assert "reviewer" in broken(data, "fabricated_metric", reviewer=author)[0]


# --- validate ------------------------------------------------------------------------


def test_validate_catches_a_swap_that_also_rewrites_the_claim(data: Path) -> None:
    plan(data, seed=5)
    write_by_hand(data)
    apply(data)
    lines = (data / "claims.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    swap = next(r for r in records if r.get("failure_mode") == "citation_key_swap")
    swap["claim_text"] = swap["claim_text"].replace("\\citep", "clearly \\citep", 1)
    chapter = (data / CORRUPTED).read_text().splitlines()
    chapter[swap["line"] - 1] = swap["claim_text"]
    (data / CORRUPTED).write_text("\n".join(chapter) + "\n")
    (data / "claims.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    assert any("changes only the cite key" in e for e in validate(data).errors)


def test_the_final_check_needs_the_split_and_a_review_of_every_twin(data: Path) -> None:
    plan(data, seed=5)
    write_by_hand(data, reviewer=False)
    apply(data)
    targets = Targets(
        papers=(6, 6), ground_truth=18, numeric=1, per_paper=(1, 6), in_table=1,
        graph_conflicts=1, corruptions=dict(apportion(18)),
    )  # fmt: skip
    report = validate(data, final=True, targets=targets)
    assert any("corrupted twins: 18 of 18, 0 reviewed" in e for e in report.errors)

    write_by_hand(data, reviewer=True)
    apply(data)
    report = validate(data, final=True, targets=targets)
    assert not any("corrupted twins" in e for e in report.errors)


# --- the work file and the command ------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"failure_mode": "numeric_drift"}, "value is set exactly for numeric drift"),
        ({"failure_mode": "polarity_inversion", "value": "3"}, "value is set exactly"),
        ({"failure_mode": "citation_key_swap"}, "swap_to is set exactly"),
        ({"failure_mode": "scope_inflation", "drafted_by": "script"}, "written by a person"),
        ({"failure_mode": "fabricated_metric", "drafted_by": "model:x"}, "prompt in note"),
        ({"failure_mode": "fabricated_metric", "drafted_by": "E"}, "drafted_by is"),
        ({"failure_mode": "polarity_inversion", "claim_text": "two\nlines"}, "one non-empty line"),
    ],
)
def test_entries_fit_their_mode(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Corruption.model_validate({"pair_id": "C001", **fields})


def test_the_command(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--data", str(data), "corrupt", "plan", "--seed", "4"]) == 0
    out = capsys.readouterr().out
    assert "18 pairs assigned, 0 kept" in out and "to write by hand" in out
    assert main(["--data", str(data), "corrupt", "apply"]) == 0
    assert "still to write" in capsys.readouterr().out
    entries = read_corruptions(data)
    drift = next(e for e in entries if e.failure_mode == "numeric_drift")
    drift.value = "1"
    write_corruptions(data, entries)
    assert main(["--data", str(data), "corrupt", "apply"]) == 1
    assert "nothing written" in capsys.readouterr().err
