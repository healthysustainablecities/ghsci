"""Tier 4 — the previous release keeps working after a newer one migrated.

A run's worker checks the migration ledger instead of migrating. It used to demand
exactly its own release's migrations, so after a rollback the site came back and
every run failed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("psycopg")

from ghsci.storage._migrations import MigrationError
from ghsci_server.storage_postgres import PostgresBackend
from tests._support.backends import open_backend


def _worker_opens(owner) -> None:
    PostgresBackend(
        dsn=owner._connections._dsn,
        schema=owner._connections.names["global"],
        migrate_on_start=False,
    ).close()


def _record(owner, name: str) -> None:
    with owner._connections.connection() as conn:
        conn.execute(
            "INSERT INTO _migration (name, checksum) VALUES (%s, 'x')", (name,)
        )


@pytest.fixture
def owner(tmp_path: Path):
    with open_backend("postgres", tmp_path) as backend:
        yield backend


def test_a_worker_accepts_a_migration_from_a_newer_release(owner) -> None:
    _record(owner, "9999_from_a_newer_release.sql")
    _worker_opens(owner)


def test_a_worker_refuses_a_history_that_is_not_its_own(owner) -> None:
    _record(owner, "0001_not_ours.sql")
    with pytest.raises(MigrationError, match="0001_not_ours.sql"):
        _worker_opens(owner)


def test_a_worker_refuses_a_database_behind_its_release(owner) -> None:
    with owner._connections.connection() as conn:
        last = conn.execute(
            "DELETE FROM _migration WHERE name = "
            "(SELECT max(name) FROM _migration) RETURNING name"
        ).fetchone()[0]
    with pytest.raises(MigrationError, match=last):
        _worker_opens(owner)
