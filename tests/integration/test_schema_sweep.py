"""The sweep against a real Postgres: it drops what killed runs leave behind,
spares everything else, and stands down while the database is in use.

Runs in a database of its own, never ``ghsci_test`` itself: that one is shared with
whatever else is testing at the moment, and the sweep's whole point is to remove
schemas from it.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from tests._support.backends import POSTGRES_DSN_ENV
from tests._support.schema_sweep import sweep

pytestmark = pytest.mark.integration

_ORPHANS = [
    "ghsci_test_0123456789abcdef",
    "ghsci_test_0123456789abcdef_catalog",
    "ghsci_test_0123456789abcdef_curated",
    "ghsci_test_0123456789abcdef_serving",
    "ghsci_be_gw3_12345678",
]
_SPARED = ["ghsci_cert_medium", "ghsci_cert_medium_curated", "bystander"]


@pytest.fixture
def database() -> Iterator[str]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    # A random name, not the xdist worker's: two runs on one cluster both have a
    # `gw0`, and the teardown's WITH (FORCE) would end the other's connections.
    name = f"ghsci_sweep_{uuid4().hex[:12]}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        yield psycopg.conninfo.make_conninfo(dsn, dbname=name)
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _create(conn: psycopg.Connection, names: list[str]) -> None:
    for name in names:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        # Something for CASCADE to remove.
        conn.execute(sql.SQL("CREATE TABLE {}.t (i int)").format(sql.Identifier(name)))


def _schemas(conn: psycopg.Connection) -> set[str]:
    return {name for (name,) in conn.execute("SELECT nspname FROM pg_namespace")}


def test_the_sweep_drops_what_killed_runs_leave_and_nothing_else(database: str) -> None:
    with psycopg.connect(database, autocommit=True) as conn:
        _create(conn, _ORPHANS + _SPARED)

    assert sweep(database) == len(_ORPHANS)

    with psycopg.connect(database, autocommit=True) as conn:
        left = _schemas(conn)
    assert not left & set(_ORPHANS)
    assert set(_SPARED) <= left


def test_the_sweep_stands_down_while_the_database_is_in_use(database: str) -> None:
    """A run in progress holds a connection, and its schemas look exactly like
    leftovers; dropping them would fail that run's tests."""
    with psycopg.connect(database, autocommit=True) as live:
        _create(live, _ORPHANS)

        assert sweep(database) is None

        assert set(_ORPHANS) <= _schemas(live)
