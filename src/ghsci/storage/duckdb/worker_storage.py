"""Standalone per-project DuckDB backend for the apply worker subprocess.

During an apply the worker owns the project DB exclusively and must NOT open the
global DB (the API process is its sole writer; DuckDB allows one read-write
process per file). ``DuckdbBackend.__init__`` unconditionally opens the global
file, so the worker uses this helper to open *only* the project connection —
same migrations + ``ThreadSafeConnection`` wrapper + project-scope orphan
reconciliation as the cached path, but with no global handle and no cache.
"""

from __future__ import annotations

from typing import cast

import duckdb

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb.backend import (
    _PROJECT_MIGRATIONS,
    DuckdbProjectBackend,
    _resolve_project_path,
)
from ghsci.storage.duckdb.connection import open_connection
from ghsci.storage.duckdb.migrations import MigrationRunner
from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection
from ghsci.storage.ids import ProjectId


def open_project_backend_standalone(
    deployment: DeploymentConfig, project_id: ProjectId
) -> DuckdbProjectBackend:
    """Open just the project DB at the deployment's resolved path, RW.

    Mirrors ``DuckdbBackend._open_project_backend_locked`` (migrations +
    per-thread-cursor wrapper + reconciliation) without touching the global DB.
    """
    path = _resolve_project_path(deployment, project_id)
    raw = open_connection(path, deployment=deployment)
    MigrationRunner(raw).apply_directory(_PROJECT_MIGRATIONS)
    con = cast("duckdb.DuckDBPyConnection", ThreadSafeConnection(raw))
    backend = DuckdbProjectBackend(project_id, con)
    if deployment.executor.reconcile_orphaned_at_startup:
        backend.ingestion_run.reconcile_orphaned()
        backend.indicator_result.reconcile_orphaned()
    return backend


__all__ = ["open_project_backend_standalone"]
