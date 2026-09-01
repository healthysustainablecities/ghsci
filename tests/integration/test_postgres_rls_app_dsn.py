"""The dual-DSN wiring, through the REAL pool on the `ghsci_app` role.

`test_postgres_rls.py` proves the policies with a raw `SET ROLE` connection;
this proves the adapter plumbing: a backend built with `app_dsn` pointing at
the runtime role bootstraps on the privileged DSN, pools on the app DSN, and
the `ghsci.principal` binding in `connection()` is what scopes every read.

Gated on its own env var because the app role needs a password + pg_hba entry
the plain scratch cluster does not have by default:

    CREATE ROLE ... / migration 0006 creates ghsci_app; then once per cluster:
    ALTER ROLE ghsci_app PASSWORD 'ghsci_app';
    export GHSCI_TEST_POSTGRES_APP_DSN="postgresql://ghsci_app:ghsci_app@127.0.0.1:5432/ghsci_test"

Read-path isolation only: system-context paths (deletion reconciler, orphan
sweeps) have no principal and are unsupported under app_dsn until the
system-principal design lands (v2 README §11.G).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

import psycopg  # noqa: E402

from ghsci.principal import acting_as  # noqa: E402
from ghsci.storage.ids import ProjectId, new_row_id  # noqa: E402
from ghsci.testing import make_project_config  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

APP_DSN_ENV = "GHSCI_TEST_POSTGRES_APP_DSN"

ALICE = str(uuid4())
BOB = str(uuid4())


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    app_dsn = os.environ.get(APP_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    if not app_dsn:
        pytest.skip(
            f"{APP_DSN_ENV} is not set; give ghsci_app a password and export "
            "an app-role DSN to run the dual-DSN leg"
        )
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_appdsn_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema, app_dsn=app_dsn)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def _seed_owned_project(backend: Any, owner: str) -> ProjectId:
    """Registration as it happens live: port writes under the requesting
    principal (fail-closed refuses principal-less writes through the app
    pool), then the privileged owner stamp."""
    dsn = os.environ[POSTGRES_DSN_ENV]
    pid = ProjectId(new_row_id())
    config = make_project_config(codename=f"appdsn-{str(pid)[-12:]}")
    with acting_as(owner):
        backend.project_config.save_intent(pid, config)
        backend.project_config.create_snapshot(
            pid, config, source="api", code_version="t"
        )
    with psycopg.connect(dsn) as conn:
        conn.execute(
            f"UPDATE {backend._connections.names['global']}.projects "  # noqa: SLF001
            "SET owner_id = %s WHERE id = %s",
            (owner, pid),
        )
        conn.commit()
    return pid


def test_the_pool_runs_as_the_app_role_and_scopes_by_principal(
    backend: Any,
) -> None:
    alice_pid = _seed_owned_project(backend, ALICE)
    _seed_owned_project(backend, BOB)

    # No principal bound: fail-closed — the pool sees nothing at all.
    assert backend.project_config.list_projects() == []

    with acting_as(ALICE):
        listed = backend.project_config.list_projects()
        assert [p.id for p in listed] == [alice_pid]
    with acting_as(BOB):
        assert all(p.id != alice_pid for p in backend.project_config.list_projects())


def test_writes_through_the_pool_carry_the_principal(backend: Any) -> None:
    """save_intent under a principal creates a row that principal can read
    back — the transaction-local GUC binding covers writes, not just reads."""
    pid = ProjectId(new_row_id())
    config = make_project_config(codename=f"appwrite-{str(pid)[-12:]}")
    with acting_as(ALICE):
        backend.project_config.save_intent(pid, config)
        # Unowned rows are visible to any authenticated principal (the
        # adoption rule): the row just written is readable in-context.
        assert backend.project_config.get_project(pid).id == pid
    # ...and invisible to the principal-less pool.
    assert backend.project_config.list_projects() == []
