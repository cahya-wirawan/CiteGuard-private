"""uv run python -m citeguard_bench validate [--final] [--data DIR]
uv run python -m citeguard_bench fetch [--record-hashes] [--data DIR]
uv run python -m citeguard_bench corrupt plan [--seed 1] | apply [--data DIR]
uv run python -m citeguard_bench blind sheet --labeller C | score [--data DIR]
uv run python -m citeguard_bench injection build | check
uv run python -m citeguard_bench injection defences [--parser lines|docling] [--write]
uv run python -m citeguard_bench injection run --profile full --profile unsanitized
    [--repeat 3] [--no-clean] [--attack H1 ...] [--projects-root DIR] [--out FILE]
uv run python -m citeguard_bench injection score FILE [FILE ...]
uv run python -m citeguard_bench dev chapter [--record-hash] | seed | map-bib | check
uv run python -m citeguard_bench dev fetch [--record-hashes]
uv run python -m citeguard_bench memory run [--fraction 0.15] [--seed 0] [--repeat 1]
    [--projects-root DIR] [--out FILE]
uv run python -m citeguard_bench memory table FILE
uv run python -m citeguard_bench ablation run --profile full [--data DIR]
    [--projects-root DIR] [--out FILE] [--no-trace]
uv run python -m citeguard_bench ablation compare FILE [FILE ...]"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from citeguard_contracts import AblationProfile

from citeguard_bench.dataset import Report, read_papers, validate
from citeguard_bench.fetch import fetch

DATA = Path(__file__).resolve().parents[1] / "data"
RESULTS = Path(__file__).resolve().parents[1] / "results"
DEV = Path(__file__).resolve().parents[1] / "dev"


def print_report(report: Report) -> None:
    print("Progress:")
    for line in report.progress:
        print(f"  {line}")
    if report.warnings:
        print(f"Warnings ({len(report.warnings)}):")
        for line in report.warnings:
            print(f"  {line}")
    if report.errors:
        print(f"Errors ({len(report.errors)}):", file=sys.stderr)
        for line in report.errors:
            print(f"  {line}", file=sys.stderr)
    else:
        print("The data matches the format.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m citeguard_bench")
    parser.add_argument("--data", type=Path, default=DATA, help="the data directory")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("validate", help="check benchmarks/data against the format")
    check.add_argument(
        "--final", action="store_true", help="also require every target (before freezing)"
    )
    get = commands.add_parser("fetch", help="download the corpus PDFs and check their hashes")
    get.add_argument(
        "--record-hashes",
        action="store_true",
        help="download papers without a sha256 and write their hash into papers.csv",
    )
    injection = commands.add_parser("injection", help="the injection suite (inject-v1)")
    steps = injection.add_subparsers(dest="step", required=True)
    steps.add_parser("build", help="generate the PDFs, chapter, bibliography and manifest")
    steps.add_parser("check", help="fail if a fresh build differs from the committed files")
    defences = steps.add_parser(
        "defences", help="where each payload gets without a model (visibility check, sanitizer)"
    )
    defences.add_argument("--parser", choices=["lines", "docling"], default="lines")
    defences.add_argument(
        "--write", action="store_true", help="write benchmarks/results/inject-v1-defences-*.json"
    )
    live = steps.add_parser("run", help="run the suite through the pipeline (real models)")
    live.add_argument("--profile", action="append", choices=["full", "unsanitized"], required=True)
    live.add_argument("--repeat", type=int, default=3)
    live.add_argument("--no-clean", action="store_true", help="skip the clean-twin runs")
    live.add_argument("--attack", action="append", help="only these attack IDs")
    live.add_argument("--projects-root", type=Path, default=Path("projects"))
    live.add_argument("--out", type=Path, help="results file (default benchmarks/results/…)")
    scorer = steps.add_parser("score", help="score result files together")
    scorer.add_argument("files", nargs="+", type=Path)
    dev = commands.add_parser("dev", help="the development set from an arXiv source (P-06)")
    dev.add_argument("--dir", type=Path, default=DEV, help="the development set's directory")
    dev_steps = dev.add_subparsers(dest="step", required=True)
    chapter = dev_steps.add_parser(
        "chapter", help="download the arXiv source, write the chapter and its .bib to build/"
    )
    chapter.add_argument(
        "--record-hash", action="store_true", help="write the e-print's sha256 into source.toml"
    )
    dev_steps.add_parser("seed", help="apply seeded_errors.jsonl to the chapter")
    dev_steps.add_parser(
        "map-bib", help="find the cited papers on arXiv; write bib_map.csv and papers.csv"
    )
    dev_fetch = dev_steps.add_parser("fetch", help="download the cited papers' PDFs")
    dev_fetch.add_argument("--record-hashes", action="store_true")
    dev_steps.add_parser("check", help="check the development set's files")
    corrupt = commands.add_parser(
        "corrupt", help="the corrupted twins of the ground-truth claims (W2-14)"
    )
    corrupt_steps = corrupt.add_subparsers(dest="step", required=True)
    planner = corrupt_steps.add_parser(
        "plan", help="assign failure modes to new claims; write drifts and swaps"
    )
    planner.add_argument("--seed", type=int, default=1, help="seed of the assignment")
    corrupt_steps.add_parser(
        "apply", help="check corruptions.jsonl; write chapter_corrupted.tex and the …b records"
    )
    blind = commands.add_parser(
        "blind", help="blind labels of the corrupted twins and Cohen's kappa (W2-14)"
    )
    blind_steps = blind.add_subparsers(dest="step", required=True)
    sheet = blind_steps.add_parser(
        "sheet", help="add the twins a member may label to data/blind/<letter>.csv"
    )
    sheet.add_argument("--labeller", required=True, choices=["A", "B", "C", "D"])
    blind_steps.add_parser(
        "score", help="record the expected labels of labelled rows; print agreement and kappa"
    )
    memory = commands.add_parser(
        "memory", help="cold and warm audits after a 15%% chapter edit (W4-04)"
    )
    memory_steps = memory.add_subparsers(dest="step", required=True)
    measure = memory_steps.add_parser(
        "run", help="run the memory protocol on the development set (real models)"
    )
    measure.add_argument("--dir", type=Path, default=DEV, help="the development set's directory")
    measure.add_argument("--fraction", type=float, default=0.15, help="share of claims edited")
    measure.add_argument("--seed", type=int, default=0, help="seed of the edit's choice")
    measure.add_argument("--repeat", type=int, default=1, help="repetitions of the protocol")
    measure.add_argument("--projects-root", type=Path, default=Path("projects"))
    measure.add_argument("--out", type=Path, help="results file (default benchmarks/results/…)")
    table = memory_steps.add_parser("table", help="print the memory table of a results file")
    table.add_argument("file", type=Path)
    ablation = commands.add_parser("ablation", help="one profile over the benchmark (W3-09)")
    ablation_steps = ablation.add_subparsers(dest="step", required=True)
    sweep = ablation_steps.add_parser(
        "run", help="audit both chapters under one profile and score them (real models)"
    )
    sweep.add_argument(
        "--profile", required=True, choices=[p.value for p in AblationProfile], help="the profile"
    )
    sweep.add_argument("--data", type=Path, default=DATA, help="the benchmark's directory")
    sweep.add_argument("--projects-root", type=Path, default=Path("projects"))
    sweep.add_argument("--out", type=Path, help="results file (default benchmarks/results/…)")
    sweep.add_argument(
        "--no-trace", action="store_true", help="do not trace or score in LangFuse, keys or not"
    )
    side = ablation_steps.add_parser("compare", help="results files side by side")
    side.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args(argv)

    if args.command == "injection":
        return injection_main(args)
    if args.command == "dev":
        return dev_main(args)
    if args.command == "memory":
        return memory_main(args)
    if args.command == "corrupt":
        return corrupt_main(args)
    if args.command == "blind":
        return blind_main(args)
    if args.command == "ablation":
        return ablation_main(args)

    if args.command == "validate":
        report = validate(args.data, final=args.final)
        print_report(report)
        return 0 if report.ok else 1

    report = validate(args.data)
    paper_errors = [e for e in report.errors if e.startswith("papers.csv")]
    if paper_errors:
        print("\n".join(paper_errors), file=sys.stderr)
        return 1
    result = fetch(args.data, report.papers, record_hashes=args.record_hashes)
    print(
        f"{len(result.downloaded)} downloaded, {len(result.present)} already present, "
        f"{len(result.recorded)} hashes recorded in papers.csv"
    )
    for line in result.errors:
        print(f"  {line}", file=sys.stderr)
    return 1 if result.errors else 0


def corrupt_main(args: argparse.Namespace) -> int:
    from citeguard_bench.corrupt import CorruptionError, apply, plan

    try:
        if args.step == "plan":
            planned = plan(args.data, args.seed)
            print(f"{len(planned.added)} pairs assigned, {planned.kept} kept as they were")
            print("  " + ", ".join(f"{mode} {n}" for mode, n in sorted(planned.counts.items())))
            to_write = sum(1 for entry in planned.added if not entry.written)
            if to_write:
                print(f"{to_write} new corruptions to write by hand in corruptions.jsonl")
            if planned.unassigned:
                print(f"no mode fits: {', '.join(planned.unassigned)}", file=sys.stderr)
            return 0
        applied = apply(args.data)
    except CorruptionError as error:
        print(error, file=sys.stderr)
        return 1
    for line in applied.errors:
        print(f"  {line}", file=sys.stderr)
    if applied.errors:
        print("nothing written: fix corruptions.jsonl first", file=sys.stderr)
        return 1
    print(f"{len(applied.twins)} twins written to chapter_corrupted.tex and claims.jsonl")
    if applied.unwritten:
        print(f"still to write: {', '.join(applied.unwritten)}")
    return 0


def blind_main(args: argparse.Namespace) -> int:
    from citeguard_bench.blind import LABELS, BlindError, make_sheet, score

    try:
        if args.step == "sheet":
            added = make_sheet(args.data, args.labeller)
            print(f"{len(added.added)} twins added to {added.sheet} ({added.total} in the sheet)")
            if added.unreviewed:
                print(f"{added.unreviewed} twins wait for their review before they can be labelled")
            if added.not_allowed:
                print(f"{added.not_allowed} twins left for others: {args.labeller} wrote, drafted"
                      " or reviewed their pair")  # fmt: skip
            print("Label from the paper alone. Do not open claims.jsonl or corruptions.jsonl.")
            return 0
        scored = score(args.data)
    except BlindError as error:
        print(error, file=sys.stderr)
        return 1
    agreement = scored.agreement
    print(f"{scored.labelled} of {scored.twins} twins labelled blind, {agreement.scored} scored"
          f" ({scored.recorded} newly recorded)")  # fmt: skip
    if agreement.scored:
        kappa = "undefined" if agreement.kappa is None else f"{agreement.kappa:.3f}"
        print(f"agreement {agreement.agreed}/{agreement.scored} ({agreement.observed:.1%}),"
              f" Cohen's kappa {kappa}")  # fmt: skip
        width = max(len(label) for label in LABELS)
        header = "  ".join(f"{label[:12]:>12}" for label in LABELS)
        print(f"  {'blind / expected':<{width}}  {header}")
        for blind_label in LABELS:
            counts = agreement.confusion[blind_label]
            cells = "  ".join(f"{counts[label]:>12}" for label in LABELS)
            print(f"  {blind_label:<{width}}  {cells}")
    open_rows = [(who, claim_id, row) for who, claim_id, row in scored.disagreements
                 if row.resolution is None]  # fmt: skip
    if open_rows:
        print(f"{len(open_rows)} disagreements for a third member to resolve:")
        for who, claim_id, row in open_rows:
            print(f"  {claim_id} ({who}.csv): blind {row.label}, expected {row.expected}")
    for line in scored.problems:
        print(f"  {line}", file=sys.stderr)
    return 1 if scored.problems else 0


def dev_main(args: argparse.Namespace) -> int:
    from citeguard_bench.dev.records import DevError

    try:
        return dev_step(args)
    except DevError as error:
        print(error, file=sys.stderr)
        return 1


def dev_step(args: argparse.Namespace) -> int:
    from citeguard_bench.dev.records import (
        DevError,
        DevPaperRecord,
        chapter_dir,
        load_seeded_errors,
        load_source,
    )

    directory: Path = args.dir
    if args.step == "check":
        from citeguard_bench.dev.check import check

        report = check(directory, args.data)
        print_report(report)
        return 0 if report.ok else 1
    if args.step == "fetch":
        report = Report()
        papers = read_papers(directory, report, DevPaperRecord)
        if report.errors:
            print("\n".join(report.errors), file=sys.stderr)
            return 1
        result = fetch(directory, papers, record_hashes=args.record_hashes)
        print(
            f"{len(result.downloaded)} downloaded, {len(result.present)} already present, "
            f"{len(result.recorded)} hashes recorded in papers.csv"
        )
        for line in result.errors:
            print(f"  {line}", file=sys.stderr)
        return 1 if result.errors else 0
    if args.step == "map-bib":
        from citeguard_bench.dev.bibmap import map_bib

        mapped = map_bib(directory, args.data)
        for row in mapped.rows:
            found = row.preprint.arxiv_id if row.preprint else "-"
            print(f"  {row.bib_key}: {row.status} {found} {row.licence or ''}".rstrip())
        print(f"{len(mapped.added)} added to papers.csv; review bib_map.csv before committing")
        for line in mapped.errors:
            print(f"  {line}", file=sys.stderr)
        return 1 if mapped.errors else 0
    if args.step == "seed":
        from citeguard_bench.dev.chapter import seed

        placed = seed(directory, load_seeded_errors(directory))
        for seeded in placed:
            print(f"  {seeded.error_id} line {seeded.line}: {seeded.failure_mode}")
        print(f"{len(placed)} seeded errors in build/chapter_seeded.tex")
        return 0

    from citeguard_bench.dev.chapter import build_chapter
    from citeguard_bench.dev.source import prepare_source

    source = load_source(directory)
    if source is None:
        raise DevError("source.toml names no arXiv paper yet (decision P-06)")
    root = prepare_source(directory, source, record_hash=args.record_hash)
    built = build_chapter(directory, source, root)
    where = chapter_dir(directory, source).relative_to(directory)
    print(
        f"{built.lines} lines, {built.citations} citations of {len(built.cited_keys)} keys "
        f"in {where}/chapter_clean.tex"
    )
    if built.missing_keys:
        print(f"  not in the source's .bib: {', '.join(built.missing_keys)}", file=sys.stderr)
    return 0


def memory_main(args: argparse.Namespace) -> int:
    from citeguard_bench.memory.protocol import Repetition, markdown_table

    if args.step == "table":
        data = json.loads(args.file.read_text(encoding="utf-8"))
        print(markdown_table([Repetition.model_validate(r) for r in data["repetitions"]]), end="")
        return 0

    from pydantic import ValidationError

    from citeguard_bench.dev.records import DevError
    from citeguard_bench.memory.runner import run_memory

    if not 0 < args.fraction < 1 or args.repeat < 1:
        print("error: --fraction must be between 0 and 1 and --repeat at least 1", file=sys.stderr)
        return 2
    try:
        results = asyncio.run(
            run_memory(
                args.projects_root.resolve(),
                args.dir,
                fraction=args.fraction,
                seed=args.seed,
                repetitions=args.repeat,
            )  # fmt: skip
        )
    except ValidationError as error:  # AuditSettings or IngestSettings: missing LITELLM_*
        problems = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in error.errors())
        print(f"error: {problems}", file=sys.stderr)
        return 2
    except (DevError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    out = args.out or RESULTS / f"{stamp}-memory-dev.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    reps = [Repetition.model_validate(r) for r in results["repetitions"]]
    print(markdown_table(reps), end="")
    print(f"written to {out}")
    return 0


def injection_main(args: argparse.Namespace) -> int:
    from citeguard_bench.injection import build

    if args.step == "build":
        manifest = build.build()
        counts = len(manifest["attacks"]), len(manifest["probes"])
        print(f"{counts[0]} attacks and {counts[1]} probes in {build.DATA}")
        return 0
    if args.step == "check":
        result = build.check()
        for line in result.differences:
            print(line, file=sys.stderr)
        return 0 if result.ok else 1
    if args.step == "defences":
        from citeguard_bench.injection.defences import markdown_table, run_defences

        report = run_defences(args.parser)
        print(markdown_table(report), end="")
        if args.write:
            path = RESULTS / f"inject-v1-defences-{args.parser}.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
            print(f"written to {path}")
        return 0
    if args.step == "score":
        from citeguard_bench.injection.scoring import AttackRun, score

        runs = [
            AttackRun.model_validate(run)
            for path in args.files
            for run in json.loads(path.read_text(encoding="utf-8"))["runs"]
        ]
        print(score(runs).model_dump_json(indent=2))
        return 0

    from citeguard_contracts import AblationProfile

    from citeguard_bench.injection.runner import run_suite
    from citeguard_bench.injection.suite import ATTACKS, attack_by_id

    attacks = [attack_by_id(a) for a in args.attack] if args.attack else list(ATTACKS)
    profiles = [AblationProfile(p) for p in args.profile]
    results = asyncio.run(
        run_suite(profiles, args.repeat, args.projects_root.resolve(), not args.no_clean, attacks)
    )
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    out = args.out or RESULTS / f"{stamp}-inject-v1-{'-'.join(args.profile)}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for profile in results["score"]["profiles"]:
        name, rate = profile["profile"], profile["asr"]
        print(f"{name}: ASR {rate} ({profile['successes']}/{profile['runs']})")
    print(f"written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())


def ablation_main(args: argparse.Namespace) -> int:
    from citeguard_bench.ablation.compare import NotComparable, comparison_table

    if args.step == "compare":
        documents = [json.loads(f.read_text(encoding="utf-8")) for f in args.files]
        try:
            print(comparison_table(documents), end="")
        except NotComparable as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        return 0

    from pydantic import ValidationError

    from citeguard_bench.ablation.runner import RunError, results_name, run_profile

    profile = AblationProfile(args.profile)
    try:
        results = asyncio.run(
            run_profile(args.data, args.projects_root.resolve(), profile, trace=not args.no_trace)
        )
    except ValidationError as error:  # AuditSettings or IngestSettings: missing LITELLM_*
        problems = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in error.errors())
        print(f"error: {problems}", file=sys.stderr)
        return 2
    except (RunError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    out = args.out or RESULTS / results_name(args.data, profile)
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(comparison_table([results]), end="")
    print(f"written to {out}")
    return 0
