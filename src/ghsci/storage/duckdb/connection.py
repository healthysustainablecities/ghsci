"""DuckDB connection lifecycle.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md`` "DuckDB
requirements (v1)": every freshly-opened DuckDB connection must:

* ``INSTALL spatial; LOAD spatial;`` — the spatial extension is
  mandatory for ``GEOMETRY`` columns and R-tree indexes.
* Apply ``PRAGMA threads`` and ``PRAGMA memory_limit`` from
  ``DeploymentConfig.executor`` so DuckDB's internal parallelism
  and per-query memory use match the deployment's executor budget.

The functions here are the *only* place that touches
``duckdb.connect``; backends + adapters consume the resulting
connection.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.errors import DbLockedError

__all__ = ["database_has_lock_conflict", "open_connection", "open_in_memory"]


def database_has_lock_conflict(path: Path) -> bool:
    """Return whether another process holds a conflicting DuckDB lock.

    This deliberately performs only a raw open/close probe: maintenance tooling uses it
    before deleting storage and must not create directories, install extensions, apply
    migrations, or otherwise mutate the database it is checking. Non-lock I/O errors
    are not reported as lock conflicts; the subsequent validated reset operation will
    surface any filesystem failure explicitly.
    """
    if not path.exists():
        return False
    try:
        duckdb.connect(str(path)).close()
    except duckdb.IOException as exc:
        return "lock" in str(exc).lower()
    return False


def _apply_pragmas(
    con: duckdb.DuckDBPyConnection, *, deployment: DeploymentConfig
) -> None:
    """Apply pragma defaults from ``DeploymentConfig.executor``."""

    threads = max(1, deployment.executor.cpu_workers)
    con.execute(f"PRAGMA threads = {threads}")
    # 4 GB default per the architecture doc; could be made configurable
    # if/when DeploymentConfig grows a `memory_limit_mb` knob.
    con.execute("PRAGMA memory_limit = '4GB'")
    # GEOMETRY shredding OFF (-1). Applied unconditionally: this function is the
    # single funnel for every connection GHSCI opens (global, cached project, and
    # the apply worker's standalone open), and it is a no-op on the global DB,
    # which declares no GEOMETRY columns. Scope is GLOBAL = per DuckDB instance,
    # so this one SET covers every per-thread cursor derived from `con`.
    #
    # Belt-and-braces, not the load-bearing fix: shredding is only WRITTEN when
    # `storage_compatibility_version` is v1.5.0+, and DuckDB defaults to v0.10.2,
    # which nothing here raises. This keeps shredding off if that ever changes.
    con.execute(
        "SET geometry_minimum_shredding_size = "
        f"{int(deployment.storage.geometry_shredding_min_rows)}"
    )


def _load_spatial(con: duckdb.DuckDBPyConnection) -> None:
    """Install + load the spatial extension on every fresh connection."""
    con.execute("INSTALL spatial;")
    con.execute("LOAD spatial;")


def open_connection(
    path: Path,
    *,
    deployment: DeploymentConfig,
    read_only: bool = False,
) -> duckdb.DuckDBPyConnection:
    """Open the DuckDB file at ``path`` and prepare it.

    Creates parent directories if missing. The deployment config
    drives pragma defaults; the spatial extension is loaded
    unconditionally because every per-project DB stores GEOMETRY.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        con = duckdb.connect(str(path), read_only=read_only)
    except duckdb.IOException as exc:
        # A conflicting single-writer lock (another — or an orphaned — process
        # holds the DB). Surface as a typed, retryable 409 instead of a raw 500;
        # the startup reaper clears orphans, so this is normally a sub-second
        # transient. Re-raise any other IOException unchanged.
        if "lock" in str(exc).lower():
            raise DbLockedError(
                f"project database at {path} is locked by another process "
                "(an apply is in progress or just finished); retry shortly.",
                context={"path": str(path)},
            ) from exc
        raise
    _load_spatial(con)
    _apply_pragmas(con, deployment=deployment)
    return con


def open_in_memory(*, deployment: DeploymentConfig) -> duckdb.DuckDBPyConnection:
    """Open an ephemeral in-memory DuckDB (used by tests + the migration runner)."""
    con = duckdb.connect(":memory:")
    _load_spatial(con)
    _apply_pragmas(con, deployment=deployment)
    return con
