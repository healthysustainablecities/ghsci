"""SQLite connection handling for the global control plane.

The single ``sqlite3.connect`` site, mirroring the role
``storage/duckdb/connection.py`` plays for the analytical tier. Per
``docs/adr/0003-server-owned-project-workflow.md`` D1, the control plane is
SQLite and the per-project analytical databases stay DuckDB, so nothing here
knows about geometry, the spatial extension, or Arrow.

Two deliberate differences from the DuckDB adapter:

* ``isolation_level=None`` puts the driver in autocommit mode so
  :mod:`ghsci.storage.sqlite.transaction` owns every ``BEGIN``. Python's
  default (implicit ``BEGIN`` before DML, no ``BEGIN`` before DDL) silently
  splits a migration's DDL out of its own transaction, which is exactly the
  failure the DuckDB runner was rewritten to avoid.
* ``check_same_thread=False`` because the API serves reads on FastAPI request
  threads while the dispatch thread writes. Statement serialization is the
  per-connection lock in :mod:`~ghsci.storage.sqlite.transaction`, not this
  flag — the flag only stops the driver refusing cross-thread use.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ghsci.storage.errors import DbLockedError

# ADR 0003 D1. ``synchronous = FULL`` rather than the more common WAL pairing of
# NORMAL: this database is the record of what executed, a phase costs ~15
# minutes, and losing the tail of a commit on power loss is worth more than the
# fsync it saves. NORMAL may be revisited against a benchmark; it is not a
# default to drift into.
_PRAGMAS = (
    "PRAGMA foreign_keys = ON;",
    "PRAGMA journal_mode = WAL;",
    "PRAGMA synchronous = FULL;",
    "PRAGMA busy_timeout = 5000;",
)


def open_connection(path: Path | str) -> sqlite3.Connection:
    """Open the control-plane database with the ADR-mandated pragmas.

    ``journal_mode`` is persistent in the database file, the rest are
    per-connection, so all four are set on every open rather than at create
    time — a connection that skipped ``foreign_keys = ON`` would silently stop
    enforcing every reference in the schema.
    """

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(target, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    for pragma in _PRAGMAS:
        con.execute(pragma)
    return con


def open_in_memory() -> sqlite3.Connection:
    """An ephemeral control plane, for tests.

    WAL is unavailable on ``:memory:`` (there is no file to journal beside), so
    the pragma is skipped rather than failing; everything else matches
    :func:`open_connection`.
    """

    con = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON;")
    con.execute("PRAGMA busy_timeout = 5000;")
    return con


def is_lock_error(exc: sqlite3.Error) -> bool:
    """True when ``exc`` is contention rather than a defect.

    ``busy_timeout`` already absorbs transient contention, so reaching here
    means the writer held the database for longer than the timeout. That is the
    same operational condition the DuckDB adapter surfaces as a retryable 409,
    so it maps onto the same typed error.
    """

    return isinstance(exc, sqlite3.OperationalError) and (
        "database is locked" in str(exc) or "database table is locked" in str(exc)
    )


def translate_error(exc: sqlite3.Error) -> Exception:
    """Map a driver error onto the storage taxonomy, or return it unchanged."""

    if is_lock_error(exc):
        return DbLockedError(
            "the control-plane database is locked by another writer; retry shortly"
        )
    return exc


def close_connection(con: sqlite3.Connection) -> None:
    """Checkpoint, serialize, close, and release lock bookkeeping safely."""

    from ghsci.storage.sqlite.transaction import forget_connection, serialization_lock

    with serialization_lock(con):
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:  # noqa: BLE001 - close is idempotent and best effort
            pass
        try:
            con.close()
        except Exception:  # noqa: BLE001 - idempotent close
            pass
    forget_connection(con)


__all__ = [
    "close_connection",
    "is_lock_error",
    "open_connection",
    "open_in_memory",
    "translate_error",
]
