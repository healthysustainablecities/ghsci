"""The Postgres adapter's global repositories, against a real server.

These live here rather than in the contract tier for a reason worth stating: the
contract suite reaches every repository through a project, and `project_config`
is the slice the adapter has not built yet — so `tests/contract` currently skips
past `project_layers_manifest` without exercising it at all. This file drives them directly so the slice that exists is actually
covered, and it becomes redundant (and should be deleted) once the contract leg
runs green against Postgres.

Behaviour is asserted against what the DuckDB adapter does, because ADR 0007
invariant 1 says the editions differ in HOW, not in WHAT.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.storage.ids import (  # noqa: E402
    ConfigSnapshotId,
    ProjectId,
    new_row_id,
)
from ghsci.testing import make_project_config  # noqa: E402
from tests._support.backends import (  # noqa: E402
    POSTGRES_DSN_ENV,
)

_T0 = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_be_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def _project(backend: Any) -> tuple[ProjectId, ConfigSnapshotId]:
    """A project and its first snapshot, through the port.

    This used to insert both rows with raw SQL because `project_config` did not
    exist. It does now, so the helper goes through it — a test still writing its
    own SQL once there is a port for it pins a shape the adapter no longer has.

    The codename comes from the TAIL of the id, not the head. Row ids are UUIDv7,
    whose leading 48 bits are a millisecond timestamp, so two projects made in one
    test share that prefix and collide on ux_projects_owner_codename.
    """
    pid = ProjectId(new_row_id())
    config = make_project_config(codename=f"atlas-{str(pid)[-12:]}")
    backend.project_config.save_intent(pid, config)
    snapshot = backend.project_config.create_snapshot(
        pid, config, source="api", code_version="ghsci/0.1.0"
    )
    return pid, snapshot.id


# ---- bootstrap ------------------------------------------------------


def test_opening_a_backend_twice_does_not_reapply_the_migrations(backend: Any) -> None:
    """The ledger, not `CREATE ... IF NOT EXISTS` everywhere. A second open of
    the same deployment — a second API worker starting — must find the schema
    already there and leave it alone."""
    with backend._connections.connection() as conn:
        applied = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM _migration ORDER BY name"
            ).fetchall()
        ]

    assert applied == [
        "0001_orchestration.sql",
        "0002_project.sql",
        "0003_feature_pagination.sql",
        "0004_drop_unused_ingestion_run_indexes.sql",
        "0005_run_launcher_lock.sql",
        "0006_rls_roles_policies.sql",
        "0007_snapshot_version_unique.sql",
        "0008_drop_dataset_preset.sql",
        "0009_indicator_result_generations.sql",
        "0010_provenance_side_tables.sql",
        "0011_partition_curated_by_project.sql",
        "0012_index_fillfactor.sql",
        "0013_partition_autovacuum.sql",
        "0014_indicator_result_without_feature_fk.sql",
        "0015_scoped_partition_statistics.sql",
        "0016_current_cell_key_unique.sql",
        "0017_pin_implicit_draft_aggregation.sql",
        "0018_pin_implicit_draft_defaults.sql",
        "0019_grid_pyramid.sql",
        "0020_scrub_gtfs_secret.sql",
        "0021_loader_artifact_proof.sql",
        "0022_partition_access.sql",
        "0023_scoped_partition_creation.sql",
        "0024_runtime_maintenance.sql",
        "0025_pin_legacy_defaults.sql",
    ]


def test_unqualified_names_resolve_across_every_schema(backend: Any) -> None:
    """One `search_path` covering the deployment's four schemas plus PostGIS's.
    The last entry is resolved from the server rather than assumed to be
    `public`: `geometry` lives wherever the extension was installed, and without
    it the project migration cannot even be applied."""
    with backend._connections.connection() as conn:
        for table in ("projects", "feature", "feature_v"):
            conn.execute(f"SELECT 1 FROM {table} LIMIT 0")  # noqa: S608


# ---- layers manifest ------------------------------------------------


def test_the_manifest_upserts_per_version_and_reads_the_newest(backend: Any) -> None:
    pid, _ = _project(backend)
    assert backend.project_layers_manifest.get(pid) is None

    backend.project_layers_manifest.put(
        project_id=pid, version="v1", manifest_json={"layers": ["a"]}
    )
    backend.project_layers_manifest.put(
        project_id=pid, version="v1", manifest_json={"layers": ["a", "b"]}
    )

    assert backend.project_layers_manifest.get(pid) == {"layers": ["a", "b"]}

    backend.project_layers_manifest.delete(pid)
    assert backend.project_layers_manifest.get(pid) is None


# ---- session guards ---------------------------------------------------


def _guarded_backend(tmp_path: Any, **kwargs: Any) -> Any:
    """A backend with explicit session settings, named like the `backend`
    fixture so parallel workers do not collide on one schema."""
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_guard_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    return PostgresBackend(dsn=dsn, schema=schema, **kwargs)


def test_every_pooled_connection_carries_the_session_guards(tmp_path: Any) -> None:
    """Set once per physical connection in `configure`, not per checkout.

    `application_name` is what makes a connection attributable in
    `pg_stat_activity` — without it every session in a shared cluster reads as
    an anonymous client. `idle_in_transaction_session_timeout` is the one that
    prevents an abandoned transaction from pinning the oldest xmin and quietly
    stopping autovacuum database-wide; a pool would otherwise keep that
    connection alive indefinitely.
    """
    handle = _guarded_backend(
        tmp_path,
        application_name="ghsci-test",
        idle_in_transaction_timeout_s=120,
        statement_timeout_s=7,
    )
    try:
        with handle._connections.connection() as conn:
            settings = dict(
                conn.execute(
                    "SELECT name, setting FROM pg_settings WHERE name IN "
                    "('application_name', 'idle_in_transaction_session_timeout', "
                    "'statement_timeout')"
                ).fetchall()
            )
        assert settings["application_name"] == "ghsci-test"
        assert settings["idle_in_transaction_session_timeout"] == "120000"
        assert settings["statement_timeout"] == "7000"
    finally:
        handle.drop_schemas()
        handle.close()


def test_statement_timeout_defaults_to_off(tmp_path: Any) -> None:
    """A curated apply legitimately runs for minutes on a metro-scale city, so
    the default must not be a limit that would kill one."""
    handle = _guarded_backend(tmp_path)
    try:
        with handle._connections.connection() as conn:
            (value,) = conn.execute("SHOW statement_timeout").fetchone()
        assert value == "0"
    finally:
        handle.drop_schemas()
        handle.close()


def test_an_apply_worker_takes_the_batch_statement_ceiling(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """A worker's runaway statement must fail promptly. Under the API pool's
    no-limit default a London re-run spent 98 minutes in one query."""
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci.settings import DeploymentConfig
    from ghsci_server import open_postgres_backend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_role_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    deployment = DeploymentConfig.model_validate(
        {"storage": {"backend": "postgres", "dsn": dsn, "schema_name": schema}}
    )
    monkeypatch.setenv("GHSCI_PROCESS_ROLE", "worker")
    handle: Any = open_postgres_backend(deployment)
    try:
        with handle._connections.connection() as conn:
            (value,) = conn.execute("SHOW statement_timeout").fetchone()
        assert value == "30min"
    finally:
        handle.drop_schemas()
        handle.close()


def test_the_first_pooled_connection_decodes_enums_in_binary(backend: Any) -> None:
    """Enum OIDs are discovered on the setup connection BEFORE the pool opens,
    so the very first pooled connection has the text loaders registered. The
    prior ordering discovered them after bootstrap-through-the-pool and called
    pool.check(), which does not reconfigure healthy connections — a binary
    cursor then read enum columns as raw bytes."""
    with backend._connections.connection() as conn:
        with conn.cursor(binary=True) as cur:
            row = cur.execute("SELECT 'pending'::run_status").fetchone()
    assert row is not None
    assert row[0] == "pending"
    assert isinstance(row[0], str), f"binary enum decoded as {type(row[0])!r}"
