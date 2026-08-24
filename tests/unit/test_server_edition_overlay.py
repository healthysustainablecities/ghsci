"""The server edition overlay loads for real (ADR 0007 P0 seam 7; ADR 0008).

`test_edition_overlay_hook.py` exercises the hook against `sys.modules` stubs.
This one uses the actual installed package, so a packaging mistake — the overlay
not shipped, or not importable under its conventional name — fails here rather
than at a deployment's first boot.
"""

from __future__ import annotations

import pytest

from ghsci.api.app import _load_edition_overlay
from ghsci.settings.deployment import DeploymentConfig

pytestmark = pytest.mark.unit


def test_the_server_edition_loads_from_the_installed_package() -> None:
    """`GHSCI_EDITION=server` must find `ghsci_server.register_edition`."""
    _load_edition_overlay("server")  # raises if missing, or if the entry is absent


def test_the_overlay_registers_nothing_yet_and_that_is_deliberate() -> None:
    """The property to preserve, not an omission to fix later: an overlay must
    never change behaviour it has not explicitly registered, or the editions drift
    by accident rather than by decision (ADR 0007, invariant 1).

    Concretely — selecting this edition today must still resolve the community
    adapters, because nothing has replaced them.
    """
    from ghsci.api.run_launcher import registered_run_launchers
    from ghsci.storage.manager import registered_backends

    _load_edition_overlay("server")

    assert registered_backends() == ("duckdb",)
    assert registered_run_launchers() == ("local",)


def test_the_edition_is_selectable_by_configuration() -> None:
    deployment = DeploymentConfig.model_validate({"edition": "server"})
    assert deployment.edition == "server"
