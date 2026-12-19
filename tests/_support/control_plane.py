"""Fixtures for the global tier's repositories.

``control_plane`` builds the SQLite control plane, the only project store.
``CONTROL_PLANE_BACKENDS`` lists the backends that still hold a global-tier
repository of their own (the layers manifest), so its contract runs on each.
The project tier keeps ``tests/_support/duckdb_backend``.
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

# Every backend that implements ``ProjectLayersManifestRepository``.
CONTROL_PLANE_BACKENDS = ("duckdb", "sqlite", "postgres")


class ControlPlane(Protocol):
    """Structural view of the global tier the contracts exercise."""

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
            try:
                handle.drop_schemas()
            finally:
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


def seed_project(repo: Any, project_id: Any, config: Any) -> Any:
    """Save ``config`` as the project's draft, creating the project if absent,
    the way a test needs a project to exist before it snapshots or applies.

    A codename another project holds is not reused: a new project gets a free
    one (``x_2``) and an existing one keeps its own, with the draft in step."""
    return repo.save_draft(
        project_id,
        name=config.name,
        codename=config.codename,
        config=config.model_dump(mode="json", by_alias=True),
        create_if_absent=True,
    )
