"""Transaction primitives for DuckDB-backed adapters.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md`` "Per-project
transaction primitive": every DuckDB write path that mutates more
than one statement (retire-then-insert, base-row-plus-closure,
indicator results spanning the result_set + per-feature rows) must
be atomic. A partial failure that leaves canonical state half-
mutated is unrecoverable in v1.

The single ``atomic()`` context manager below is the canonical
primitive — adapters consume it; nothing else in
``ghsci.storage.duckdb`` should open code BEGIN/COMMIT/ROLLBACK by
hand.
"""

from __future__ import annotations

import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb

# Per-connection RLock that serializes ``atomic()`` blocks across
# threads. Codex M6 review #25 caught the prior shape (a process-
# wide WeakSet with no synchronization): two threads racing into
# ``atomic(con)`` at the same time would have one thread BEGIN a
# transaction while the other observed the WeakSet membership and
# yielded WITHOUT its own BEGIN — silently running its SQL inside
# the first thread's transaction and breaking the gate's
# concurrency contract.
#
# RLock is reentrant on the same thread, so nested ``atomic()``
# calls (e.g. composer methods that wrap repo methods which each
# use ``atomic()``) don't deadlock.
_LOCKS: weakref.WeakKeyDictionary[duckdb.DuckDBPyConnection, threading.RLock] = (
    weakref.WeakKeyDictionary()
)
_LOCKS_GUARD = threading.Lock()

# Per-thread depth counter, keyed on ``id(con)``. The connection
# itself is held by the calling code for the duration of the
# atomic block, so the id is stable across the block.
_local = threading.local()


def _lock_for(con: duckdb.DuckDBPyConnection) -> threading.RLock:
    with _LOCKS_GUARD:
        existing = _LOCKS.get(con)
        if existing is not None:
            return existing
        new_lock = threading.RLock()
        _LOCKS[con] = new_lock
        return new_lock


@contextmanager
def atomic(con: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Run a block atomically on a DuckDB connection.

    **Thread-serialized**: a per-connection ``threading.RLock``
    serializes outer ``atomic()`` blocks across threads. Reentrant
    on the same thread for composer-style usage (a method that
    wraps repo methods which each use ``atomic()``).

    Defensively rolls back any dangling transaction first — DuckDB
    allows one transaction per connection; a leaked ``BEGIN`` from
    upstream would otherwise corrupt this block's atomicity contract.

    On success the outermost block is COMMITted. On any exception
    the outermost block is ROLLed back and the exception re-raised
    (inner blocks just propagate; they do not roll back themselves).
    """

    lock = _lock_for(con)
    if not hasattr(_local, "depth"):
        _local.depth = {}
    cid = id(con)

    lock.acquire()
    try:
        depth = _local.depth.get(cid, 0)
        is_outer = depth == 0
        _local.depth[cid] = depth + 1
        try:
            if is_outer:
                try:
                    con.execute("ROLLBACK")
                except duckdb.Error:
                    # No transaction was active — expected; ignore.
                    pass
                con.execute("BEGIN")
            try:
                yield
                if is_outer:
                    con.execute("COMMIT")
            except Exception:
                if is_outer:
                    try:
                        con.execute("ROLLBACK")
                    except duckdb.Error:
                        # Best-effort — connection state is the caller's
                        # problem at this point; raising the original
                        # exception is more useful than masking it.
                        pass
                raise
        finally:
            if depth == 0:
                _local.depth.pop(cid, None)
            else:
                _local.depth[cid] = depth
    finally:
        lock.release()


__all__ = ["atomic"]
