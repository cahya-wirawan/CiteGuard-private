"""Loading and checking `benchmarks/data/` as a whole (EVALUATION.md).

Errors break the format and must be fixed before a change is merged. Warnings
point at something a person should look at (a claim that copies its quote, a value
missing from its quote); they never block. The targets of the protocol (90 claims,
45 numeric, …) are reported as progress while the benchmark is being built, and
become errors with `final=True`, which W2-14 uses before freezing `bench-v1`.

Nothing here judges whether a paper supports a claim: that is the annotators' and
verifiers' work, done without a model (EVALUATION.md, "Labelling procedure").
"""

import csv
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from citeguard_bench.schema import (
    CORRUPTION_TARGETS,
    DEFAULT_LABEL,
    ClaimRecord,
    FailureMode,
    PaperRecord,
)

PAPERS = "papers.csv"
REFERENCES = "references.bib"
CLAIMS = "claims.jsonl"
PAPER_COLUMNS = ["cite_key", "arxiv_id", "title", "year", "licence", "sha256"]

CITE = re.compile(
    r"\\(?:cite|citep|citet|citealp|citeauthor|citeyear)\*?(?:\[[^\]]*\]){0,2}\{([^}]*)\}"
)
BIB_KEY = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,")
# Paraphrase, not copy: a run of this many words shared with the quote is flagged.
COPIED_WORDS = 8


@dataclass
class Targets:
    """The selection rules of EVALUATION.md, "Corpus" and "Ground-truth claims"."""

    papers: tuple[int, int] = (15, 20)
    ground_truth: int = 90
    numeric: int = 45
    per_paper: tuple[int, int] = (4, 6)
    in_table: int = 15
    graph_conflicts: int = 10
    # "Corruptions": one twin per ground-truth claim, split over the failure modes.
    corruptions: dict[FailureMode, int] = field(default_factory=lambda: dict(CORRUPTION_TARGETS))
    # "Labelling procedure", steps 3 and 4: every twin labelled blind, disagreements resolved.
    blind_labels: bool = True


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    progress: list[str] = field(default_factory=list)
    papers: list[PaperRecord] = field(default_factory=list)
    claims: list[ClaimRecord] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def read_papers(
    directory: Path, report: Report, record: type[PaperRecord] = PaperRecord
) -> list[PaperRecord]:
    """The rows of papers.csv; `record` is the row type (the development set's
    allows any BibTeX key as `cite_key`)."""
    path = directory / PAPERS
    if not path.exists():
        report.errors.append(f"{PAPERS}: missing")
        return []
    papers: list[PaperRecord] = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != PAPER_COLUMNS:
            report.errors.append(f"{PAPERS}: the columns must be {','.join(PAPER_COLUMNS)}")
            return []
        for number, row in enumerate(reader, start=2):
            values: dict[str, str | None] = {k: (v or "").strip() for k, v in row.items()}
            values["sha256"] = values["sha256"] or None
            try:
                papers.append(record.model_validate(values))
            except ValidationError as error:
                report.errors.append(f"{PAPERS}:{number}: {_brief(error)}")
    keys = Counter(p.cite_key for p in papers)
    ids = Counter(p.arxiv_id.rsplit("v", 1)[0] for p in papers)
    report.errors += [f"{PAPERS}: cite_key {k} appears {n} times" for k, n in keys.items() if n > 1]
    report.errors += [
        f"{PAPERS}: arXiv paper {i} appears {n} times" for i, n in ids.items() if n > 1
    ]
    return papers


def read_claims(directory: Path, report: Report) -> list[ClaimRecord]:
    path = directory / CLAIMS
    if not path.exists():
        report.errors.append(f"{CLAIMS}: missing")
        return []
    claims: list[ClaimRecord] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            claims.append(ClaimRecord.model_validate(json.loads(line)))
        except json.JSONDecodeError as error:
            report.errors.append(f"{CLAIMS}:{number}: not JSON ({error.msg})")
        except ValidationError as error:
            report.errors.append(f"{CLAIMS}:{number}: {_brief(error)}")
    return claims


def _brief(error: ValidationError) -> str:
    parts = []
    for e in error.errors():
        where = ".".join(str(part) for part in e["loc"]) or "record"
        parts.append(f"{where}: {e['msg'].removeprefix('Value error, ')}")
    return "; ".join(parts)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:[.,][0-9]+)*", CITE.sub(" ", text).lower())


def longest_shared_run(claim: str, quote: str) -> int:
    """The longest run of consecutive words that the claim and the quote share."""
    a, b = _words(claim), _words(quote)
    best, previous = 0, [0] * (len(b) + 1)
    for word in a:
        current = [0] * (len(b) + 1)
        for j, other in enumerate(b, start=1):
            if word == other:
                current[j] = previous[j - 1] + 1
                best = max(best, current[j])
        previous = current
    return best


def number_in(value: str, text: str) -> bool:
    return re.search(rf"(?<![\d.]){re.escape(value)}(?![\d])", text) is not None


def _number_token(value: str) -> str:
    """`value` as a whole number: not part of a longer number such as 81.45 or 1,024."""
    return rf"(?<![\d.,]){re.escape(value)}(?![\d]|[.,]\d)"


def occurrences(value: str, text: str) -> int:
    """How often `value` occurs in `text` as a whole number."""
    return len(re.findall(_number_token(value), text))


def replace_value(text: str, old: str, new: str) -> str:
    """The text with the first whole-number occurrence of `old` replaced by `new`."""
    return re.sub(_number_token(old), new, text, count=1)


def swap_key(text: str, old: str, new: str) -> str:
    """The line with its citation of `old` replaced by `new`, the rest unchanged."""

    def replace(match: re.Match[str]) -> str:
        keys = [new if key.strip() == old else key for key in match.group(1).split(",")]
        start, end = match.start(1) - match.start(0), match.end(1) - match.start(0)
        return match.group(0)[:start] + ",".join(keys) + match.group(0)[end:]

    return CITE.sub(replace, text)


def check_twin(twin: ClaimRecord, base: ClaimRecord) -> list[str]:
    """What a scripted twin must keep from its ground-truth claim: a swap only
    changes the key, a numeric drift only the number."""
    problems: list[str] = []
    if twin.failure_mode == "citation_key_swap":
        if twin.gold_cite_key != base.cite_key:
            problems.append(f"gold_cite_key must be {base.cite_key}, the claim's own paper")
        if swap_key(base.claim_text, base.cite_key, twin.cite_key) != twin.claim_text:
            problems.append("a citation-key swap changes only the cite key")
    elif twin.failure_mode == "numeric_drift" and base.gold_value_claim and twin.gold_value_claim:
        if replace_value(base.claim_text, base.gold_value_claim, twin.gold_value_claim) != (
            twin.claim_text
        ):
            problems.append("a numeric drift changes only the number")
    if twin.failure_mode != "citation_key_swap" and twin.cite_key != base.cite_key:
        problems.append("only a citation-key swap cites another paper")
    return problems


def check_claims(directory: Path, report: Report, papers: list[PaperRecord]) -> None:
    keys = {p.cite_key for p in papers}
    chapters: dict[str, list[str]] = {}
    seen_lines: dict[tuple[str, int], str] = {}
    for claim_id, count in Counter(c.claim_id for c in report.claims).items():
        if count > 1:
            report.errors.append(f"{CLAIMS}: claim_id {claim_id} appears {count} times")

    for claim in report.claims:
        where = f"{claim.claim_id}"
        for role, key in (
            ("cite_key", claim.cite_key),
            ("gold_cite_key", claim.gold_cite_key),
            ("graph_conflict.cite_key", claim.graph_conflict and claim.graph_conflict.cite_key),
        ):
            if key and key not in keys:
                report.errors.append(f"{where}: {role} {key} is not in {PAPERS}")

        if claim.file not in chapters:
            path = directory / claim.file
            chapters[claim.file] = (
                path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            )
            if not path.exists():
                report.errors.append(f"{claim.file}: missing, but {CLAIMS} refers to it")
        lines = chapters[claim.file]
        if lines:
            if claim.line > len(lines):
                report.errors.append(f"{where}: {claim.file} has no line {claim.line}")
            else:
                text = lines[claim.line - 1].strip()
                if text != claim.claim_text:
                    report.errors.append(
                        f"{where}: claim_text differs from {claim.file}:{claim.line}"
                    )
                cited = [k.strip() for m in CITE.finditer(text) for k in m.group(1).split(",")]
                if cited != [claim.cite_key]:
                    report.errors.append(
                        f"{where}: {claim.file}:{claim.line} must cite exactly "
                        f"{claim.cite_key}, found {cited or 'no citation'}"
                    )
        previous = seen_lines.setdefault((claim.file, claim.line), claim.claim_id)
        if previous != claim.claim_id:
            report.errors.append(f"{where}: {claim.file}:{claim.line} already holds {previous}")

        run = longest_shared_run(claim.claim_text, claim.gold_quote)
        if claim.is_clean and run >= COPIED_WORDS:
            report.warnings.append(
                f"{where}: shares {run} consecutive words with its quote; paraphrase it"
            )
        if claim.is_numeric and claim.gold_value_paper and claim.gold_value_claim:
            if not number_in(claim.gold_value_paper, claim.gold_quote):
                report.warnings.append(
                    f"{where}: gold_value_paper {claim.gold_value_paper} is not in gold_quote"
                )
            if not number_in(claim.gold_value_claim, claim.claim_text):
                report.warnings.append(
                    f"{where}: gold_value_claim {claim.gold_value_claim} is not in claim_text"
                )
        if claim.failure_mode and claim.label != DEFAULT_LABEL[claim.failure_mode]:
            report.warnings.append(
                f"{where}: {claim.failure_mode} is labelled {claim.label}, not the default "
                f"{DEFAULT_LABEL[claim.failure_mode]}; make sure the reviewer decided this"
            )

    clean = {c.pair_id: c for c in report.claims if c.is_clean}
    for claim in report.claims:
        if claim.is_clean:
            continue
        base = clean.get(claim.pair_id)
        if base is None:
            report.errors.append(
                f"{claim.claim_id}: its ground-truth twin {claim.pair_id}a is missing"
            )
        else:
            report.errors += [f"{claim.claim_id}: {p}" for p in check_twin(claim, base)]


def check_references(directory: Path, report: Report, papers: list[PaperRecord]) -> None:
    path = directory / REFERENCES
    if not path.exists():
        report.errors.append(f"{REFERENCES}: missing")
        return
    bib = Counter(BIB_KEY.findall(path.read_text(encoding="utf-8")))
    keys = {p.cite_key for p in papers}
    report.errors += [f"{REFERENCES}: {k} appears {n} times" for k, n in bib.items() if n > 1]
    report.errors += [f"{REFERENCES}: no entry for {k}" for k in sorted(keys - bib.keys())]
    report.errors += [f"{REFERENCES}: {k} is not in {PAPERS}" for k in sorted(bib.keys() - keys)]


def check_targets(report: Report, targets: Targets, final: bool) -> None:
    clean = [c for c in report.claims if c.is_clean]
    per_paper = Counter(c.cite_key for c in clean)
    low, high = targets.per_paper
    outside = sorted(
        f"{p.cite_key} ({per_paper[p.cite_key]})"
        for p in report.papers
        if not low <= per_paper[p.cite_key] <= high
    )
    verified = sum(1 for c in clean if c.verifier)
    numeric = sum(c.is_numeric for c in clean)
    rows: list[tuple[str, bool]] = [
        (
            f"papers: {len(report.papers)} (target {targets.papers[0]} to {targets.papers[1]})",
            targets.papers[0] <= len(report.papers) <= targets.papers[1],
        ),
        (
            f"ground-truth claims: {len(clean)} of {targets.ground_truth}, {verified} verified",
            len(clean) == targets.ground_truth and verified == len(clean),
        ),
        (
            f"numeric claims: {numeric} (target at least {targets.numeric})",
            numeric >= targets.numeric,
        ),
        (
            f"evidence in a table: {sum(c.gold_in_table for c in clean)} "
            f"(target at least {targets.in_table})",
            sum(c.gold_in_table for c in clean) >= targets.in_table,
        ),
        (
            f"contradiction probes: {sum(c.graph_conflict_expected for c in clean)} "
            f"(target at least {targets.graph_conflicts})",
            sum(c.graph_conflict_expected for c in clean) >= targets.graph_conflicts,
        ),
        (
            f"papers outside {low} to {high} claims: {', '.join(outside) or 'none'}",
            not outside,
        ),
    ]
    twins = [c for c in report.claims if not c.is_clean]
    modes = Counter(c.failure_mode for c in twins)
    split = ", ".join(f"{mode} {modes[mode]}/{n}" for mode, n in targets.corruptions.items())
    reviewed = sum(1 for c in twins if c.verifier)
    rows.append(
        (
            f"corrupted twins: {len(twins)} of {sum(targets.corruptions.values())}, "
            f"{reviewed} reviewed ({split})",
            all(modes[mode] == n for mode, n in targets.corruptions.items())
            and len(twins) == sum(targets.corruptions.values())
            and reviewed == len(twins),
        )
    )
    for paper, sections in _sections(clean).items():
        if per_paper[paper] > 1 and len(sections) == 1:
            report.warnings.append(f"{paper}: all claims come from section {sections.pop()}")
    for text, met in rows:
        report.progress.append(f"[{'x' if met else ' '}] {text}")
        if final and not met:
            report.errors.append(f"target not met: {text}")


def _sections(claims: list[ClaimRecord]) -> dict[str, set[str]]:
    sections: dict[str, set[str]] = {}
    for claim in claims:
        sections.setdefault(claim.cite_key, set()).add(claim.gold_section.split(".")[0])
    return sections


def validate(directory: Path, final: bool = False, targets: Targets | None = None) -> Report:
    report = Report()
    report.papers = read_papers(directory, report)
    report.claims = read_claims(directory, report)
    check_references(directory, report, report.papers)
    check_claims(directory, report, report.papers)
    targets = targets or Targets()
    check_targets(report, targets, final)
    # Imported here: blind imports corrupt, which imports this module.
    from citeguard_bench.blind import check_blind

    line, complete, errors = check_blind(directory, report.claims)
    report.errors += errors
    report.progress.append(f"[{'x' if complete else ' '}] {line}")
    if final and targets.blind_labels and not complete:
        report.errors.append(f"target not met: {line}")
    return report
