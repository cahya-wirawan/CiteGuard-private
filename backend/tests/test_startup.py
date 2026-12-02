"""Starting the real server process: `uvicorn app.main:app` (task W1-08).

The settings check runs when uvicorn imports the application, so an unsafe
configuration stops the process before it listens on a port.
"""

import os
import socket
import subprocess
import sys
import time

import httpx2
import pytest
from app.settings import Settings

UNREACHABLE_DB = "postgresql+asyncpg://citeguard:x@127.0.0.1:1/citeguard"
# Settings the child process must not inherit from the shell or CI runner.
API_ENVIRONMENT = {name.upper() for name in Settings.model_fields}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def uvicorn(port: int, **env: str) -> subprocess.Popen[str]:
    clean = {k: v for k, v in os.environ.items() if k not in API_ENVIRONMENT}
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env={**clean, "DATABASE_URL": UNREACHABLE_DB, **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_refuses_to_start_with_dev_login_in_production() -> None:
    port = free_port()
    process = uvicorn(port, ENVIRONMENT="production", AUTH_MODE="dev")
    try:
        output, _ = process.communicate(timeout=30)
    finally:
        process.kill()
    assert process.returncode != 0
    assert "CiteGuard API refuses to start" in output
    assert "AUTH_MODE=dev is refused when ENVIRONMENT=production" in output
    # It never listened.
    with pytest.raises(httpx2.ConnectError):
        httpx2.get(f"http://127.0.0.1:{port}/api/v1/health")


def test_starts_and_answers_with_the_development_defaults() -> None:
    port = free_port()
    process = uvicorn(port)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                response = httpx2.get(f"http://127.0.0.1:{port}/api/v1/health")
                break
            except httpx2.ConnectError:
                if process.poll() is not None or time.monotonic() > deadline:
                    output = process.stdout.read() if process.stdout else ""
                    pytest.fail(f"uvicorn did not start:\n{output}")
                time.sleep(0.2)
        assert response.status_code == 200
        assert response.json()["status"] == "ok"
    finally:
        process.terminate()
        process.wait(timeout=10)
