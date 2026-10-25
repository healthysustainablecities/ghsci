"""Tier 2 — the compose install publishes on this machine only (plan SEC-1).

The container listens on 0.0.0.0 because Docker forwards the published port to
the container's own interface, and every connection then arrives from Docker's
network rather than from 127.0.0.1. With sign-in off the API would refuse them
all, so ``compose.yaml`` sets ``GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS``
— which is safe only while the port is published on loopback. A bare
``"8000:8000"`` publishes on every interface and puts the factory reset on the
LAN; that pairing is what this pins.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_COMPOSE = Path(__file__).resolve().parents[2] / "compose.yaml"


def _service() -> dict[str, object]:
    service: dict[str, object] = yaml.safe_load(_COMPOSE.read_text())["services"][
        "ghsci"
    ]
    return service


def test_the_port_is_published_on_loopback_unless_an_address_is_chosen() -> None:
    ports = _service()["ports"]
    assert ports == ["${GHSCI_PUBLISH_ADDRESS:-127.0.0.1}:${GHSCI_PORT:-8000}:8000"]


def test_the_network_opt_in_rides_only_with_the_loopback_default() -> None:
    environment = _service()["environment"]
    assert isinstance(environment, dict)
    assert environment["GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS"] == "true"
    # And the install it applies to has no accounts to protect it otherwise.
    assert "GHSCI_AUTH__MODE" not in environment
