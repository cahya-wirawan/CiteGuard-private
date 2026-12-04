"""What every live run records about the code it ran (EVALUATION.md, "Recorded
with every run"): the git commit, `VERSION` and a hash of each agent prompt."""

import hashlib
import subprocess
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[2]
PROMPTS: Final = ROOT / "backend" / "app" / "agents" / "prompts"


def git_commit() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def version() -> str:
    return (ROOT / "VERSION").read_text().split()[0]


def prompt_hashes() -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(PROMPTS.glob("*.md"))
    }
