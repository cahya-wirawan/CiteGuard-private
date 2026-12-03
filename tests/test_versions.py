"""Every Python package in the workspace reports the version in VERSION."""

from importlib.metadata import version
from pathlib import Path

import pytest
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = [
    "citeguard-backend",
    "citeguard-benchmarks",
    "citeguard-contracts",
    "latex-mcp",
    "corpus-rag-mcp",
    "academic-search-mcp",
    "citeguard-mcp-common",
]


@pytest.mark.parametrize("name", PACKAGES)
def test_package_version_matches_version_file(name: str) -> None:
    expected = Version((ROOT / "VERSION").read_text().strip())
    assert Version(version(name)) == expected
