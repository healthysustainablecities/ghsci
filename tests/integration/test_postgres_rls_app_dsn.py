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


from ghsci.principal import acting_as  # noqa: E402
from ghsci.settings import DeploymentConfig  # noqa: E402
from ghsci.storage.ids import ProjectId, new_row_id  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402
from tests._support.grid import write_grid, write_layer  # noqa: E402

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
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    handle = PostgresBackend(
        dsn=dsn, schema=schema, app_dsn=app_dsn, deployment=deployment
    )
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def _seed_owned_project(backend: Any, owner: str) -> ProjectId:
    """A project anchored for `owner` with one layers manifest, both written
    on the privileged DSN — anchors are a maintenance write, never the app
    pool's (spec D3)."""
    from datetime import UTC, datetime

    from ghsci.storage.interfaces.project_config import ProjectRecord
    from ghsci_server.storage_postgres import PostgresBackend

    pid = ProjectId(new_row_id())
    maintenance = PostgresBackend(
        dsn=os.environ[POSTGRES_DSN_ENV],
        schema=backend._connections.names["global"],  # noqa: SLF001
    )
    try:
        maintenance.project_anchor.ensure(
            ProjectRecord(
                id=pid,
                codename=f"appdsn-{str(pid)[-12:]}",
                name="App DSN",
                created_at=datetime.now(UTC),
                owner_id=owner,
            )
        )
        maintenance.project_layers_manifest.put(
            project_id=pid, version="v1", manifest_json={"owner": owner}
        )
    finally:
        maintenance.close()
    return pid


def test_the_pool_runs_as_the_app_role_and_scopes_by_principal(
    backend: Any,
) -> None:
    alice_pid = _seed_owned_project(backend, ALICE)
    bob_pid = _seed_owned_project(backend, BOB)

    # No principal bound: fail-closed — the pool sees nothing at all.
    assert backend.project_layers_manifest.get(alice_pid) is None

    with acting_as(ALICE):
        assert backend.project_layers_manifest.get(alice_pid) == {"owner": ALICE}
        assert backend.project_layers_manifest.get(bob_pid) is None
    with acting_as(BOB):
        assert backend.project_layers_manifest.get(alice_pid) is None


def test_prune_removes_nothing_from_a_project_the_user_cannot_see(
    backend: Any,
) -> None:
    """The policies hide the rows without an error, so no row does not mean that
    no row names the files."""
    pid = _seed_owned_project(backend, ALICE)
    with acting_as(ALICE):
        project = backend.open_project_backend(pid)
        a, _ = write_grid(project, {"a": (0, 0), "b": (0, 1)}).values()
        write_layer(project, "k", {a: 1.0})
    layers = project.grid_layers

    assert layers.prune(()) == 0  # no user
    with acting_as(BOB):
        assert layers.prune(()) == 0

    with acting_as(ALICE):
        assert layers.values("k") == {a: 1.0}
