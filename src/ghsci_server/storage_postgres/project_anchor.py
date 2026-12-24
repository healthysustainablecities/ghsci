"""Postgres ``ProjectAnchor`` — the ``projects`` row the data tables reference."""

from __future__ import annotations

from typing import Any

from psycopg import Connection
from psycopg.errors import DeadlockDetected, LockNotAvailable

from ghsci.retrying import RetryPolicy, retry_transient
from ghsci.storage.interfaces.project_config import ProjectRecord, SharedTablesBusyError
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._partitions import create_project_partitions

_BUSY = (LockNotAvailable, DeadlockDetected)
# About half a minute in all; a larger write than that answers "busy" (409).
_WAIT_FOR_WRITERS = RetryPolicy(
    max_attempts=30, initial_delay_seconds=1.0, backoff_multiplier=1.0, jitter=False
)


def ensure_anchor(conn: Connection[Any], record: ProjectRecord) -> None:
    """The anchor SQL on a caller-owned connection, so a caller can make it
    part of a larger transaction (the DuckDB-to-Postgres port does)."""
    conn.execute(
        "INSERT INTO projects (id, owner_id) VALUES (%s, %s) "
        "ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id",
        (record.id, record.owner_id),
    )
    # Before any curated row can exist (a row in the DEFAULT partition
    # would make the project's own partition impossible later; 0011).
    create_project_partitions(conn, record.id)


class PostgresProjectAnchor:
    def __init__(self, connections: PostgresConnections) -> None:
        self._connections = connections

    def ensure(self, record: ProjectRecord) -> None:
        # A new project's partitions need a lock on the shared ``feature``
        # table that conflicts with any other project's open write. Queued
        # behind one, this would hold back every later write and can deadlock
        # with it. So each try waits a tenth of a second at most, then steps aside.
        def attempt() -> None:
            with self._connections.connection() as conn, conn.transaction():
                conn.execute("SET LOCAL lock_timeout = '100ms'")
                ensure_anchor(conn, record)

        try:
            retry_transient(attempt, policy=_WAIT_FOR_WRITERS, retry_on=_BUSY)
        except _BUSY as exc:
            raise SharedTablesBusyError(str(record.id)) from exc
