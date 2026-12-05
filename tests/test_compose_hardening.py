"""The container and network hardening of TDD §10.1, read from docker-compose.yml
and the Dockerfiles (W4-08; docs/THREAT_MODEL.md, "Hardening check").

The Compose workflow checks the same on the running stack: no process runs as
root, the MCP servers publish no port, and the services refuse to start with
ENVIRONMENT=production while a development credential is in use.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from citeguard_contracts.deployment import DEV_SECRETS

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_TEXT = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
SERVICES: dict[str, dict[str, Any]] = yaml.safe_load(COMPOSE_TEXT)["services"]

MCP_SERVERS = ("latex-mcp", "corpus-rag-mcp", "academic-search-mcp")
# Services built from this repository; all but the static frontend run CiteGuard code.
OWN = sorted(name for name, service in SERVICES.items() if "build" in service)
RUNS_OUR_CODE = [name for name in OWN if name != "frontend"]
# Third-party images whose entrypoint starts as root only to hand over to their
# own user, so that no process stays root (checked on the running stack).
DROPS_PRIVILEGES = {"postgres", "rabbitmq"}
# A base image that already ends with a non-root USER.
UNPRIVILEGED_BASES = ("nginxinc/nginx-unprivileged:",)
SECRET_NAME = re.compile(r"PASSWORD|PASS$|TOKEN|SECRET")


def dockerfile(service: dict[str, Any]) -> Path:
    build: dict[str, str] = service["build"]
    return ROOT / build.get("context", ".") / build["dockerfile"]


def final_stage(path: Path) -> list[str]:
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    starts = [i for i, line in enumerate(lines) if line.upper().startswith("FROM ")]
    return lines[starts[-1] :]


def test_the_services_are_where_the_checks_expect_them() -> None:
    assert set(MCP_SERVERS) <= set(OWN)
    assert {"backend-api", "adk-worker", "ingest-worker", "migrate", "frontend"} <= set(OWN)


@pytest.mark.parametrize("name", OWN)
def test_own_images_run_as_a_non_root_user(name: str) -> None:
    stage = final_stage(dockerfile(SERVICES[name]))
    users = [line.split(None, 1)[1] for line in stage if line.upper().startswith("USER ")]
    if users:
        assert users[-1].split(":")[0] not in {"root", "0"}
    else:
        base = stage[0].split()[1]
        assert base.startswith(UNPRIVILEGED_BASES), f"{name}: the final stage sets no USER"
    assert "user" not in SERVICES[name], "the image's user must not be overridden"


@pytest.mark.parametrize("name", sorted(set(SERVICES) - set(OWN)))
def test_third_party_services_run_as_a_non_root_user(name: str) -> None:
    if name not in DROPS_PRIVILEGES:
        user = str(SERVICES[name].get("user", ""))
        assert user and user.split(":")[0] not in {"root", "0"}, f"{name} needs `user:`"


@pytest.mark.parametrize("name", MCP_SERVERS)
def test_mcp_servers_publish_no_port_and_stay_on_the_internal_network(name: str) -> None:
    service = SERVICES[name]
    assert "ports" not in service and "expose" not in service
    assert service["networks"] == ["internal"]
    assert "MCP_SERVICE_TOKEN" in service["environment"]


def test_published_ports_bind_to_loopback() -> None:
    published = [
        (name, port) for name, service in SERVICES.items() for port in service.get("ports", [])
    ]
    assert published
    for name, port in published:
        assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port} on every interface"


def test_only_the_api_and_the_frontend_face_the_browser() -> None:
    edge = {name for name, service in SERVICES.items() if "edge" in service.get("networks", [])}
    assert edge == {"backend-api", "frontend"}


def test_thesis_projects_and_stored_papers_are_mounted_read_only() -> None:
    stores = ("paper_storage:", "thesis_uploads:")
    mounts = [
        (name, volume)
        for name, service in SERVICES.items()
        for volume in service.get("volumes", [])
        if "PROJECTS_DIR" in volume or volume.startswith(stores)
    ]
    readers = {name for name, volume in mounts if "PROJECTS_DIR" in volume}
    assert readers == {"latex-mcp", "backend-api"}
    uploads = {name for name, volume in mounts if volume.startswith("thesis_uploads:")}
    assert uploads == {"latex-mcp", "backend-api"}
    for name, volume in mounts:
        # backend-api stores uploaded papers and chapters; every other mount is read-only.
        if not (name == "backend-api" and volume.startswith(stores)):
            assert volume.endswith(":ro"), f"{name} mounts {volume} writable"


def test_only_the_ingest_worker_holds_the_downloaded_papers() -> None:
    """It writes them (W4-01); the uploads' paper storage stays read-only for it."""
    mounts = {
        name: volume
        for name, service in SERVICES.items()
        for volume in service.get("volumes", [])
        if volume.startswith("paper_downloads:")
    }
    assert mounts == {"ingest-worker": "paper_downloads:/data/downloads"}
    assert "paper_storage:/data/papers:ro" in SERVICES["ingest-worker"]["volumes"]


@pytest.mark.parametrize("name", RUNS_OUR_CODE)
def test_every_service_running_our_code_knows_the_environment(name: str) -> None:
    assert SERVICES[name]["environment"]["ENVIRONMENT"] == "${ENVIRONMENT:-development}"


def test_every_secret_fallback_is_refused_in_production() -> None:
    fallbacks = {
        (name, default)
        for name, default in re.findall(r"\$\{([A-Z0-9_]+):-([^}]*)\}", COMPOSE_TEXT)
        if SECRET_NAME.search(name) and default
    }
    assert ("POSTGRES_PASSWORD", "citeguard_dev") in fallbacks
    for name, default in sorted(fallbacks):
        assert default in DEV_SECRETS, f"add the fallback of {name} to DEV_SECRETS"
