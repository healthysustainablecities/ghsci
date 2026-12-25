"""Explicit transaction scopes for the control plane.

The counterpart to ``storage/duckdb/transactions.py``, with one structural
difference that matters: the DuckDB helper serializes on a **process-wide**
``RLock`` because the spatial extension keeps process-global native state
(``transactions.py:24-40``). SQLite has no such constraint, so the lock here is
**per connection**. Two different control-plane connections — which only the
tests create — do not block each other.

Reentrancy works the same way: nested ``atomic()`` calls on the same connection
yield without opening a second transaction, and the outermost block owns the
COMMIT or ROLLBACK. Adapters therefore compose freely without any of them
having to know whether it is the outermost caller.

``BEGIN IMMEDIATE`` rather than the default deferred begin. ADR 0003 D7 makes
every ownership transition a conditional UPDATE whose row count decides the
winner; under a deferred begin, two such transactions can both acquire read
locks and one then fails at upgrade time with SQLITE_BUSY that ``busy_timeout``
cannot resolve (it would have to roll back a transaction that already read).
Taking the write lock up front turns that unresolvable deadlock into an
ordinary wait.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_LOCKS: dict[int, threading.RLock] = {}
# Reentrant: the garbage collector may close a dropped connection, which takes this,
# on a thread that already holds it.
_LOCKS_GUARD = threading.RLock()

# Depth is per (thread, connection): reentrancy must not leak across threads,
# or a nested block on thread B would believe thread A's transaction is its own.
_local = threading.local()


def serialization_lock(con: sqlite3.Connection) -> threading.RLock:
    """The lock guarding ``con``, created on first use."""

    key = id(con)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def forget_connection(con: sqlite3.Connection) -> None:
    """Drop the lock bookkeeping for a closed connection."""

    with _LOCKS_GUARD:
        _LOCKS.pop(id(con), None)


def _depths() -> dict[int, int]:
    depths: dict[int, int] | None = getattr(_local, "depths", None)
    if depths is None:
        depths = {}
        _local.depths = depths
    return depths


@contextmanager
def atomic(con: sqlite3.Connection) -> Iterator[None]:
    """Run the block in one transaction on ``con``.

    Reentrant: an inner call on the same connection and thread is a no-op that
    joins the enclosing transaction.
    """

    depths = _depths()
    key = id(con)
    if depths.get(key, 0) > 0:
        depths[key] += 1
        try:
            yield
        finally:
            depths[key] -= 1
        return

    with serialization_lock(con):
        depths[key] = 1
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield
                # Inside the try: a COMMIT that fails (a deferred foreign key)
                # leaves the transaction open, and it must be rolled back.
                con.execute("COMMIT")
            except BaseException:
                # A failed ROLLBACK must not replace the error that caused it.
                # The DuckDB helper learned this the hard way: an invalidated
                # instance raises on ROLLBACK, and the recovery error then
                # masked every real migration failure behind it.
                try:
                    con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            depths[key] = 0


def fetch_all(con: sqlite3.Connection, sql: str, params: Any = ()) -> list[sqlite3.Row]:
    """Execute and materialize, under the connection's lock."""

    with serialization_lock(con):
        return list(con.execute(sql, params).fetchall())


def fetch_one(
    con: sqlite3.Connection, sql: str, params: Any = ()
) -> sqlite3.Row | None:
    """Execute and return the first row, or ``None``."""

    with serialization_lock(con):
        row: sqlite3.Row | None = con.execute(sql, params).fetchone()
        return row


def execute(con: sqlite3.Connection, sql: str, params: Any = ()) -> int:
    """Execute a write and return the affected row count.

    The row count is the point: ADR 0003 D7 decides ownership by whether a
    conditional UPDATE matched, so callers branch on this rather than
    re-reading the row they just tried to claim.
    """

    with serialization_lock(con):
        cur = con.execute(sql, params)
        return cur.rowcount


__all__ = [
    "atomic",
    "execute",
    "fetch_all",
    "fetch_one",
    "forget_connection",
    "serialization_lock",
]
