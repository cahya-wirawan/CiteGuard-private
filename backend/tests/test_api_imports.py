"""The API image has no `graph` extra (TDD §11.2): the API must import without
LightRAG and what it brings (numpy, pandas, tiktoken)."""

import subprocess
import sys
import textwrap

BLOCKED = ("lightrag", "numpy", "pandas", "tiktoken", "docling", "pdfplumber", "torch")


def test_the_api_imports_without_the_graph_and_ingest_extras() -> None:
    script = textwrap.dedent(
        f"""
        import importlib.abc
        import sys

        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in {BLOCKED!r}:
                    raise ModuleNotFoundError(f"No module named {{name!r}}")
                return None

        sys.meta_path.insert(0, Block())
        import app.main  # noqa: F401
        import app.workers.audit_worker  # noqa: F401
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120, check=False
    )
    assert result.returncode == 0, result.stderr[-2000:]
