"""uv run python -m citeguard_bench validate [--final] [--data DIR]
uv run python -m citeguard_bench fetch [--record-hashes] [--data DIR]"""

import argparse
import sys
from pathlib import Path

from citeguard_bench.dataset import Report, validate
from citeguard_bench.fetch import fetch

DATA = Path(__file__).resolve().parents[1] / "data"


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
    args = parser.parse_args(argv)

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


if __name__ == "__main__":
    sys.exit(main())
