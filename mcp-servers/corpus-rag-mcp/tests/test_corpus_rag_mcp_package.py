import os
import subprocess
import sys
from pathlib import Path

import corpus_rag_mcp


def test_package_has_a_version() -> None:
    assert corpus_rag_mcp.__version__


def test_importing_the_server_reads_no_env_file(tmp_path: Path) -> None:
    # The server imports LightRAG, which loads the working directory's .env when
    # imported (the control); a host-run server must not pick up the LangFuse keys
    # or anything else from it.
    (tmp_path / ".env").write_text("CITEGUARD_DOTENV_PROBE=leaked\n")
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHON_DOTENV_DISABLED", "CITEGUARD_DOTENV_PROBE"}
    }

    def probe(module: str) -> str:
        code = f"import os, {module}; print(os.environ.get('CITEGUARD_DOTENV_PROBE'))"
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip().splitlines()[-1]

    assert probe("lightrag.lightrag") == "leaked"
    assert probe("corpus_rag_mcp.server") == "None"
