"""Drop the Postgres schemas that killed test runs left behind.

Every Postgres test builds its own schemas and drops them in its teardown. A run
that is killed (a terminated xdist worker, a SIGKILL, a power cut) never reaches
the teardown, so its schemas stay for good, four per test, until something removes
them. ``sweep`` is that something: ``tests/conftest.py`` calls it once at the start
of every run, and ``make clean-test-schemas`` calls it by hand.
"""

from __future__ import annotations

import os
import re

import psycopg
from psycopg import sql

from tests._support.backends import POSTGRES_DSN_ENV

# Exactly the names the fixtures generate, and nothing else:
#   ghsci_test_<16 hex>            tests/_support/backends._unique_schema
#   ghsci_<tag>_<worker>_<digits>  the per-test schemas of the integration tests
# each with the three siblings the adapter derives from it. Persistent fixtures
# (`ghsci_cert_*`, which the performance certification keeps on purpose) have no
# worker token, so they never match.
_ORPHAN = re.compile(
    r"ghsci_(?:test_[0-9a-f]{16}|[a-z]+_(?:main|gw[0-9]+)_[0-9]{1,8})"
    r"(?:_catalog|_curated|_serving)?"
)


def is_test_schema(name: str) -> bool:
    return _ORPHAN.fullmatch(name) is not None


def sweep(dsn: str) -> int | None:
    """Drop every test schema in the database ``dsn`` names; returns how many.

    ``None``, with nothing touched, while any other connection is open on the
    database: a live run's schemas are in use and look exactly like leftovers. A
    live backend keeps a pooled connection open (``min_size`` defaults to 1), so
    with none open everything that matches was left behind.

    One statement per transaction: a single drop already holds a lock per object
    it removes, and a few hundred schemas in one transaction would overrun the
    lock table.
    """
    with psycopg.connect(dsn, autocommit=True) as conn:
        busy = conn.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
        ).fetchone()
        if busy is None or busy[0]:
            return None
        names = sorted(
            name
            for (name,) in conn.execute("SELECT nspname FROM pg_namespace")
            if is_test_schema(name)
        )
        for name in names:
            conn.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name))
            )
        return len(names)


def main() -> int:
    # Importing the conftest adopts the local test database when the variable is
    # unset, the same way a test run does.
    import tests.conftest  # noqa: F401

    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        print(f"{POSTGRES_DSN_ENV} is not set and no local test database answers")
        return 1
    swept = sweep(dsn)
    if swept is None:
        print("another connection is open on the test database: nothing swept")
        return 1
    print(f"swept {swept} orphaned test schemas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
