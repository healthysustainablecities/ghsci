"""``StorageManager`` resolves a backend name through a registry (ADR 0007).

The seam that matters: another edition registers its adapter under a new name and
becomes selectable, without this package naming that adapter. These tests pin the
registry's behaviour rather than the fact that DuckDB happens to be in it.
"""

from __future__ import annotations

from typing import Any

import pytest

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage import manager as manager_module
from ghsci.storage.manager import StorageManager, register_backend, registered_backends

# `make test-unit` selects on `-m unit`; without this the file is collected by a
# bare pytest run and silently skipped by the gate.
pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Registration mutates process-global state; give each test its own copy."""
    monkeypatch.setattr(
        manager_module, "_BACKEND_FACTORIES", dict(manager_module._BACKEND_FACTORIES)
    )


def test_duckdb_is_registered_by_default() -> None:
    """The community edition selects nothing and still gets a backend."""
    assert "duckdb" in registered_backends()
    assert StorageManager().backend_kind == "duckdb"


def test_a_registered_adapter_becomes_selectable_without_this_package_naming_it() -> (
    None
):
    """THE seam. An edition registers an adapter under its own name and
    ``storage.backend`` selects it — no import of that adapter from here, no
    ``Literal`` listing it, no branch on its name."""
    built: list[DeploymentConfig] = []

    def _fake_factory(deployment: DeploymentConfig) -> Any:
        built.append(deployment)
        return object()

    register_backend("elsewhere", _fake_factory)
    deployment = DeploymentConfig.model_validate({"storage": {"backend": "elsewhere"}})

    backend = StorageManager(deployment=deployment).open_global_backend()

    assert built == [deployment]
    assert backend is not None


def test_the_handle_is_a_process_singleton() -> None:
    """The factory runs once; every later call returns the same handle."""
    calls: list[int] = []

    def _counting_factory(_deployment: DeploymentConfig) -> Any:
        calls.append(1)
        return object()

    register_backend("counted", _counting_factory)
    mgr = StorageManager(
        deployment=DeploymentConfig.model_validate({"storage": {"backend": "counted"}})
    )

    assert mgr.open_global_backend() is mgr.open_global_backend()
    assert len(calls) == 1


def test_an_unknown_backend_names_what_is_registered() -> None:
    """A typo in config, or an edition whose overlay failed to load, must say which
    names exist — the failure is otherwise indistinguishable between the two."""
    deployment = DeploymentConfig.model_validate({"storage": {"backend": "postgis"}})

    with pytest.raises(ValueError) as excinfo:
        StorageManager(deployment=deployment).open_global_backend()

    message = str(excinfo.value)
    assert "postgis" in message
    assert "duckdb" in message


def test_registering_a_duplicate_name_is_refused() -> None:
    """Two adapters under one key would make the live database depend on import
    order, and would fail silently."""
    with pytest.raises(ValueError, match="already registered"):
        register_backend("duckdb", lambda _deployment: object())  # type: ignore[arg-type,return-value]
