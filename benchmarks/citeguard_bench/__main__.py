"""uv run python -m citeguard_bench validate [--final] [--data DIR]
uv run python -m citeguard_bench fetch [--record-hashes] [--data DIR]
uv run python -m citeguard_bench injection build | check
uv run python -m citeguard_bench injection defences [--parser lines|docling] [--write]
uv run python -m citeguard_bench injection run --profile full --profile unsanitized
    [--repeat 3] [--no-clean] [--attack H1 ...] [--projects-root DIR] [--out FILE]
uv run python -m citeguard_bench injection score FILE [FILE ...]"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from citeguard_bench.dataset import Report, validate
from citeguard_bench.fetch import fetch

DATA = Path(__file__).resolve().parents[1] / "data"
RESULTS = Path(__file__).resolve().parents[1] / "results"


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
    args = parser.parse_args(argv)

    if args.command == "injection":
        return injection_main(args)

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
