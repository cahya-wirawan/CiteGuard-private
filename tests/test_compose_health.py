"""Health checks that other services wait for are declared in docker-compose.yml.

A `HEALTHCHECK` in a Dockerfile is not enough: Podman builds images in the OCI
format, which drops it, and a service waiting on `service_healthy` then never
starts (adk-worker stayed `Created` under podman-compose).
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SERVICES: dict[str, dict[str, Any]] = yaml.safe_load(
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
)["services"]


def awaited_healthy() -> list[str]:
    names = set()
    for service in SERVICES.values():
        depends_on = service.get("depends_on", {})
        if isinstance(depends_on, dict):
            names |= {
                name
                for name, rule in depends_on.items()
                if (rule or {}).get("condition") == "service_healthy"
            }
    return sorted(names)


def test_some_service_waits_for_another_to_be_healthy() -> None:
    assert {"latex-mcp", "corpus-rag-mcp", "academic-search-mcp"} <= set(awaited_healthy())


@pytest.mark.parametrize("name", awaited_healthy())
def test_a_service_others_wait_for_declares_its_health_check(name: str) -> None:
    healthcheck = SERVICES[name].get("healthcheck")
    assert healthcheck and healthcheck.get("test"), (
        f"{name}: services wait for it to be healthy, so docker-compose.yml must declare "
        "its healthcheck (an image's HEALTHCHECK is dropped by Podman's OCI builds)"
    )
