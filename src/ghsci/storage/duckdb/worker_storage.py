"""Standalone per-project DuckDB backend for the apply worker subprocess.

During an apply the worker owns the project DB exclusively and must NOT open the
global DB (the API process is its sole writer; DuckDB allows one read-write
process per file). ``DuckdbBackend.__init__`` unconditionally opens the global
file, so the worker uses this helper to open *only* the project connection —
same migrations + ``ThreadSafeConnection`` wrapper + project-scope orphan
reconciliation as the cached path, but with no global handle and no cache.
"""

from __future__ import annotations

import logging
from typing import cast

import duckdb

from ghsci.retrying import retry_transient
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb.backend import (
    _PROJECT_MIGRATIONS,
    DuckdbProjectBackend,
    _resolve_project_path,
)
from ghsci.storage.duckdb.connection import open_project_connection
from ghsci.storage.duckdb.migrations import MigrationRunner
from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection
from ghsci.storage.errors import DbLockedError
from ghsci.storage.ids import ProjectId
from ghsci.storage.project_lease import LEASE_ACQUIRE_POLICY, ProjectDbBusy
from ghsci.storage.project_lifecycle import ProjectLifecycle

_log = logging.getLogger("ghsci.storage.worker")


def open_project_backend_standalone(
    deployment: DeploymentConfig, project_id: ProjectId
) -> DuckdbProjectBackend:
    """Open just the project DB at the deployment's resolved path, RW.

    Mirrors ``DuckdbBackend._open_project_backend_locked`` (migrations +
    per-thread-cursor wrapper + reconciliation) without touching the global DB.
    """
    path = _resolve_project_path(deployment, project_id)
    # Bounded retry, because this open used to be the single most fatal moment in
    # a run: the API had only just let the file go, and any lingering hold — a
    # `uvicorn --reload` overlap, the kernel's lag releasing DuckDB's own lock —
    # killed the whole phase with `worker crashed: DbLockedError`. Publication has
    # waited this same conflict out for a while; acquisition never did.
    #
    # `role="worker"` skips the handoff-claim check on purpose: the launcher holds
    # that claim ON THIS WORKER'S BEHALF and passed the descriptor down, so
    # checking it here would mean waiting for ourselves.
    raw, lease = retry_transient(
        lambda: open_project_connection(path, deployment=deployment, role="worker"),
        policy=LEASE_ACQUIRE_POLICY,
        retry_on=(ProjectDbBusy, DbLockedError),
        on_retry=lambda attempt, exc, delay: _log.warning(
            "project database still held; retrying in %.2fs (attempt %d of %d): %s",
            delay,
            attempt,
            LEASE_ACQUIRE_POLICY.max_attempts,
            exc,
            extra={
                "event": "worker_waiting_for_project_db",
                "component": "worker",
                "retryable": True,
            },
        ),
    )
    MigrationRunner(raw).apply_directory(_PROJECT_MIGRATIONS)
    con = cast("duckdb.DuckDBPyConnection", ThreadSafeConnection(raw))
    # The lease rides on the backend so its descriptor stays open for the life of
    # the process; the kernel drops it when the worker exits, however it exits.
    backend = DuckdbProjectBackend(
        project_id,
        con,
        lease=lease,
        grid_dir=ProjectLifecycle(deployment).grid_dir(project_id),
    )
    if deployment.executor.reconcile_orphaned_at_startup:
        backend.ingestion_run.reconcile_orphaned()
        backend.indicator_result.reconcile_orphaned()
    return backend


__all__ = ["open_project_backend_standalone"]
