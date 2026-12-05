"""Runs one ablation profile over the benchmark and writes its results file
(TDD §12, W3-09): the same as `python -m citeguard_bench ablation run`.

    uv run python benchmarks/run_eval.py --profile full
    uv run python benchmarks/run_eval.py --profile dense-only --out results.json

Calls the real models through LiteLLM and needs the stack's data services and
MCP servers; see benchmarks/README.md, "Ablation runs".
"""

import sys

from citeguard_bench.__main__ import main

if __name__ == "__main__":
    sys.exit(main(["ablation", "run", *sys.argv[1:]]))
