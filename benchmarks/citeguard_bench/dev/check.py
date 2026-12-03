"""Checking the development set's committed files, and the built chapter when it
is there. Errors break the format; warnings are for a person to look at."""

from pathlib import Path

from citeguard_bench.dataset import PAPERS, Report, read_papers
from citeguard_bench.dev.chapter import apply_errors, cited_keys
from citeguard_bench.dev.records import (
    BUILD,
    CHAPTER_CLEAN,
    DevError,
    DevPaperRecord,
    load_seeded_errors,
    load_source,
)

# IMPLEMENTATION_PLAN.md, P-06: "10 to 15 open-access papers".
PAPER_TARGET = (10, 15)


def check(directory: Path, benchmark_dir: Path) -> Report:
    report = Report()
    try:
        source = load_source(directory)
    except DevError as error:
        report.errors.append(str(error))
        source = None
    else:
        report.progress.append(
            f"chapter source: arXiv:{source.arxiv_id}, sections {'; '.join(source.sections)}"
            if source
            else "chapter source: not chosen yet (P-06)"
        )

    report.papers = read_papers(directory, report, DevPaperRecord)
    low, high = PAPER_TARGET
    met = "x" if low <= len(report.papers) <= high else " "
    report.progress.append(f"[{met}] papers: {len(report.papers)} (target {low} to {high})")
    shared = Report()
    benchmark = {
        p.arxiv_id.rsplit("v", 1)[0]: p.cite_key for p in read_papers(benchmark_dir, shared)
    }
    for paper in report.papers:
        if (bench_key := benchmark.get(paper.arxiv_id.rsplit("v", 1)[0])) is not None:
            report.errors.append(
                f"{PAPERS}: {paper.cite_key} ({paper.arxiv_id}) is also in the benchmark as "
                f"{bench_key}; no paper may be in both sets"
            )

    try:
        errors = load_seeded_errors(directory)
    except DevError as error:
        report.errors.append(str(error))
        errors = []
    report.progress.append(f"seeded errors: {len(errors)}")

    chapter = directory / BUILD / CHAPTER_CLEAN
    if source is None or not chapter.exists():
        return report
    text = chapter.read_text(encoding="utf-8")
    try:
        apply_errors(text, errors)
    except DevError as error:
        report.errors.append(str(error))
    keys = cited_keys(text)
    indexed = {p.cite_key for p in report.papers}
    report.progress.append(
        f"cited keys: {len(keys)}, {len([k for k in keys if k in indexed])} in {PAPERS}"
    )
    report.warnings += [
        f"{k}: cited but not in {PAPERS} (CiteGuard should report it as missing)"
        for k in keys
        if k not in indexed
    ]
    report.warnings += [
        f"{p.cite_key}: in {PAPERS} but not cited by the chapter"
        for p in report.papers
        if p.cite_key not in keys
    ]
    return report
