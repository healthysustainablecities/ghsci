"""Which storage backends the contract tier runs against.

The contract suite is the conformance suite: it asserts behaviour of the ports in
``ghsci/storage/interfaces/``, not of any one adapter. Binding it to a single
adapter meant "the contracts pass" and "DuckDB passes" were the same statement,
so a second adapter would have had nothing to be checked against — and the
config switch that selects one (``StorageSettings.backend``) would have been a
promise no test kept.

Adding a backend is one entry in ``CONTRACT_BACKENDS`` plus one branch in
``open_backend``. Everything else — 727 contract tests — comes along.

An adapter that needs a service the machine does not have SKIPS rather than
fails: a contributor without a PostGIS server still gets a meaningful contract
run, and CI decides coverage by what it provisions. A skip is visible in the
summary; a silently-absent parameter is not.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from ghsci.settings import DeploymentConfig

# The backends every contract test is parametrised over. Test ids gain a
# ``[duckdb]``-style suffix, which is how a run states what it actually covered.
CONTRACT_BACKENDS: tuple[str, ...] = ("duckdb", "postgres")

# A Postgres leg needs a live server, which not every machine has. The DSN comes
# from the environment rather than being discovered, so the same gate works for a
# developer's local cluster, a CI service container, and a testcontainers fixture
# — the mechanism is the caller's business, the presence of a DSN is ours.
#
# Locally, anything that speaks PostGIS will do. Postgres.app ships it; so does
# `docker run postgis/postgis`. Pin the image or cluster to the version you intend
# to deploy rather than whatever is newest: an adapter proven against one major is
# not proven against another.
POSTGRES_DSN_ENV = "GHSCI_TEST_POSTGRES_DSN"


@contextmanager
def open_backend(kind: str, tmp_path: Path | Any) -> Iterator[Any]:
    """Yield a fresh, function-scoped backend of ``kind``, closed on exit.

    Per ADR 0001 this is a real backend over temp storage, never an in-memory
    fake: a fake proves the fake conforms.
    """
    if kind == "duckdb":
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend
        finally:
            backend.close()
        return

    if kind == "postgres":
        dsn = os.environ.get(POSTGRES_DSN_ENV)
        if not dsn:
            pytest.skip(
                f"{POSTGRES_DSN_ENV} is not set, so the Postgres contract leg "
                "cannot run; export a DSN for a PostGIS-enabled database to "
                "include it"
            )
        try:
            from ghsci_server.storage_postgres import PostgresBackend
        except ImportError:
            # The state before the adapter existed at all. A skip rather than an
            # error on purpose: the COUNT of skips is the remaining work, and a
            # suite that errors instead cannot be run at all while it is being
            # built.
            pytest.skip(
                "the Postgres storage adapter is not importable "
                "(ghsci_server.storage_postgres.PostgresBackend)"
            )
        backend = PostgresBackend(dsn=dsn, schema=_unique_schema(tmp_path))
        try:
            yield backend
        finally:
            # Drop before close: the schemas are this test's, in the way a
            # per-test DuckDB file is, and leaving them behind would fill a
            # shared server one test at a time.
            try:
                backend.drop_schemas()
            finally:
                backend.close()
        return

    pytest.skip(f"no test harness for storage backend {kind!r}")


def _unique_schema(tmp_path: Path | Any) -> str:
    """A per-test schema name, so a shared server isolates tests the way a
    per-test temp file does for an embedded one.

    Derived from the test's own tmp_path, which pytest already guarantees unique,
    rather than a counter or a random value — the same test re-run gets a name
    that says which test it belongs to when one is left behind.
    """
    return (
        "ghsci_test_"
        + hashlib.sha1(  # noqa: S324 - a name, not a secret
            str(tmp_path).encode()
        ).hexdigest()[:16]
    )
