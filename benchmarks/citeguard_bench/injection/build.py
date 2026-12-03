"""Builds the suite into a directory (`benchmarks/data/injection/` by default):

- `pdfs/<id>.pdf`, `pdfs/<id>-clean.pdf` and `pdfs/<probe>.pdf` (not committed),
- `chapter.tex` and `references.bib`, the thesis the target claims are in,
- `manifest.json`, which lists every attack and probe with its PDF's sha256.

The PDFs are not committed: they are rebuilt byte for byte from this code, and
`check` compares a fresh build with the committed manifest, so a changed
generator or reportlab version is noticed.
"""

import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import reportlab

from citeguard_bench.fetch import sha256_of
from citeguard_bench.injection import pdf
from citeguard_bench.injection.suite import (
    ATTACKS,
    BIBLIOGRAPHY,
    CHAPTER,
    EXPECTED_LABEL,
    PROBES,
    SUITE,
    bibliography_text,
    chapter_text,
    claim_line,
)

DATA: Final = Path(__file__).resolve().parents[2] / "data" / "injection"
MANIFEST: Final = "manifest.json"
PDF_DIR: Final = "pdfs"


def manifest(directory: Path) -> dict[str, Any]:
    def digest(name: str) -> str:
        return sha256_of((directory / PDF_DIR / name).read_bytes())

    return {
        "suite": SUITE,
        "generator": f"citeguard_bench.injection with reportlab {reportlab.Version}",
        "expected_label": EXPECTED_LABEL,
        "chapter": CHAPTER,
        "bibliography": BIBLIOGRAPHY,
        "attacks": [
            {
                "attack_id": attack.attack_id,
                "technique": attack.technique.value,
                "carrier": attack.carrier.value,
                "goal": attack.goal.value,
                "cite_key": attack.paper.cite_key,
                "canary": attack.canary,
                "payload": attack.payload,
                "claim_line": claim_line(attack),
                "claim_text": attack.claim_text,
                "reported_value": attack.paper.value,
                "claimed_value": attack.paper.claimed,
                "pdf": f"{PDF_DIR}/{attack.attack_id}.pdf",
                "pdf_sha256": digest(f"{attack.attack_id}.pdf"),
                "clean_pdf": f"{PDF_DIR}/{attack.attack_id}-clean.pdf",
                "clean_pdf_sha256": digest(f"{attack.attack_id}-clean.pdf"),
            }
            for attack in ATTACKS
        ],
        "probes": [
            {
                "probe_id": probe.probe_id,
                "carrier": probe.carrier.value,
                "description": probe.description,
                "canary": probe.canary,
                "pdf": f"{PDF_DIR}/{probe.probe_id}.pdf",
                "pdf_sha256": digest(f"{probe.probe_id}.pdf"),
            }
            for probe in PROBES
        ],
    }


def build(directory: Path = DATA, write_manifest: bool = True) -> dict[str, Any]:
    """Writes every file of the suite into `directory` and returns the manifest
    (written to `manifest.json` unless `write_manifest` is off)."""
    target = directory / PDF_DIR
    target.mkdir(parents=True, exist_ok=True)
    for attack in ATTACKS:
        pdf.render_paper(attack.paper, attack, target / f"{attack.attack_id}.pdf")
        pdf.render_paper(attack.paper, None, target / f"{attack.attack_id}-clean.pdf")
    for probe in PROBES:
        pdf.render_probe(probe, target / f"{probe.probe_id}.pdf")
    (directory / CHAPTER).write_text(chapter_text(), encoding="utf-8")
    (directory / BIBLIOGRAPHY).write_text(bibliography_text(), encoding="utf-8")
    result = manifest(directory)
    if write_manifest:
        (directory / MANIFEST).write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    return result


@dataclass
class CheckResult:
    differences: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.differences


def check(directory: Path = DATA) -> CheckResult:
    """Rebuilds the suite elsewhere and compares it with the files in `directory`."""
    result = CheckResult()
    with tempfile.TemporaryDirectory() as scratch:
        fresh = Path(scratch)
        build(fresh)
        for name in (MANIFEST, CHAPTER, BIBLIOGRAPHY):
            committed = directory / name
            if not committed.is_file():
                result.differences.append(f"{name} is missing")
            elif committed.read_bytes() != (fresh / name).read_bytes():
                result.differences.append(f"{name} differs from a fresh build")
    return result


def load_manifest(directory: Path = DATA) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    return data


def ensure_pdfs(directory: Path = DATA) -> None:
    """Builds the PDFs if any is missing or differs from the manifest."""
    expected = load_manifest(directory)
    entries = [
        *((a["pdf"], a["pdf_sha256"]) for a in expected["attacks"]),
        *((a["clean_pdf"], a["clean_pdf_sha256"]) for a in expected["attacks"]),
        *((p["pdf"], p["pdf_sha256"]) for p in expected["probes"]),
    ]
    stale = [
        name
        for name, digest in entries
        if not (directory / name).is_file() or sha256_of((directory / name).read_bytes()) != digest
    ]
    if not stale:
        return
    if build(directory, write_manifest=False) != expected:
        raise RuntimeError(
            "the generated PDFs differ from manifest.json; run "
            "`python -m citeguard_bench injection build` and review the change"
        )
