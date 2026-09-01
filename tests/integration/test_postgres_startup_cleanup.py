"""A failed backend startup leaves no server connections behind.

`PostgresBackend.__init__` opens the pool and the liveness connection before it
bootstraps; a bootstrap failure (checksum drift is the realistic one — an
edited applied migration) used to leak both. A crash-looping startup then eats
`max_size + 1` server connections per attempt until the server refuses logins.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

import psycopg  # noqa: E402

from ghsci.storage._migrations import MigrationChecksumMismatch  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

_APP_NAME = "ghsci-crashloop-test"


def _count_named_connections(dsn: str) -> int:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name LIKE %s",
            (f"{_APP_NAME}%",),
        ).fetchone()
    assert row is not None
    return int(row[0])


def test_a_bootstrap_failure_closes_the_pool_and_liveness(tmp_path: Any) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_boot_{worker}_{abs(hash(str(tmp_path))) % 10**8}"

    first = PostgresBackend(dsn=dsn, schema=schema)
    try:
        # Corrupt the applied-migration ledger so the next bootstrap of the
        # same schema fails checksum verification.
        with first._connections.connection() as conn:  # noqa: SLF001 - test rig
            conn.execute(
                "UPDATE _migration SET checksum = 'not-the-real-checksum' "
                "WHERE name = '0001_orchestration.sql'"
            )

        assert _count_named_connections(dsn) == 0
        with pytest.raises(MigrationChecksumMismatch):
            PostgresBackend(
                dsn=dsn, schema=schema, application_name=_APP_NAME, max_size=3
            )
        # Pool connections carry _APP_NAME, the liveness one _APP_NAME-liveness;
        # both gone means __init__ cleaned up after the failure.
        assert _count_named_connections(dsn) == 0
    finally:
        first.drop_schemas()
        first.close()
