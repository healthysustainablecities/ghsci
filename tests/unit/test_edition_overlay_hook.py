"""The edition overlay hook (ADR 0007 P0 seam 7).

`build_app` loads an edition's overlay before resolving `storage.backend` and
`queue.backend`, because registration must precede selection. These pin the
guards, which matter more than the happy path: every one of them exists to stop a
hosted edition booting into single-user, unscoped behaviour without saying so.
"""

from __future__ import annotations

import sys
import types

import pytest

from ghsci.api import build_app, create_app_from_deployment
from ghsci.api.app import _load_edition_overlay

pytestmark = pytest.mark.unit


def test_the_community_edition_imports_nothing() -> None:
    """The default install must not probe for packages it will never have."""
    before = set(sys.modules)
    _load_edition_overlay("community")
    assert {m for m in set(sys.modules) - before if m.startswith("ghsci_")} == set()


def test_the_deployed_entry_point_still_reaches_the_hook() -> None:
    """`deploy/systemd/ghsci-api.service` runs
    `uvicorn ghsci.api:create_app_from_deployment --factory`. If that name stopped
    being the function carrying the hook, production would run an edition-less
    code path and nothing would say so."""
    assert create_app_from_deployment is build_app


def test_an_overlay_registers_before_the_app_is_built() -> None:
    module = types.ModuleType("ghsci_testedition")
    called: list[bool] = []
    module.register_edition = lambda: called.append(True)  # type: ignore[attr-defined]
    sys.modules["ghsci_testedition"] = module
    try:
        _load_edition_overlay("testedition")
    finally:
        del sys.modules["ghsci_testedition"]
    assert called == [True]


def test_a_missing_overlay_refuses_to_boot() -> None:
    """Continuing would silently fall back to community behaviour — for a hosted
    edition, serving unscoped data from a single-user code path."""
    with pytest.raises(ValueError) as excinfo:
        _load_edition_overlay("absent")
    assert "ghsci_absent" in str(excinfo.value)


def test_an_overlay_without_the_entry_function_refuses_to_boot() -> None:
    module = types.ModuleType("ghsci_hollow")
    sys.modules["ghsci_hollow"] = module
    try:
        with pytest.raises(ValueError, match="register_edition"):
            _load_edition_overlay("hollow")
    finally:
        del sys.modules["ghsci_hollow"]


@pytest.mark.parametrize(
    "edition", ["os", "../evil", "ghsci.api", "Cloud", "", "a-b", "x/y"]
)
def test_an_edition_name_cannot_be_used_to_import_something_else(edition: str) -> None:
    """Importing a module named by configuration is code execution chosen by
    configuration. The name is validated and prefixed rather than used as a module
    path, so editing an environment variable cannot import an arbitrary installed
    module — `os` here would otherwise be a plain `import os`."""
    with pytest.raises(ValueError):
        _load_edition_overlay(edition)
