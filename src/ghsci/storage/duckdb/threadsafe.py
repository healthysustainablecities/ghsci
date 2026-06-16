"""Thread-safe DuckDB connection wrapper.

A ``duckdb.DuckDBPyConnection`` is **not** thread-safe, and isolating each
thread with its own cursor is *necessary but not sufficient*. In v1 we saw
two distinct native crashes ("malloc: Heap corruption detected" / SIGSEGV in
``_duckdb*.so``) when the orchestrator dispatch thread wrote while API threads
read on the same database:

1. Sharing one bare connection object across threads corrupts cursor /
   result-set state (DuckDB discussion #12817; heap-corruption issue #23046).
   Per-thread cursors fix this.
2. Even with per-thread cursors, *concurrent query execution* on one database
   instance can still segfault in DuckDB's native execution / Arrow / GDAL /
   spatial paths (a pure DuckDB task thread crashed mid-``raster_grid`` while
   layer reads ran). Per-connection isolation cannot protect process-global
   native state.

``ThreadSafeConnection`` closes both: every thread gets its own cursor
(``root.cursor()`` is an independent connection to the same database that
inherits loaded extensions — the spatial ``.cursor()`` read paths rely on
this) **and** every statement is serialized on the connection's per-database
``RLock`` — the *same* reentrant lock ``atomic()`` uses (see
``transactions.serialization_lock``). Net effect: at most one query runs on a
given database at a time, across all threads, so there is no concurrent native
access to crash on. Reads briefly queue behind a write transaction; for the
architecture's single-tenant single-machine v1 (one apply at a time + light
Explore traffic) that is the correct, safe trade-off, and it implements the
M6 caveat's deferred "per-thread connections" hardening.

Because the lock must span ``execute`` **and** the fetch (a streamed fetch
does native work), results are *eagerly materialized* under the lock and
returned as an ``_EagerResult``. The adapters' fetch surface is small
(``execute`` / ``fetchall`` / ``fetchone`` / ``fetchmany`` / ``append`` /
``register`` — no ``.df()`` / ``.arrow()`` / relation chaining), so this is a
faithful drop-in.
"""

from __future__ import annotations

import threading
from typing import Any

import duckdb

from ghsci.storage.duckdb.transactions import serialization_lock


class _EagerResult:
    """A fully-fetched query result.

    ``ThreadSafeConnection.execute`` drains the underlying cursor under the
    serialization lock and hands back this object so the caller's
    ``fetchall`` / ``fetchone`` / ``fetchmany`` / iteration touch only Python
    memory — never the native cursor concurrently with another thread.
    """

    __slots__ = ("_rows", "_i", "description")

    def __init__(self, rows: list[Any], description: Any = None) -> None:
        self._rows = rows
        self._i = 0
        self.description = description

    def fetchall(self) -> list[Any]:
        rows = self._rows[self._i :]
        self._i = len(self._rows)
        return rows

    def fetchone(self) -> Any:
        if self._i >= len(self._rows):
            return None
        row = self._rows[self._i]
        self._i += 1
        return row

    def fetchmany(self, size: int = 1) -> list[Any]:
        rows = self._rows[self._i : self._i + size]
        self._i += len(rows)
        return rows

    def __iter__(self) -> Any:
        while self._i < len(self._rows):
            yield self.fetchone()


class _CursorHandle:
    """A serialized view over the caller thread's per-thread cursor, returned by
    ``ThreadSafeConnection.cursor()`` for adapter read paths that manage a
    per-call cursor (``cur = con.cursor(); ...; cur.close()``).

    Crucially it is backed by the SAME per-thread cursor as ``execute()`` — NOT
    an independent connection — so a read done through ``cursor()`` *inside* an
    ``atomic()`` block sees that transaction's own uncommitted writes
    (read-your-writes). An earlier design used a fresh root cursor here, which
    broke ``open_apply_atomic`` (``create_snapshot``'s existence check couldn't
    see the in-transaction ``save_intent`` INSERT). Per-call isolation is no
    longer needed: the global serialization lock already makes every statement
    safe. ``close()`` is a no-op — the per-thread cursor is reused, never the
    handle's to close.
    """

    __slots__ = ("_owner",)

    def __init__(self, owner: ThreadSafeConnection) -> None:
        self._owner = owner

    def execute(self, *args: Any, **kwargs: Any) -> _EagerResult:
        with serialization_lock(self._owner):
            return _materialize(self._owner._con().execute(*args, **kwargs))

    def executemany(self, *args: Any, **kwargs: Any) -> _EagerResult:
        with serialization_lock(self._owner):
            return _materialize(self._owner._con().executemany(*args, **kwargs))

    def close(self) -> None:
        # No-op: the per-thread cursor is owned + reused by the wrapper.
        return None

    def __enter__(self) -> _CursorHandle:
        return self

    def __exit__(self, *exc: Any) -> None:
        # Returns None -> never suppresses exceptions from the with-block.
        return None

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._owner._con(), name)
        if callable(target):

            def _locked(*a: Any, **k: Any) -> Any:
                with serialization_lock(self._owner):
                    return target(*a, **k)

            return _locked
        return target


def _materialize(cur: duckdb.DuckDBPyConnection) -> _EagerResult:
    # Drain the result under the caller's lock. DuckDB's ``fetchall()`` never
    # raises for no-result statements (BEGIN/COMMIT/DDL -> [], DML -> the
    # changed-row count); genuine query errors raise during ``execute()``,
    # not here — so this neither masks errors nor needs a guard. Only the
    # metadata access is defensive.
    rows = cur.fetchall()
    try:
        desc = cur.description
    except Exception:  # noqa: BLE001 — description is metadata, never the data
        desc = None
    return _EagerResult(rows, desc)


class ThreadSafeConnection:
    """Per-thread-cursor, serialized proxy over a DuckDB connection.

    Drop-in for a ``duckdb.DuckDBPyConnection`` across the adapters'
    ``execute`` / ``executemany`` / ``append`` / ``register`` / ``cursor``
    surface (anything else routes through ``__getattr__``, still locked).
    """

    def __init__(self, root: duckdb.DuckDBPyConnection) -> None:
        self._root = root
        self._local = threading.local()
        # Serializes ``root.cursor()`` so two first-touch threads can't race
        # on the root's internal connection manager during cursor creation.
        self._create_lock = threading.Lock()

    def _con(self) -> duckdb.DuckDBPyConnection:
        con: duckdb.DuckDBPyConnection | None = getattr(self._local, "con", None)
        if con is None:
            with self._create_lock:
                con = self._root.cursor()
            self._local.con = con
        return con

    def execute(self, *args: Any, **kwargs: Any) -> _EagerResult:
        with serialization_lock(self):
            cur = self._con().execute(*args, **kwargs)
            return _materialize(cur)

    def executemany(self, *args: Any, **kwargs: Any) -> _EagerResult:
        with serialization_lock(self):
            cur = self._con().executemany(*args, **kwargs)
            return _materialize(cur)

    def append(self, *args: Any, **kwargs: Any) -> Any:
        with serialization_lock(self):
            return self._con().append(*args, **kwargs)

    def register(self, *args: Any, **kwargs: Any) -> Any:
        with serialization_lock(self):
            return self._con().register(*args, **kwargs)

    def cursor(self) -> _CursorHandle:
        # A serialized view over THIS thread's per-thread cursor (not ``self``,
        # whose ``close()`` would close the root; and not a fresh root cursor,
        # which would break read-your-writes inside an atomic() block — see
        # _CursorHandle). ``close()`` on the handle is a no-op.
        return _CursorHandle(self)

    def close(self) -> None:
        """Close the underlying database (invalidates all per-thread cursors)."""
        with self._create_lock:
            self._root.close()

    def __getattr__(self, name: str) -> Any:
        # Delegate anything else to the calling thread's private cursor,
        # holding the serialization lock for callables so no native work runs
        # concurrently. Only invoked for attributes not defined above;
        # ``_root`` / ``_local`` / ``_create_lock`` are real instance attrs.
        target = getattr(self._con(), name)
        if callable(target):

            def _locked(*a: Any, **k: Any) -> Any:
                with serialization_lock(self):
                    return target(*a, **k)

            return _locked
        return target


__all__ = ["ThreadSafeConnection"]
