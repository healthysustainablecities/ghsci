"""Tier 2 — `open_connection` maps a DuckDB lock IOException to a typed 409.

A conflicting single-writer lock (an orphaned apply worker still holding the DB)
must surface as the typed, retryable ``DbLockedError`` (→ RFC 9457 409 ``db_locked``
via the generic StorageError handler) rather than a raw 500. Other IOExceptions
pass through unchanged. ``duckdb`` is reached via the connection module (not a
direct ``import duckdb``, which the TID251 lint rule bans outside storage/duckdb).
"""

from __future__ import annotations

from typing import Any

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import connection
from ghsci.storage.duckdb.connection import open_connection
from ghsci.storage.errors import DbLockedError

_IOException = connection.duckdb.IOException


def _deployment(tmp_path: Any) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


@pytest.mark.unit
def test_lock_ioexception_becomes_db_locked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise _IOException(
            'Could not set lock on file "x": Conflicting lock is held by PID 123'
        )

    monkeypatch.setattr(connection.duckdb, "connect", boom)
    with pytest.raises(DbLockedError):
        open_connection(tmp_path / "p.duckdb", deployment=_deployment(tmp_path))


@pytest.mark.unit
def test_other_ioexception_is_reraised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise _IOException("disk full")

    monkeypatch.setattr(connection.duckdb, "connect", boom)
    with pytest.raises(_IOException):
        open_connection(tmp_path / "p.duckdb", deployment=_deployment(tmp_path))


@pytest.mark.unit
def test_db_locked_error_is_a_409() -> None:
    err = DbLockedError("locked")
    assert err.status == 409
    assert err.code == "db_locked"


# --- classify_duckdb_error -------------------------------------------------
#
# Invalidation is something DuckDB ASSERTS, never something inferred from a
# symptom. These cases pin that narrowness in both directions: a real fatal must
# be caught however deeply it is wrapped, and a merely alarming message must not
# be. Getting this wrong in the permissive direction poisons healthy connections
# and fails applies that would have succeeded.

_ConstraintException = connection.duckdb.ConstraintException
_FatalException = connection.duckdb.FatalException


@pytest.mark.unit
def test_classify_plain_fatal_is_invalidated() -> None:
    assert connection.classify_duckdb_error(_FatalException("FATAL Error")) == (
        "invalidated"
    )


@pytest.mark.unit
def test_classify_walks_explicit_cause_chain() -> None:
    """``raise ... from`` — a fatal reaches the orchestrator wrapped in a
    loader's own exception, so only the outermost type is not enough."""
    try:
        try:
            raise _FatalException("FATAL Error: checkpoint failed")
        except _FatalException as inner:
            raise RuntimeError("loader failed") from inner
    except RuntimeError as outer:
        assert connection.classify_duckdb_error(outer) == "invalidated"


@pytest.mark.unit
def test_classify_walks_implicit_context_chain() -> None:
    """Implicit ``__context__`` — raised *during* handling, no ``from``."""
    try:
        try:
            raise _FatalException("FATAL Error: checkpoint failed")
        except _FatalException:
            raise RuntimeError("cleanup also failed")  # noqa: B904
    except RuntimeError as outer:
        assert connection.classify_duckdb_error(outer) == "invalidated"


@pytest.mark.unit
def test_classify_message_only_invalidation_without_a_duckdb_type() -> None:
    """The subprocess-relayed shape: a worker's fatal arrives as text."""
    exc = RuntimeError(
        "Error: database has been invalidated because of a previous fatal"
    )
    assert connection.classify_duckdb_error(exc) == "invalidated"


@pytest.mark.unit
def test_classify_lock_conflict_is_locked_not_invalidated() -> None:
    exc = _IOException("Could not set lock on file: Conflicting lock is held by PID 1")
    assert connection.classify_duckdb_error(exc) == "locked"


@pytest.mark.unit
def test_classify_invalidated_outranks_locked() -> None:
    """A fatal whose context mentions a lock must never be downgraded to a
    retryable 409 — that would hand the caller a "just retry" answer for a
    database that is dead."""
    try:
        try:
            raise _IOException("Conflicting lock is held")
        except _IOException:
            raise _FatalException("FATAL Error: instance is done")  # noqa: B904
    except _FatalException as outer:
        assert connection.classify_duckdb_error(outer) == "invalidated"


@pytest.mark.unit
def test_classify_geometry_message_alone_is_not_fatal() -> None:
    """The load-bearing negative case. "Unsupported geometry type" is also what
    an ordinary bad-input error says, so it must NOT by itself invalidate a
    connection — it is recorded as a subtype of an already-established fatal."""
    exc = _ConstraintException("Unsupported geometry type in legacy geometry")
    assert connection.classify_duckdb_error(exc) == "ordinary"


@pytest.mark.unit
def test_classify_constraint_error_is_ordinary() -> None:
    exc = _ConstraintException("Constraint Error: NOT NULL constraint failed")
    assert connection.classify_duckdb_error(exc) == "ordinary"


@pytest.mark.unit
def test_classify_uncertain_transaction_state_is_invalidated() -> None:
    """Passed by the caller — only ``atomic()`` knows a ROLLBACK failed."""
    exc = ValueError("something ordinary")
    assert connection.classify_duckdb_error(exc) == "ordinary"
    assert (
        connection.classify_duckdb_error(exc, transaction_state_uncertain=True)
        == "invalidated"
    )


@pytest.mark.unit
def test_classify_terminates_on_a_self_referential_chain() -> None:
    """Cycle guard: a malformed chain must not hang the failure path."""
    exc = RuntimeError("boom")
    exc.__cause__ = exc
    assert connection.classify_duckdb_error(exc) == "ordinary"


@pytest.mark.unit
def test_fatal_subtype_identifies_the_geometry_signature() -> None:
    exc = _FatalException(
        "FATAL Error: Failed to create checkpoint because of error: "
        "Unsupported geometry type in legacy geometry"
    )
    assert connection.fatal_subtype(exc) == "geometry_shredding_checkpoint"
    assert connection.fatal_subtype(_FatalException("FATAL Error: other")) is None


@pytest.mark.unit
def test_fatal_subtype_identifies_free_block_checkpoint_corruption() -> None:
    exc = _FatalException(
        "FATAL Error: Failed to create checkpoint because of error: "
        "Free block 105 is already registered"
    )
    assert connection.fatal_subtype(exc) == "free_block_checkpoint"


@pytest.mark.unit
def test_fatal_subtype_identifies_other_checkpoint_failures() -> None:
    exc = _FatalException(
        "FATAL Error: Failed to create checkpoint because of error: other"
    )
    assert connection.fatal_subtype(exc) == "checkpoint"
