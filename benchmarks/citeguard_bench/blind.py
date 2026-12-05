"""Blind labelling of the corrupted twins and its agreement (W2-14).

EVALUATION.md, "Labelling procedure", steps 3 and 4: after corruption, a member
who did not write the base claim labels each twin without seeing the expected
label. Agreement between the blind labels and the expected labels is reported
as Cohen's kappa, and a third member resolves each disagreement.

Each labeller has one sheet, `data/blind/<letter>.csv`, with one row per twin:

- `blind sheet --labeller C` appends the twins C may label: reviewed twins
  whose base claim C did not write, which C did not draft or review, and which
  no sheet holds yet. A row shows the claim and its paper, never its label or
  failure mode.
- The labeller fills `label` from the paper alone.
- `blind score` records each labelled row's expected label in `expected`, once,
  so that a label corrected after a resolution does not change the agreement
  that was measured. It then prints the agreement, Cohen's kappa and the
  disagreements.
- A third member, neither the labeller nor the twin's reviewer, resolves each
  disagreement in `resolved_by` and `resolution`. When the resolution differs
  from the expected label, the reviewer sets `label` in corruptions.jsonl to
  match, and runs `corrupt apply`.

`validate` reports the progress, and with `--final` it requires every twin to be
labelled blind, scored and, where the labels disagree, resolved consistently.

No model labels anything here (EVALUATION.md, "Labelling procedure", step 5).
"""

import csv
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from citeguard_bench.schema import ClaimRecord, Label, Member

BLIND: Final = "blind"
COLUMNS: Final = [
    "claim_id",
    "cite_key",
    "line",
    "claim_text",
    "label",
    "expected",
    "resolved_by",
    "resolution",
    "note",
]
LABELS: Final[tuple[str, ...]] = get_args(Label)
MEMBERS: Final[tuple[str, ...]] = get_args(Member)


class BlindError(Exception):
    """The sheets cannot be read or written."""


class BlindRow(BaseModel):
    """One row of a labeller's sheet. Empty cells are `None`."""

    model_config = ConfigDict(extra="forbid")

    claim_id: Annotated[str, Field(pattern=r"^C\d{3}b$")]
    cite_key: str
    line: Annotated[int, Field(ge=1)]
    claim_text: str
    label: Label | None = None
    expected: Label | None = None
    resolved_by: Member | None = None
    resolution: Label | None = None
    note: str | None = None

    @field_validator("label", "expected", "resolved_by", "resolution", "note", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if value in LABELS or value in MEMBERS:
                return value
            upper = value.upper().replace(" ", "_")
            if upper in LABELS:
                return upper
        return value or None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        problems: list[str] = []
        if self.expected is not None and self.label is None:
            problems.append("expected is recorded only for a labelled row")
        if (self.resolved_by is None) != (self.resolution is None):
            problems.append("resolved_by and resolution are set together")
        if self.resolution is not None and (self.expected is None or self.label == self.expected):
            problems.append("a resolution belongs only to a scored disagreement")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def disagrees(self) -> bool:
        return self.label is not None and self.expected is not None and self.label != self.expected

    def cells(self) -> dict[str, str]:
        values = self.model_dump()
        return {column: "" if values[column] is None else str(values[column]) for column in COLUMNS}


@dataclass
class Sheet:
    labeller: str
    path: Path
    rows: list[BlindRow]


@dataclass
class Agreement:
    """Blind labels against the expected labels, over the scored rows."""

    scored: int
    agreed: int
    kappa: float | None
    # confusion[blind][expected]
    confusion: dict[str, dict[str, int]]

    @property
    def observed(self) -> float | None:
        return self.agreed / self.scored if self.scored else None


@dataclass
class BlindCheck:
    errors: list[str] = field(default_factory=list)
    sheets: list[Sheet] = field(default_factory=list)


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Cohen's kappa of (blind, expected) pairs; `None` when it is undefined
    (no pairs, or both raters gave one and the same label throughout)."""
    if not pairs:
        return None
    n = len(pairs)
    observed = sum(a == b for a, b in pairs) / n
    first, second = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    expected = sum(first[label] * second[label] for label in LABELS) / (n * n)
    if expected == 1:
        return None
    return (observed - expected) / (1 - expected)


def agreement(rows: list[BlindRow]) -> Agreement:
    pairs = [(r.label, r.expected) for r in rows if r.label is not None and r.expected is not None]
    confusion = {blind: dict.fromkeys(LABELS, 0) for blind in LABELS}
    for blind, expected in pairs:
        confusion[blind][expected] += 1
    return Agreement(
        scored=len(pairs),
        agreed=sum(a == b for a, b in pairs),
        kappa=cohen_kappa([(a, b) for a, b in pairs]),
        confusion=confusion,
    )


def read_sheets(directory: Path) -> BlindCheck:
    """Every sheet in `data/blind/`, with format errors collected, not raised."""
    found = BlindCheck()
    folder = directory / BLIND
    if not folder.exists():
        return found
    for path in sorted(folder.iterdir()):
        if path.name.startswith("."):
            continue
        if path.suffix != ".csv" or path.stem not in MEMBERS:
            found.errors.append(f"{BLIND}/{path.name}: sheets are named A.csv to D.csv")
            continue
        rows: list[BlindRow] = []
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames != COLUMNS:
                found.errors.append(f"{BLIND}/{path.name}: the columns must be {','.join(COLUMNS)}")
                continue
            for number, cells in enumerate(reader, start=2):
                try:
                    rows.append(BlindRow.model_validate(cells))
                except ValidationError as error:
                    brief = "; ".join(
                        e["msg"].removeprefix("Value error, ") for e in error.errors()
                    )
                    found.errors.append(f"{BLIND}/{path.name}:{number}: {brief}")
        found.sheets.append(Sheet(labeller=path.stem, path=path, rows=rows))
    return found


def write_sheet(sheet: Sheet) -> None:
    sheet.path.parent.mkdir(parents=True, exist_ok=True)
    with sheet.path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in sorted(sheet.rows, key=lambda r: r.claim_id):
            writer.writerow(row.cells())


def excluded(twin: ClaimRecord, drafted_by: str | None) -> set[str]:
    """The members who may not label `twin` blind: who wrote its base claim,
    drafted it, or reviewed it (and so saw the expected label)."""
    members: set[str] = {twin.annotator}
    if twin.verifier is not None:
        members.add(twin.verifier)
    if drafted_by in MEMBERS:
        members.add(drafted_by)
    return members


def check_sheets(
    found: BlindCheck, twins: dict[str, ClaimRecord], drafted: dict[str, str | None]
) -> list[str]:
    """Each row against the twin it labels: it exists, says what the twin says,
    is held once, and was labelled and resolved by members allowed to."""
    problems: list[str] = []
    holders: dict[str, list[str]] = {}
    for sheet in found.sheets:
        for row in sheet.rows:
            where = f"{BLIND}/{sheet.labeller}.csv: {row.claim_id}"
            holders.setdefault(row.claim_id, []).append(sheet.labeller)
            twin = twins.get(row.claim_id)
            if twin is None:
                problems.append(f"{where} is not a corrupted claim in claims.jsonl")
                continue
            if (row.claim_text, row.cite_key, row.line) != (
                twin.claim_text,
                twin.cite_key,
                twin.line,
            ):
                problems.append(
                    f"{where}: the claim changed after the sheet was made; clear the row's"
                    " label and label it again"
                )
            if sheet.labeller in excluded(twin, drafted.get(twin.pair_id)):
                problems.append(
                    f"{where}: {sheet.labeller} wrote, drafted or reviewed this pair and may"
                    " not label it blind"
                )
            if row.resolved_by is not None and row.resolved_by in {sheet.labeller, twin.verifier}:
                problems.append(
                    f"{where}: the resolver must be neither the labeller nor the reviewer"
                )
            if row.resolution is not None and row.resolution != twin.label:
                problems.append(
                    f"{where}: resolved as {row.resolution} but the expected label is"
                    f" {twin.label}; set label in corruptions.jsonl and run corrupt apply"
                )
    problems += [
        f"{BLIND}: {claim_id} is in more than one sheet ({', '.join(sheets)})"
        for claim_id, sheets in holders.items()
        if len(sheets) > 1
    ]
    return problems


def _twins_and_drafts(directory: Path) -> tuple[dict[str, ClaimRecord], dict[str, str | None]]:
    from citeguard_bench.corrupt import CorruptionError, read_corruptions
    from citeguard_bench.dataset import Report, read_claims

    report = Report()
    claims = read_claims(directory, report)
    if report.errors:
        raise BlindError("\n".join(report.errors))
    try:
        entries = read_corruptions(directory)
    except CorruptionError as error:
        raise BlindError(str(error)) from error
    twins = {c.claim_id: c for c in claims if not c.is_clean}
    return twins, {e.pair_id: e.drafted_by for e in entries}


@dataclass
class Added:
    sheet: Path
    added: list[str]
    total: int
    not_allowed: int
    unreviewed: int


def make_sheet(directory: Path, labeller: str) -> Added:
    """Append to `labeller`'s sheet the twins they may label and no sheet holds."""
    if labeller not in MEMBERS:
        raise BlindError(f"the labeller is a track letter, one of {', '.join(MEMBERS)}")
    twins, drafted = _twins_and_drafts(directory)
    found = read_sheets(directory)
    if found.errors:
        raise BlindError("\n".join(found.errors))
    held = {row.claim_id for sheet in found.sheets for row in sheet.rows}
    sheet = next(
        (s for s in found.sheets if s.labeller == labeller),
        Sheet(labeller=labeller, path=directory / BLIND / f"{labeller}.csv", rows=[]),
    )
    added: list[str] = []
    not_allowed = unreviewed = 0
    for claim_id, twin in sorted(twins.items()):
        if claim_id in held:
            continue
        if twin.verifier is None:  # the review may still change its label
            unreviewed += 1
            continue
        if labeller in excluded(twin, drafted.get(twin.pair_id)):
            not_allowed += 1
            continue
        sheet.rows.append(
            BlindRow(
                claim_id=claim_id,
                cite_key=twin.cite_key,
                line=twin.line,
                claim_text=twin.claim_text,
            )
        )
        added.append(claim_id)
    if added or not sheet.path.exists():
        write_sheet(sheet)
    return Added(
        sheet=sheet.path,
        added=added,
        total=len(sheet.rows),
        not_allowed=not_allowed,
        unreviewed=unreviewed,
    )


@dataclass
class Scored:
    recorded: int
    agreement: Agreement
    labelled: int
    twins: int
    disagreements: list[tuple[str, str, BlindRow]]
    problems: list[str]


def score(directory: Path) -> Scored:
    """Record the expected label of each newly labelled row, then measure."""
    twins, drafted = _twins_and_drafts(directory)
    found = read_sheets(directory)
    if found.errors:
        raise BlindError("\n".join(found.errors))
    recorded = 0
    for sheet in found.sheets:
        changed = False
        for index, row in enumerate(sheet.rows):
            twin = twins.get(row.claim_id)
            if row.label is not None and row.expected is None and twin is not None:
                sheet.rows[index] = row.model_copy(update={"expected": twin.label})
                recorded += 1
                changed = True
        if changed:
            write_sheet(sheet)
    rows = [row for sheet in found.sheets for row in sheet.rows]
    return Scored(
        recorded=recorded,
        agreement=agreement(rows),
        labelled=sum(row.label is not None for row in rows),
        twins=len(twins),
        disagreements=[
            (sheet.labeller, row.claim_id, row)
            for sheet in found.sheets
            for row in sheet.rows
            if row.disagrees
        ],
        problems=check_sheets(found, twins, drafted),
    )


def check_blind(directory: Path, claims: list[ClaimRecord]) -> tuple[str, bool, list[str]]:
    """For `validate`: the progress line, whether the step is complete, and the
    errors. Reads only; `blind score` is what records expected labels."""
    from citeguard_bench.corrupt import CorruptionError, read_corruptions

    found = read_sheets(directory)
    twins = {c.claim_id: c for c in claims if not c.is_clean}
    try:
        drafted = {e.pair_id: e.drafted_by for e in read_corruptions(directory)}
    except CorruptionError:
        drafted = {}  # validate reports corruptions.jsonl through `corrupt apply`
    errors = found.errors + check_sheets(found, twins, drafted)
    rows = [row for sheet in found.sheets for row in sheet.rows]
    measured = agreement(rows)
    labelled = {row.claim_id for row in rows if row.label is not None}
    scored = {row.claim_id for row in rows if row.expected is not None}
    unresolved = sum(1 for row in rows if row.disagrees and row.resolution is None)
    kappa = "n/a" if measured.kappa is None else f"{measured.kappa:.2f}"
    line = (
        f"blind labels: {len(labelled & twins.keys())} of {len(twins)} twins, "
        f"{len(scored & twins.keys())} scored, kappa {kappa}, {unresolved} disagreements unresolved"
    )
    complete = bool(twins) and scored >= twins.keys() and unresolved == 0 and not errors
    return line, complete, errors
