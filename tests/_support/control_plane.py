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

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import pytest

from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.transaction import atomic
from tests._support.backends import POSTGRES_DSN_ENV, _unique_schema
from tests._support.duckdb_backend import duckdb_backend

# The repositories every control-plane backend must provide at this milestone.
# ``run`` and ``task`` are deliberately absent: they are superseded by
# phase_runs / task_runs in 0002 and rejoin this list in P2.
CONTROL_PLANE_BACKENDS = ("duckdb", "sqlite", "postgres")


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
    if backend == "postgres":
        # The server edition's global tier (ADR 0007/0008). Gated on a DSN for
        # the same reason CONTRACT_BACKENDS is: a contributor without a PostGIS
        # server still gets a meaningful run, and a skip is visible in the
        # summary where a silently-absent parameter is not.
        dsn = os.environ.get(POSTGRES_DSN_ENV)
        if not dsn:
            pytest.skip(
                f"{POSTGRES_DSN_ENV} is not set, so the Postgres control-plane "
                "leg cannot run"
            )
        from ghsci_server.storage_postgres import PostgresBackend

        handle = PostgresBackend(dsn=dsn, schema=_unique_schema(tmp_path))
        try:
            yield handle
        finally:
            handle.drop_schemas()
            handle.close()
        return
    raise ValueError(f"unknown control-plane backend {backend!r}")


def register_project(catalog_path: Path, project_id: Any) -> None:
    """The control-plane row a project's source pins refer to
    (``cache_project_sources.project_id``). A real run's catalog is the control
    plane, which holds it; a test that binds a bare cache catalog adds it here."""
    plane = SqliteControlPlane(catalog_path)
    try:
        with atomic(plane._con):  # noqa: SLF001 - a bare control-plane project row
            plane._con.execute(  # noqa: SLF001
                "INSERT INTO projects (id, codename, name, created_at) "
                "VALUES (?,?,?,?)",
                (
                    str(project_id),
                    str(project_id)[:8],
                    "P",
                    to_timestamp_text(datetime.now(UTC)),
                ),
            )
    finally:
        plane.close()
