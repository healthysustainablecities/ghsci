"""Regression tests for ``ThreadSafeConnection``.

A bare ``duckdb.DuckDBPyConnection`` is not thread-safe: concurrent
``execute()`` / fetch on the same object races on shared cursor state and
produces native **heap corruption** (SIGSEGV) — observed in v1 when the
orchestrator dispatch thread wrote run/task progress while the frontend
polled ``GET /runs/{id}`` (+ ``/tasks``) and the Explore map read layers on
the same connection. ``ThreadSafeConnection`` gives each thread its own
cursor so DuckDB MVCC isolates readers from the writer.

The concurrency test below would *segfault the pytest worker* if the wrapper
ever regressed to sharing a single cursor across threads — that hard failure
is the intended regression signal.
"""

from __future__ import annotations

import threading

import duckdb
import pytest

from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection
from ghsci.storage.duckdb.transactions import atomic


@pytest.mark.unit
def test_execute_and_fetch_roundtrip() -> None:
    con = ThreadSafeConnection(duckdb.connect(":memory:"))
    con.execute("CREATE TABLE t (id INTEGER)")
    con.execute("INSERT INTO t VALUES (1), (2), (3)")
    rows = con.execute("SELECT count(*) FROM t").fetchall()
    assert rows[0][0] == 3
    con.close()


@pytest.mark.unit
def test_cursor_returns_independent_handle() -> None:
    con = ThreadSafeConnection(duckdb.connect(":memory:"))
    con.execute("CREATE TABLE t (id INTEGER)")
    con.execute("INSERT INTO t VALUES (7)")
    # An explicit cursor sees the same database.
    cur = con.cursor()
    assert cur.execute("SELECT id FROM t").fetchone()[0] == 7
    con.close()


@pytest.mark.unit
def test_cursor_close_does_not_close_the_root() -> None:
    """Adapter read paths do ``cur = con.cursor(); ...; cur.close()``. That must
    close only the per-call cursor — closing the root would brick the backend
    (regression: ``Connection already closed`` on every later query)."""
    con = ThreadSafeConnection(duckdb.connect(":memory:"))
    con.execute("CREATE TABLE t (id INTEGER)")
    con.execute("INSERT INTO t VALUES (1)")
    for _ in range(3):
        cur = con.cursor()
        assert cur.execute("SELECT id FROM t").fetchone()[0] == 1
        cur.close()
    # The root must still work after the cursors were closed.
    assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 1
    con.close()


@pytest.mark.unit
def test_getattr_delegates_to_per_thread_cursor() -> None:
    con = ThreadSafeConnection(duckdb.connect(":memory:"))
    # ``description`` etc. are connection attributes reached via __getattr__.
    con.execute("SELECT 1 AS x")
    assert con.description is not None
    con.close()


@pytest.mark.unit
def test_concurrent_readers_and_writer_do_not_corrupt() -> None:
    """8 readers hammering while a writer runs ``atomic()`` transactions.

    Pre-fix (bare shared connection) this reliably crashes with SIGSEGV /
    heap corruption. With per-thread cursors it must complete cleanly.
    """
    con = ThreadSafeConnection(duckdb.connect(":memory:"))
    con.execute("CREATE TABLE t (id INTEGER, v INTEGER)")
    con.execute("INSERT INTO t SELECT i, i * 2 FROM range(5000) AS r(i)")

    stop = threading.Event()
    errors: list[BaseException] = []
    err_lock = threading.Lock()

    def reader(n: int) -> None:
        try:
            while not stop.is_set():
                rows = con.execute(
                    "SELECT count(*), sum(v) FROM t WHERE id >= ?", [n % 100]
                ).fetchall()
                assert rows and rows[0][0] >= 0
                # Mirror the feature.py read path: a fresh isolated cursor,
                # CLOSED after use. Leaking it (no close) accumulates thousands
                # of live DuckDB cursors under the spin loop, which causes
                # transient resource errors under load — a test artefact, not the
                # corruption this guards against.
                cur = con.cursor()
                try:
                    cur.execute("SELECT id FROM t LIMIT 5").fetchall()
                finally:
                    cur.close()
        except BaseException as exc:  # noqa: BLE001 — record, don't swallow
            with err_lock:
                errors.append(exc)

    def writer() -> None:
        try:
            for i in range(150):
                if stop.is_set():
                    break
                with atomic(con):
                    con.execute("UPDATE t SET v = v + 1 WHERE id = ?", [i % 5000])
                    con.execute("INSERT INTO t VALUES (?, ?)", [100000 + i, i])
                    con.execute("DELETE FROM t WHERE id = ?", [100000 + i])
        except BaseException as exc:  # noqa: BLE001
            with err_lock:
                errors.append(exc)
        finally:
            stop.set()

    threads = [threading.Thread(target=reader, args=(i,)) for i in range(4)]
    threads.append(threading.Thread(target=writer))
    for t in threads:
        t.start()
    for t in threads:
        # Generous, load-insensitive join: the writer does a bounded 150 txns, so
        # this finishes in <1 s unloaded. A large timeout still catches a real
        # deadlock (threads never finish) while immune to CPU-starvation
        # slowdowns under a busy full-suite run. A heap-corruption regression
        # segfaults the worker outright, independent of this timeout.
        t.join(timeout=120)

    assert not any(t.is_alive() for t in threads), "a worker thread hung"
    assert not errors, f"concurrent access raised: {errors[:3]}"
    # Writer's net effect on existing rows is the +1 updates; row count is
    # back to the original 5000 (every insert was deleted in the same txn).
    assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 5000
    con.close()
