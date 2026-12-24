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
returned as an ``_EagerResult`` — or, from ``execute_arrow``, as an Arrow
table. The adapters' fetch surface is small (``execute`` / ``fetchall`` /
``fetchone`` / ``fetchmany`` / ``execute_arrow`` / ``append`` / ``register``
— no ``.df()`` / relation chaining), so this is a faithful drop-in.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

import duckdb

from ghsci.performance import current_task_performance
from ghsci.storage.duckdb.connection import classify_duckdb_error, fatal_subtype
from ghsci.storage.duckdb.transactions import serialization_lock
from ghsci.storage.errors import DatabaseInvalidatedError, DbConnectionClosedError

if TYPE_CHECKING:
    import pyarrow as pa

_T = TypeVar("_T")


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
    see the in-transaction project INSERT). Per-call isolation is no
    longer needed: the global serialization lock already makes every statement
    safe. ``close()`` is a no-op — the per-thread cursor is reused, never the
    handle's to close.
    """

    __slots__ = ("_owner",)

    def __init__(self, owner: ThreadSafeConnection) -> None:
        self._owner = owner

    def execute(self, *args: Any, **kwargs: Any) -> _EagerResult:
        return self._owner._invoke_native(
            lambda: _materialize(self._owner._con().execute(*args, **kwargs))
        )

    def executemany(self, *args: Any, **kwargs: Any) -> _EagerResult:
        return self._owner._invoke_native(
            lambda: _materialize(self._owner._con().executemany(*args, **kwargs))
        )

    def close(self) -> None:
        # No-op: the per-thread cursor is owned + reused by the wrapper.
        return None

    def __enter__(self) -> _CursorHandle:
        return self

    def __exit__(self, *exc: Any) -> None:
        # Returns None -> never suppresses exceptions from the with-block.
        return None

    def __getattr__(self, name: str) -> Any:
        # Resolution is itself native (``_con()`` creates a cursor), so it goes
        # through the owner's guard — as does a non-callable result. This handle
        # reaches ``_owner._con()`` directly, which is precisely why it cannot be
        # left to guard only the eventual call.
        target = self._owner._invoke_native(lambda: getattr(self._owner._con(), name))
        if callable(target):

            def _locked(*a: Any, **k: Any) -> Any:
                return self._owner._invoke_native(lambda: target(*a, **k))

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
    surface (anything else routes through ``__getattr__``, still locked),
    plus ``execute_arrow``, which a bare connection spells
    ``sql(..., params=...).to_arrow_table()``.
    """

    def __init__(self, root: duckdb.DuckDBPyConnection) -> None:
        self._root = root
        self._local = threading.local()
        # Serializes ``root.cursor()`` so two first-touch threads can't race
        # on the root's internal connection manager during cursor creation.
        self._create_lock = threading.Lock()
        # Every cursor handed out, so ``close`` can close them. A thread-local
        # alone is write-only from any other thread: the cursors of threads that
        # have moved on are unreachable, and closing only the root leaves them
        # alive. See ``close``.
        self._cursors: list[duckdb.DuckDBPyConnection] = []
        # Poison state. Real instance attributes, set here rather than lazily,
        # so ``__getattr__`` is NEVER involved in reading them — an unset
        # attribute would fall through to the native cursor and, on a dead
        # instance, raise while a caller is merely asking whether it is dead.
        self._invalidated_reason: str | None = None
        self._state_lock = threading.Lock()

    def _con(self) -> duckdb.DuckDBPyConnection:
        con: duckdb.DuckDBPyConnection | None = getattr(self._local, "con", None)
        if con is None:
            with self._create_lock:
                con = self._root.cursor()
                self._cursors.append(con)
            self._local.con = con
        return con

    # --- poison state -------------------------------------------------

    def poison(self, reason: str) -> None:
        """Mark this connection's DuckDB instance invalidated.

        First reason wins: later fatals are consequences of the first, and the
        first is the diagnosis.
        """
        with self._state_lock:
            if self._invalidated_reason is None:
                self._invalidated_reason = reason

    @property
    def is_invalidated(self) -> bool:
        """Whether an earlier FATAL invalidated this connection.

        Explicit property, not delegation: recovery paths ask this *while
        handling* the original exception, so the question must never itself be
        able to raise or touch DuckDB.
        """
        with self._state_lock:
            return self._invalidated_reason is not None

    @property
    def invalidation_reason(self) -> str | None:
        """The first fatal's text, or ``None``. Readable after poisoning with no
        native call — same rationale as ``is_invalidated``."""
        with self._state_lock:
            return self._invalidated_reason

    def _raise_if_invalidated(self) -> None:
        with self._state_lock:
            reason = self._invalidated_reason
        if reason is not None:
            raise DatabaseInvalidatedError(
                "this DuckDB connection was invalidated by an earlier fatal "
                "error; no further statements can run on it (the owning process "
                "must reopen the database).",
                context={"first_reason": reason},
            )

    def _invoke_native(self, call: Callable[[], _T]) -> _T:
        """Run one native operation under the serialization lock.

        Refuses before touching DuckDB, and refuses **again** after acquiring the
        lock: another thread can poison this connection while we are queued, and
        without the second check a waiter would execute on an instance that died
        while it waited.

        Lock order is fixed — serialization lock, then state lock — and every
        read of the flag goes through ``_raise_if_invalidated`` so nothing reads
        it unsynchronized.

        The whole native operation must happen inside ``call``: attribute
        resolution, cursor creation, execution *and* materialization. Geometry
        decoding can fail during ``fetchall()``, so a closure that only wraps
        ``execute`` would let a fatal escape unclassified.
        """
        self._raise_if_invalidated()
        lock = serialization_lock(self)
        recorder = current_task_performance()
        wait_started = time.perf_counter() if recorder is not None else 0.0
        lock.acquire()
        wait_seconds = (
            time.perf_counter() - wait_started if recorder is not None else 0.0
        )
        execute_started = time.perf_counter() if recorder is not None else 0.0
        try:
            self._raise_if_invalidated()
            try:
                return call()
            except Exception as exc:
                # follow_chain=False: this exception came straight from the
                # DuckDB call, so its own type/message decide. Its __context__
                # is whatever the caller happened to be handling — frequently an
                # unrelated connection's fatal — and attributing that to THIS
                # connection would poison a healthy database.
                verdict = classify_duckdb_error(exc, follow_chain=False)
                if verdict == "invalidated":
                    self.poison(str(exc))
                    raise DatabaseInvalidatedError(
                        f"DuckDB database invalidated by a fatal error: {exc}",
                        context={"subtype": fatal_subtype(exc)},
                    ) from exc
                if verdict == "closed":
                    # Someone closed this instance while our statement was running
                    # — in practice a phase launch handing the project database to
                    # an apply worker. Deliberate, so pointedly NOT poisoned: the
                    # instance is not damaged, it is gone, and the next request
                    # gets a fresh one. Typed here rather than left raw so it lands
                    # as a retryable 409 instead of an unexplained 500 in whichever
                    # request happened to be in flight at the handover.
                    raise DbConnectionClosedError(
                        f"the database was closed while this statement ran: {exc}"
                    ) from exc
                raise
        finally:
            if recorder is not None:
                recorder.record_db(
                    wait_seconds=wait_seconds,
                    execute_seconds=time.perf_counter() - execute_started,
                )
            lock.release()

    # --- statement surface --------------------------------------------

    def execute(self, *args: Any, **kwargs: Any) -> _EagerResult:
        return self._invoke_native(
            lambda: _materialize(self._con().execute(*args, **kwargs))
        )

    def executemany(self, *args: Any, **kwargs: Any) -> _EagerResult:
        return self._invoke_native(
            lambda: _materialize(self._con().executemany(*args, **kwargs))
        )

    def execute_arrow(self, query: str, params: Any = None) -> pa.Table:
        """A query, materialized as an Arrow table instead of Python rows.

        For results whose bulk is numbers: ``fetchall`` builds a Python object
        per value — about 100 ms per million doubles in a ``list(...)`` column —
        where Arrow fills one buffer per column. The whole fetch still happens
        under the lock, and the table owns its buffers, so reading it never
        touches the native cursor."""
        return self._invoke_native(
            lambda: self._con().sql(query, params=params).to_arrow_table()
        )

    def append(self, *args: Any, **kwargs: Any) -> Any:
        return self._invoke_native(lambda: self._con().append(*args, **kwargs))

    def register(self, *args: Any, **kwargs: Any) -> Any:
        return self._invoke_native(lambda: self._con().register(*args, **kwargs))

    def cursor(self) -> _CursorHandle:
        # A serialized view over THIS thread's per-thread cursor (not ``self``,
        # whose ``close()`` would close the root; and not a fresh root cursor,
        # which would break read-your-writes inside an atomic() block — see
        # _CursorHandle). ``close()`` on the handle is a no-op.
        return _CursorHandle(self)

    def close(self) -> None:
        """Close every cursor this instance handed out, then the database.

        Guarded by the serialization lock, like every other native operation
        here. It used to be the one exception, on the reasoning that closing a
        dead instance must always work — but the module exists because
        concurrent native access to one DuckDB instance corrupts the heap (see
        the module docstring), and closing the root while another thread is
        inside ``fetchall`` on a child cursor is exactly that. Taking the lock
        makes close wait for the statement — or, since ``atomic()`` holds the
        same lock, for the whole transaction — instead of racing it.

        Closing the registered cursors is the other half. ``close()`` on the
        root does not reach the child cursor *objects*, which stay alive in the
        thread-locals of every thread that ever touched this project, and
        ``DuckdbProjectBackend.close`` releases the ownership lease straight
        afterwards on the contract that DuckDB has let the file go. A surviving
        cursor makes that contract false: the lease reads free while the file is
        still held, and the worker we are handing over to fails its own open.

        The wait is unbounded, and that is deliberate. A first cut bounded it, so
        that a close arriving during interpreter shutdown could not hang — but a
        timeout here does not decline to close, it closes *anyway*, which is the
        native race this method exists to prevent, now wearing a lock that says
        it is safe. Either wait or don't; giving up halfway is the one option
        that is worse than both. Blocking is not a new failure mode either: every
        statement in the process already serializes on this lock, so a thread
        that held it forever has stopped the process regardless. The shutdown
        case is handled where it arises — see ``DuckdbBackend.__del__``.
        """
        with serialization_lock(self), self._create_lock:
            for cursor in self._cursors:
                try:
                    cursor.close()
                except Exception:  # noqa: BLE001 - best-effort; the root is next
                    pass
            self._cursors.clear()
            self._root.close()

    def interrupt(self) -> None:
        """Interrupt the statement running on any of this connection's cursors.

        Not under the serialization lock, unlike every other call: the statement
        to stop holds it, so a locked interrupt would wait for the very query it
        exists to end. Each thread runs on its own cursor, so all of them are
        interrupted; DuckDB ignores the call on a cursor that is idle.
        """
        with self._create_lock:
            cursors = list(self._cursors)
        for cursor in (self._root, *cursors):
            cursor.interrupt()

    def __getattr__(self, name: str) -> Any:
        # Delegate anything else to the calling thread's private cursor. Note
        # resolution is ITSELF native — ``getattr`` touches the instance and
        # ``_con()`` creates a cursor on it — so the lookup goes through the
        # guard too, as does a non-callable result. Guarding only the eventual
        # call would leave a live path into an invalidated instance.
        # Only invoked for attributes not defined above; ``_root`` / ``_local``
        # / ``_create_lock`` / the poison state are real instance attrs.
        target = self._invoke_native(lambda: getattr(self._con(), name))
        if callable(target):

            def _locked(*a: Any, **k: Any) -> Any:
                return self._invoke_native(lambda: target(*a, **k))

            return _locked
        return target


__all__ = ["ThreadSafeConnection"]
