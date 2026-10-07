"""Tier 2 — an invalidated DuckDB connection is never touched again.

Once DuckDB reports a FATAL error the instance is dead: every later statement
fails until the owning process reopens the file. Continuing to issue SQL only
converts one honest failure into a cascade of misleading ones — most visibly the
loader runner's ``ingestion_run`` 'failed' bookkeeping write, which targets the
very database the fatal just killed.

So the contract is stronger than "an error is raised": **no native call happens
at all** after invalidation. Every assertion here counts calls on a fake root
rather than merely catching an exception, because an exception would also be
raised by a real DuckDB refusing the statement — which is exactly the behaviour
being replaced.

``duckdb`` is reached via the connection module rather than a direct import,
which the TID251 lint rule bans outside ``storage/duckdb``.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from ghsci.storage.duckdb import connection
from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import DatabaseInvalidatedError

_FatalException = connection.duckdb.FatalException

_GEOMETRY_FATAL = (
    "FATAL Error: Failed to create checkpoint because of error: "
    "Unsupported geometry type in legacy geometry"
)


class _FakeRoot:
    """A counting stand-in for a DuckDB connection.

    No corrupted database is needed: ``duckdb.FatalException`` is constructible
    from Python, so the fatal can be injected precisely at the statement under
    test.
    """

    def __init__(
        self,
        fatal_on: str | None = None,
        *,
        fatal_on_fetch: bool = False,
        rollback_error: BaseException | None = None,
    ):
        self.calls: list[str] = []
        self._fatal_on = fatal_on
        self._fatal_on_fetch = fatal_on_fetch
        # Raised by the SECOND ROLLBACK only. atomic() issues a defensive
        # ROLLBACK on entry as well, and failing that one would abort the block
        # before it ever runs — a different path from the one under test.
        self._rollback_error = rollback_error
        self._rollbacks = 0
        self.description = None

    def cursor(self) -> _FakeRoot:
        self.calls.append("cursor()")
        return self

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> _FakeRoot:
        self.calls.append(sql)
        if sql.strip().upper().startswith("ROLLBACK"):
            self._rollbacks += 1
            if self._rollback_error is not None and self._rollbacks >= 2:
                raise self._rollback_error
        if self._fatal_on is not None and self._fatal_on in sql:
            raise _FatalException(_GEOMETRY_FATAL)
        return self

    def fetchall(self) -> list[Any]:
        self.calls.append("fetchall()")
        if self._fatal_on_fetch:
            # Geometry decoding happens during the fetch, not the execute — a
            # guard that only wrapped execute() would miss this entirely.
            raise _FatalException(_GEOMETRY_FATAL)
        return []

    def close(self) -> None:
        self.calls.append("close()")


@pytest.mark.unit
def test_fatal_execute_poisons_and_preserves_the_original_duckdb_text() -> None:
    root = _FakeRoot(fatal_on="INSERT")
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]

    with pytest.raises(DatabaseInvalidatedError) as excinfo:
        con.execute("INSERT INTO curated.feature VALUES (1)")

    assert con.is_invalidated is True
    # The raw DuckDB text must survive both in the message and in __cause__,
    # so an incident can quote what DuckDB actually said.
    assert "Unsupported geometry type in legacy geometry" in str(excinfo.value)
    assert isinstance(excinfo.value.__cause__, _FatalException)
    assert excinfo.value.context.get("subtype") == "geometry_shredding_checkpoint"


@pytest.mark.unit
def test_fatal_during_materialization_poisons() -> None:
    """The decode point. ``fetchall`` is where native geometry decoding runs."""
    root = _FakeRoot(fatal_on_fetch=True)
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]

    with pytest.raises(DatabaseInvalidatedError):
        con.execute("SELECT ST_AsHEXWKB(geometry) FROM curated.feature")

    assert con.is_invalidated is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "label,call",
    [
        ("execute", lambda c: c.execute("SELECT 1")),
        ("executemany", lambda c: c.executemany("SELECT 1", [])),
        ("execute_arrow", lambda c: c.execute_arrow("SELECT 1")),
        ("append", lambda c: c.append("t", None)),
        ("register", lambda c: c.register("t", None)),
        ("cursor().execute", lambda c: c.cursor().execute("SELECT 1")),
        ("cursor().executemany", lambda c: c.cursor().executemany("SELECT 1", [])),
        # The two delegation paths. Resolution is itself native — getattr()
        # touches the instance and _con() creates a cursor on it — so a guard
        # placed only around the eventual call would leave these live.
        ("delegated callable", lambda c: c.fetchall()),
        ("delegated attribute", lambda c: c.description),
        ("cursor() delegated callable", lambda c: c.cursor().fetchall()),
        ("cursor() delegated attribute", lambda c: c.cursor().description),
    ],
)
def test_no_native_call_after_invalidation(label: str, call: Any) -> None:
    root = _FakeRoot()
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]
    con.poison("simulated fatal")
    before = len(root.calls)

    with pytest.raises(DatabaseInvalidatedError):
        call(con)

    # THE assertion. "An error was raised" would pass even with the guard
    # removed, because the underlying DuckDB would refuse too; only the call
    # count proves nothing reached the dead instance.
    assert root.calls[before:] == [], f"{label} reached DuckDB: {root.calls[before:]}"


@pytest.mark.unit
def test_first_invalidation_reason_wins_under_concurrency() -> None:
    """Later fatals are consequences of the first; the first is the diagnosis."""
    con = ThreadSafeConnection(_FakeRoot())  # type: ignore[arg-type]
    barrier = threading.Barrier(8)

    def poison(i: int) -> None:
        barrier.wait()
        con.poison(f"reason-{i}")

    threads = [threading.Thread(target=poison, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    reason = con.invalidation_reason
    assert reason is not None
    # Whichever won, it must be stable — never overwritten by a later arrival.
    assert con.invalidation_reason == reason
    con.poison("late-arrival")
    assert con.invalidation_reason == reason


@pytest.mark.unit
def test_toctou_a_queued_thread_rechecks_after_acquiring_the_lock() -> None:
    """Regression for a real race: the pre-lock check is not sufficient.

    Thread B reads the flag (clear), then blocks acquiring the serialization
    lock. While it waits, thread A takes a fatal and poisons the connection.
    Without a second check *after* the lock is acquired, B would then execute on
    an instance that died while it waited.

    Deterministic by construction — B is released only once A has poisoned. A
    sleep-based version would pass on a fast machine with the race still
    present, which is worse than having no test.
    """
    root = _FakeRoot()
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]

    passed_first_check = threading.Event()
    poisoned = threading.Event()
    original = con._raise_if_invalidated
    calls = {"n": 0}

    def gated() -> None:
        calls["n"] += 1
        original()
        if calls["n"] == 1:
            # B has cleared the pre-lock check; hand over to A.
            passed_first_check.set()
            poisoned.wait(timeout=5)

    con._raise_if_invalidated = gated  # type: ignore[method-assign]

    result: dict[str, BaseException | None] = {"error": None}

    def worker_b() -> None:
        try:
            con.execute("SELECT 1")
        except BaseException as exc:  # noqa: BLE001
            result["error"] = exc

    thread_b = threading.Thread(target=worker_b)
    thread_b.start()
    assert passed_first_check.wait(timeout=5)
    con.poison("thread A hit a fatal while B was queued")
    poisoned.set()
    thread_b.join(timeout=5)

    assert isinstance(result["error"], DatabaseInvalidatedError)
    assert root.calls == [], f"queued thread reached DuckDB: {root.calls}"


@pytest.mark.unit
def test_close_still_works_after_poisoning() -> None:
    """Closing a dead instance is exactly what must still work — it releases the
    single-writer file lock, without which the next open fails too."""
    root = _FakeRoot()
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]
    con.poison("simulated fatal")

    con.close()

    assert "close()" in root.calls


@pytest.mark.unit
def test_atomic_rollback_failure_does_not_replace_the_original_exception() -> None:
    """Recording why a block failed must never become the reported failure.

    The failure is a **non**-``duckdb.Error`` on purpose: the pre-existing code
    caught only ``duckdb.Error`` there, so anything else — a poisoned
    connection's ``DatabaseInvalidatedError``, a wrapper's ``RuntimeError`` —
    propagated and replaced the exception the caller was actually reporting.
    """
    root = _FakeRoot(rollback_error=RuntimeError("connection went away"))
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]

    sentinel = ValueError("the real problem")
    with pytest.raises(ValueError) as excinfo:
        with atomic(con):
            raise sentinel

    assert excinfo.value is sentinel
    # The rollback's own failure survives as evidence rather than as the error.
    notes = getattr(excinfo.value, "__notes__", [])
    assert any("rollback also failed" in note for note in notes), notes
    assert any("RuntimeError" in note for note in notes), notes


@pytest.mark.unit
def test_uncertain_transaction_state_poisons_the_connection() -> None:
    """A connection whose transaction state we cannot name is not safe to reuse,
    whatever the original error was.

    Note the block fails with an ordinary ``ValueError`` — nothing here is a
    DuckDB fatal. The poisoning is driven purely by the rollback having failed,
    which is why ``classify_duckdb_error`` takes that as an explicit argument
    rather than trying to sniff it from a message.
    """
    root = _FakeRoot(rollback_error=RuntimeError("rollback lost"))
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        with atomic(con):
            raise ValueError("ordinary failure")

    assert con.is_invalidated is True


@pytest.mark.unit
def test_atomic_refuses_to_open_a_block_on_a_poisoned_connection() -> None:
    """The entry-side defensive ROLLBACK is a deliberate fail-fast.

    It is caught narrowly (``duckdb.Error``), so a poisoned connection's
    ``DatabaseInvalidatedError`` escapes and the block never opens — refusing to
    start a transaction on a dead instance. Widening that catch to ``Exception``
    would silently swallow this and let the block proceed.
    """
    root = _FakeRoot()
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]
    con.poison("earlier fatal")
    entered = False

    with pytest.raises(DatabaseInvalidatedError):
        with atomic(con):
            entered = True

    assert entered is False
    assert root.calls == []


@pytest.mark.unit
def test_an_unrelated_fatal_being_handled_does_not_poison_this_connection() -> None:
    """Regression for cross-connection poisoning via implicit exception chaining.

    Python sets ``__context__`` to whatever exception is currently being
    handled. So a benign error on connection B, raised while connection A's
    fatal is being handled, carries A's fatal in its chain. A guard that walked
    that chain would poison B — and in production B is the GLOBAL database,
    poisoned while recording why the PROJECT database died. Recording the
    diagnosis would destroy the database holding it.

    The guard therefore classifies only the exception it actually caught.
    """
    project = ThreadSafeConnection(_FakeRoot(fatal_on="INSERT"))  # type: ignore[arg-type]
    global_con = ThreadSafeConnection(_FakeRoot())  # type: ignore[arg-type]

    try:
        project.execute("INSERT INTO curated.feature VALUES (1)")
    except DatabaseInvalidatedError:
        # Inside the handler — exactly where the orchestrator records failures.
        assert project.is_invalidated is True
        global_con.execute("UPDATE tasks SET status = 'failed'")
        assert global_con.is_invalidated is False, (
            "the global connection was poisoned by an unrelated project fatal"
        )
    else:  # pragma: no cover - the fatal must fire
        pytest.fail("expected DatabaseInvalidatedError")


@pytest.mark.unit
def test_rollback_with_no_active_transaction_does_not_poison() -> None:
    """ "The rollback raised" is not "the transaction state is unknown".

    A nested ``atomic()`` block, or DuckDB's own auto-abort, can resolve the
    transaction before the outer block rolls back — so the outer ROLLBACK
    reports "no transaction is active". That state is perfectly well known;
    treating it as uncertain would poison a healthy connection on every nested
    failure.
    """
    root = _FakeRoot(
        rollback_error=connection.duckdb.TransactionException(
            "TransactionContext Error: cannot rollback - no transaction is active"
        )
    )
    con = ThreadSafeConnection(root)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        with atomic(con):
            raise ValueError("ordinary failure")

    assert con.is_invalidated is False
