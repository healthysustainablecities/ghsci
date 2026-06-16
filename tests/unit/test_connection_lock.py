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
