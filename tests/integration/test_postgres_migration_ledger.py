"""The Postgres migration ledger carries checksums, like every other runner.

The DuckDB and SQLite runners refuse to open a database whose ledger disagrees
with the files on disk (``MigrationChecksumMismatch``); until this change the
pg bootstrap kept a name-only ledger, so an edited applied migration opened
happily here while the embedded backends refused — the asymmetry a two-dialect
schema can least afford. These tests pin the three lifecycle moments: a fresh
bootstrap records checksums; a pre-checksum ledger (a deployment created
before the column existed) is stamped in place on its first upgraded boot;
and drift refuses to open with the shared exception type.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

import psycopg  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402
from psycopg.errors import InsufficientPrivilege  # noqa: E402

from ghsci.storage._migrations import (  # noqa: E402
    MigrationChecksumMismatch,
    discover_migrations,
)
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

_MIGRATION_DIR = (
    Path(__file__).resolve().parents[2] / "src/ghsci_server/storage_postgres/migrations"
)


@pytest.fixture
def dsn() -> str:
    value = os.environ.get(POSTGRES_DSN_ENV)
    if not value:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    return value


@pytest.fixture
def schema(tmp_path: Any) -> str:
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    return f"ghsci_ledger_{worker}_{abs(hash(str(tmp_path))) % 10**8}"


@pytest.fixture
def backend(dsn: str, schema: str) -> Iterator[Any]:
    from ghsci_server.storage_postgres import PostgresBackend

    handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        yield handle
    finally:
        handle.drop_schemas()


def _ledger(backend: Any) -> dict[str, str | None]:
    with backend._connections.connection() as conn:
        return {
            r[0]: r[1]
            for r in conn.execute("SELECT name, checksum FROM _migration").fetchall()
        }


def _expected() -> dict[str, str]:
    return {m.id: m.checksum for m in discover_migrations(_MIGRATION_DIR)}


def test_a_fresh_bootstrap_records_the_file_checksums(backend: Any) -> None:
    assert _ledger(backend) == _expected()


def test_a_pre_checksum_ledger_is_stamped_on_the_first_upgraded_boot(
    dsn: str, schema: str, backend: Any
) -> None:
    """A deployment bootstrapped before the checksum column existed has a
    name-only ledger. Its first boot on this code must stamp — not refuse —
    because forward-only discipline makes "current file bytes = applied
    bytes" the correct assumption for that one upgrade."""
    from ghsci_server.storage_postgres import PostgresBackend

    with backend._connections.connection() as conn:
        conn.execute("ALTER TABLE _migration DROP COLUMN checksum")

    second = PostgresBackend(dsn=dsn, schema=schema)
    try:
        assert _ledger(second) == _expected()
    finally:
        second.close()


def test_checksum_drift_refuses_to_open(dsn: str, schema: str, backend: Any) -> None:
    """An applied migration whose recorded bytes disagree with the file on
    disk must refuse the open with the SAME exception type the embedded
    backends raise — drift is drift, whichever engine noticed it."""
    from ghsci_server.storage_postgres import PostgresBackend

    with backend._connections.connection() as conn:
        conn.execute(
            "UPDATE _migration SET checksum = 'not-the-applied-bytes' "
            "WHERE name = '0002_project.sql'"
        )

    with pytest.raises(MigrationChecksumMismatch) as excinfo:
        PostgresBackend(dsn=dsn, schema=schema)
    assert excinfo.value.migration_id == "0002_project.sql"


def test_the_raw_template_is_what_gets_hashed() -> None:
    """Checksums must be deployment-independent: hash the ``@schema@``
    template text, never the rendered SQL — two deployments of one release
    must record identical checksums."""
    migrations = discover_migrations(_MIGRATION_DIR)
    assert any("@catalog@" in m.sql or "@global@" in m.sql for m in migrations), (
        "expected the raw templates to contain schema tokens; if rendering "
        "moved before hashing, checksums became per-deployment"
    )


def test_a_migrator_without_createrole_bootstraps_a_provisioned_cluster(
    dsn: str, schema: str
) -> None:
    """0006's header promises role provisioning "stays a deploy step", and its
    body then runs `CREATE ROLE ghsci_app` unconditionally. Postgres checks the
    CREATEROLE privilege BEFORE existence, so a least-privileged migrator got
    42501 — which 0006 does not catch — even on a cluster where the role was
    already there. That made the header's own contract unfollowable: every
    deployment had to hand the migrator CREATEROLE. 0006 is checksum-locked
    history and runs before any later migration could help, so the RUNNER drops
    the block once the role exists.

    The migrator here is a real NOCREATEROLE role, entered through
    `options=-c role=...` so no password or `pg_hba` entry is needed, and the
    premise is asserted rather than assumed: the session must genuinely be
    unable to create a role.
    """
    from ghsci_server.storage_postgres import PostgresBackend

    admin = psycopg.connect(dsn, autocommit=True)
    privileged = admin.execute(
        "SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = CURRENT_USER"
    ).fetchone()
    if not (privileged and privileged[0]):
        admin.close()
        pytest.skip("the test DSN role cannot provision roles")

    # Out of band, exactly as a deployment would: the role exists before
    # bootstrap ever runs, and nothing in the migration path created it.
    admin.execute(
        "DO $$ BEGIN CREATE ROLE ghsci_app NOSUPERUSER NOCREATEDB NOCREATEROLE "
        "NOBYPASSRLS LOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    role = f"ghsci_nocreate_{schema.rsplit('_', 1)[-1]}"
    admin.execute(
        f'CREATE ROLE "{role}" NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOLOGIN'
    )
    try:
        database = admin.execute("SELECT current_database()").fetchone()
        assert database is not None
        admin.execute(f'GRANT CREATE ON DATABASE "{database[0]}" TO "{role}"')

        migrator_dsn = make_conninfo(dsn, options=f"-c role={role}")

        premise = psycopg.connect(migrator_dsn)
        try:
            with pytest.raises(InsufficientPrivilege):
                premise.execute("CREATE ROLE ghsci_should_not_exist NOLOGIN")
        finally:
            premise.close()

        backend = PostgresBackend(dsn=migrator_dsn, schema=schema)
        try:
            assert _ledger(backend) == _expected()
            # The rest of 0006 ran: dropping the CREATE ROLE block must not
            # cost the grants that make `ghsci_app` a usable runtime role.
            with backend._connections.connection() as conn:
                granted = conn.execute(
                    "SELECT has_schema_privilege('ghsci_app', %s, 'USAGE')",
                    (schema,),
                ).fetchone()
            assert granted is not None and granted[0]
        finally:
            backend.drop_schemas()
            backend.close()
    finally:
        admin.execute(f'DROP OWNED BY "{role}"')
        admin.execute(f'DROP ROLE "{role}"')
        admin.close()
