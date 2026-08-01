"""Backend-parameterised control-plane fixtures.

ADR 0003 §6.3 requires the global repository contracts to run against both
backends before the control plane moves. This is the single place that knows
how to build either one, so a contract module says ``control_plane`` and gets
both without repeating the construction dance.

Scope note: only the *global* tier is parameterised. ``tests/_support/duckdb_backend``
stays exactly as it is and keeps serving the ~230 project-tier contract tests —
DuckDB remains the analytical plane and nothing about it is changing.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support.duckdb_backend import duckdb_backend

# The repositories every control-plane backend must provide at this milestone.
# ``run`` and ``task`` are deliberately absent: they are superseded by
# phase_runs / task_runs in 0002 and rejoin this list in P2.
CONTROL_PLANE_BACKENDS = ("duckdb", "sqlite")


class ControlPlane(Protocol):
    """Structural view of the global tier the contracts exercise."""

    project_config: Any
    incident: Any
    project_layers_manifest: Any


@contextmanager
def control_plane(backend: str, tmp_path: Path | Any) -> Iterator[ControlPlane]:
    """Yield a fresh control plane of the named backend, closed on exit."""

    if backend == "duckdb":
        with duckdb_backend(tmp_path) as duck:
            yield duck
        return
    if backend == "sqlite":
        plane = SqliteControlPlane(Path(tmp_path) / "global.sqlite")
        try:
            yield plane
        finally:
            plane.close()
        return
    raise ValueError(f"unknown control-plane backend {backend!r}")
