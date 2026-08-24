"""Tier 3 canary — the repository-contract harness builds a real backend.

Real Tier 3 tests (per ``15_TESTING.md`` "Tier 3: Repository contract tests" and
``03_STORAGE_ABSTRACTION.md``) exercise every repository port's contract against the
DuckDB backend — the single v1 persistence implementation (see
``docs/adr/0001-eliminate-in-memory-storage-adapter.md``). This canary verifies the
shared backend fixture wires correctly and every per-project port is backed by a
real adapter, so port-specific contract files can drop in tests without plumbing.

Port↔Protocol *conformance* (the global/per-project port set is present and typed) is
enforced statically by ``mypy --strict`` at the ``StorageManager`` assignment site
via the ``GlobalBackend`` / ``ProjectBackend`` Protocols — which replaced the old
runtime, MemoryBackend-specific port-surface canaries that lived here.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.duckdb.backend import DuckdbProjectBackend
from ghsci.storage.ids import ProjectId
from tests._support.backends import open_backend


@pytest.fixture
def backend(backend_kind: str, tmp_path: Any) -> Iterator[Any]:
    """Ephemeral DuckDB backend for Tier 3 canary tests (ADR 0001)."""
    with open_backend(backend_kind, tmp_path) as b:
        yield b


@pytest.mark.contract
def test_contract_harness_provides_a_backend(backend: Any) -> None:
    """Trivial pass — proves the shared backend fixture works."""
    assert backend is not None


@pytest.mark.contract
def test_all_per_project_ports_real(backend: Any) -> None:
    """Every per-project port is backed by a real adapter (no stubs), and a couple
    actually run — catches a port left unwired on the backend handle."""
    project_backend = backend.open_project_backend(ProjectId(uuid4()))
    for port_name in DuckdbProjectBackend.port_names():
        port = getattr(project_backend, port_name)
        # dataset_preset is the shared registry-backed repo (Registry*); the rest
        # are Duckdb* adapters. Either way, a real implementation, not a stub.
        assert type(port).__name__.startswith(("Duckdb", "Registry")), (
            f"port {port_name!r} is not backed by a real adapter "
            f"(got {type(port).__name__})"
        )
    # Smoke-test a couple to prove they actually run.
    assert project_backend.indicator_catalog.list_active() == []
    assert project_backend.report_catalog.list_active() == []
