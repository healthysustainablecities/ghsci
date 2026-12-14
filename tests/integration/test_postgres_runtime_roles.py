"""Real non-owner logins: runtime startup, lifecycle and cross-tenant maintenance."""

import os
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("psycopg")
import psycopg

from ghsci.principal import acting_as
from ghsci_server.storage_postgres import PostgresBackend
from tests._support.backends import open_backend, open_project
from tests._support.workflow_plane import make_control_plane


@pytest.fixture
def roles(tmp_path: Path):
    app_dsn = os.environ.get("GHSCI_TEST_POSTGRES_APP_DSN")
    maintenance_dsn = os.environ.get("GHSCI_TEST_POSTGRES_MAINTENANCE_DSN")
    if not app_dsn or not maintenance_dsn:
        if os.environ.get("GHSCI_REQUIRE_POSTGRES_MAINTENANCE_DSN") == "1":
            pytest.fail("Both restricted PostgreSQL test DSNs are required")
        pytest.skip("Explicit application and maintenance test logins are required")
    with open_backend("postgres", tmp_path) as owner:
        schema = owner._connections.names["global"]
        app = PostgresBackend(dsn=app_dsn, schema=schema, migrate_on_start=False)
        maintenance = PostgresBackend(
            dsn=maintenance_dsn, schema=schema, migrate_on_start=False
        )
        try:
            yield owner, app, maintenance
        finally:
            app.close()
            maintenance.close()


def seed_owned(owner, user):
    from tests.contract.test_layer_transport_contract import _seed

    project = open_project(owner)
    _seed(project.backend)
    with owner._connections.connection() as conn:
        conn.execute(
            "UPDATE projects SET owner_id=%s WHERE id=%s", (user, project.project_id)
        )
    return project.project_id


def _project_ids(backend):
    """The anchors this backend's login can see under the bound principal."""
    with backend._connections.connection() as conn:
        return [row[0] for row in conn.execute("SELECT id FROM projects").fetchall()]


def _owner(backend, project_id):
    with backend._connections.connection() as conn:
        return conn.execute(
            "SELECT owner_id FROM projects WHERE id=%s", (project_id,)
        ).fetchone()[0]


def test_nonowner_runtime_startup_needs_no_migration_credential(roles):
    owner, app, maintenance = roles
    alice = str(uuid4())
    pid = seed_owned(owner, alice)
    assert _project_ids(app) == []
    assert _project_ids(maintenance) == [pid]
    with acting_as(alice):
        assert _project_ids(app) == [pid]
    for backend in (app, maintenance):
        with backend._connections.connection() as conn:
            assert conn.execute(
                "SELECT rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb FROM pg_roles WHERE rolname=current_user"
            ).fetchone() == (False,)
            assert not conn.execute(
                "SELECT has_schema_privilege(current_user, %s, 'CREATE')",
                (backend._connections.names["curated"],),
            ).fetchone()[0]
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():
                    conn.execute("UPDATE _migration SET checksum='forged'")
    with app._connections.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("SET LOCAL ROLE ghsci_maintenance")


def test_artifact_thread_builds_the_owners_pyramid_without_copying_a_transaction(roles):
    from ghsci.orchestration.publication import (
        RunArtifactPublisher,
        ServingArtifactConfig,
    )
    from ghsci.spatial.grid_pyramid import current_grid_pyramid

    owner, app, _ = roles
    alice, bob = str(uuid4()), str(uuid4())
    first, second = seed_owned(owner, alice), seed_owned(owner, bob)
    first_project = app.open_project_backend(first)
    publisher = RunArtifactPublisher(
        project_backend=first_project,
        artifact_root=None,
        config=ServingArtifactConfig(),
    )
    # The child must open its own connection, not inherit this transaction.
    with acting_as(alice), app.unit_of_work():
        assert current_grid_pyramid(first_project) is None
        publisher.start_overlapped(run_id="run", has_loaders=True)
        publisher.join_overlapped()
    with acting_as(alice):
        assert current_grid_pyramid(first_project) is not None
    with acting_as(bob):
        assert current_grid_pyramid(app.open_project_backend(second)) is None


def test_runtime_grants_and_lifecycle_inventory_follow_the_deployment(roles):
    import re

    owner, app, maintenance = roles
    names = owner._connections.names
    with owner._connections.connection() as conn:
        definitions = [
            conn.execute(
                "SELECT pg_get_functiondef(%s::regprocedure)", (signature,)
            ).fetchone()[0]
            for signature in (
                "delete_project_data(uuid,boolean,boolean)",
                "purge_project_data()",
            )
        ]
        tables = conn.execute(
            "SELECT c.oid,c.relname,c.relispartition,c.relrowsecurity FROM pg_class c "
            "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=ANY(%s) AND c.relkind IN ('r','p')",
            ([names[k] for k in ("global", "catalog", "curated")],),
        ).fetchall()
        for oid, name, partition, rls in tables:
            if partition:
                for login in ("ghsci_app", "ghsci_maintenance"):
                    assert not conn.execute(
                        "SELECT has_table_privilege(%s,%s,'SELECT,INSERT,UPDATE,DELETE')",
                        (login, oid),
                    ).fetchone()[0]
            elif name != "_migration":
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    assert conn.execute(
                        "SELECT has_table_privilege('ghsci_maintenance',%s,%s)",
                        (oid, privilege),
                    ).fetchone()[0]
                if rls:
                    assert conn.execute(
                        "SELECT EXISTS(SELECT 1 FROM pg_policy WHERE polrelid=%s AND polname='maintenance')",
                        (oid,),
                    ).fetchone()[0]
            project_scoped = conn.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=%s AND attname='project_id' AND NOT attisdropped)",
                (oid,),
            ).fetchone()[0]
            if project_scoped and not partition:
                assert all(
                    re.search(r"\b" + re.escape(name) + r"\b", definition)
                    for definition in definitions
                ), name


def test_bare_app_retains_its_explicit_maintenance_dependency(roles, tmp_path: Path):
    from ghsci.api import create_app

    owner, application, maintenance = roles
    app = create_app(
        application,
        control_plane=make_control_plane(tmp_path),
        maintenance_backend=maintenance,
    )
    assert app.state.backend is application
    assert app.state.maintenance_backend is maintenance


def test_project_reset_and_delete_are_scoped_and_transactional(roles):
    owner, app, maintenance = roles
    alice, bob = str(uuid4()), str(uuid4())
    first, second = seed_owned(owner, alice), seed_owned(owner, bob)
    with acting_as(bob):
        # Existence is the caller's check (the plane); the database function
        # still refuses another tenant's project.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app.reset_project(first)
        with app._connections.connection() as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():
                    conn.execute("SELECT delete_project_data(%s,false,true)", (first,))
    with acting_as(alice):
        app.reset_project(first)
        assert _owner(app, first) == alice
        assert (
            app.open_project_backend(first).feature.count_current_features_by_type()
            == []
        )
    assert maintenance.delete_project_records_if_present(first)
    assert not maintenance.delete_project_records_if_present(first)
    assert maintenance.verify_project_absent(first) == []
    assert _owner(maintenance, second) == bob
    assert (
        sum(
            row.count
            for row in maintenance.open_project_backend(
                second
            ).feature.count_current_features_by_type()
        )
        == 3
    )


def test_maintenance_and_application_refresh_all_partition_statistics(roles):
    from ghsci_server.storage_postgres._partitions import (
        PARTITIONED_TABLES,
        analyze_project_partition,
    )

    owner, app, maintenance = roles
    user = str(uuid4())
    pid = seed_owned(owner, user)
    for backend, principal in ((maintenance, None), (app, user)):
        with acting_as(principal), backend._connections.connection() as conn:
            for table in PARTITIONED_TABLES:
                analyze_project_partition(conn, pid, table)


def test_app_cannot_purge_but_maintenance_can(roles):
    owner, app, maintenance = roles
    pid = seed_owned(owner, str(uuid4()))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.purge_global_state()
    assert pid in _project_ids(owner)
    maintenance.purge_global_state()
    assert _project_ids(owner) == []


def test_privileged_or_maintenance_application_substitutes_are_refused(roles):
    from ghsci.storage._migrations import MigrationError

    owner, app, maintenance = roles
    for dsn in (owner._connections._dsn, maintenance._connections._dsn):
        with pytest.raises(MigrationError, match="restricted role"):
            PostgresBackend(
                dsn=dsn,
                schema=owner._connections.names["global"],
                migrate_on_start=False,
                runtime_role="ghsci_app",
            )


@pytest.mark.parametrize("extra_privilege", ["partition", "ledger", "schema"])
def test_runtime_startup_rejects_inadvertent_extra_grants(roles, extra_privilege):
    from psycopg import sql

    from ghsci.storage._migrations import MigrationError
    from ghsci_server.storage_postgres._partitions import partition_name

    owner, app, maintenance = roles
    pid = seed_owned(owner, str(uuid4()))
    names = owner._connections.names
    with owner._connections.connection() as conn:
        if extra_privilege == "partition":
            conn.execute(
                sql.SQL("GRANT SELECT ON {} TO ghsci_app").format(
                    sql.Identifier(names["curated"], partition_name("feature", pid))
                )
            )
        elif extra_privilege == "ledger":
            conn.execute(
                sql.SQL("GRANT UPDATE ON {} TO ghsci_app").format(
                    sql.Identifier(names["global"], "_migration")
                )
            )
        else:
            conn.execute(
                sql.SQL("GRANT CREATE ON SCHEMA {} TO ghsci_app").format(
                    sql.Identifier(names["curated"])
                )
            )
    with pytest.raises(MigrationError, match="restricted role"):
        PostgresBackend(
            dsn=app._connections._dsn,
            schema=names["global"],
            migrate_on_start=False,
            runtime_role="ghsci_app",
        )


@pytest.mark.parametrize("extra", ["pg_read_server_files", "database_create"])
def test_runtime_startup_rejects_inherited_administrative_access(roles, extra):
    from psycopg import sql

    from ghsci.storage._migrations import MigrationError

    owner, app, maintenance = roles
    login = "runtime_probe_" + uuid4().hex
    with owner._connections.connection() as conn:
        conn.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            ).format(sql.Identifier(login))
        )
        conn.execute(sql.SQL("GRANT ghsci_app TO {}").format(sql.Identifier(login)))
        database = conn.execute("SELECT current_database()").fetchone()[0]
        if extra == "database_create":
            conn.execute(
                sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                    sql.Identifier(database), sql.Identifier(login)
                )
            )
        else:
            conn.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.Identifier(extra), sql.Identifier(login)
                )
            )
    try:
        dsn = psycopg.conninfo.make_conninfo(app._connections._dsn, user=login)
        with pytest.raises(MigrationError, match="restricted role"):
            PostgresBackend(
                dsn=dsn,
                schema=owner._connections.names["global"],
                migrate_on_start=False,
                runtime_role="ghsci_app",
            )
    finally:
        with owner._connections.connection() as conn:
            conn.execute(
                sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(
                    sql.Identifier(database), sql.Identifier(login)
                )
            )
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))


def test_restricted_api_factory_uses_explicit_maintenance_dependency(roles, tmp_path):
    from fastapi.testclient import TestClient

    from ghsci.api import create_app_from_deployment
    from ghsci.settings.deployment import DeploymentConfig

    owner, app_backend, maintenance_backend = roles
    deployment = DeploymentConfig.model_validate(
        {
            "edition": "server",
            "storage": {
                "backend": "postgres",
                "dsn": app_backend._connections._dsn,
                "maintenance_dsn": maintenance_backend._connections._dsn,
                "runtime_role": "application",
                "migrate_on_start": False,
                "schema_name": owner._connections.names["global"],
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
            },
        }
    )
    app = create_app_from_deployment(deployment)
    with TestClient(app) as client:
        assert app.state.backend is not app.state.maintenance_backend
        assert app.state.maintenance_backend._connections.pool_stats()["pool_max"] <= 2
        assert client.get("/api/v1/health").status_code == 200
        # Startup anchored the built-in fixtures through the maintenance
        # login; an anonymous application connection cannot see those anchors.
        # (The project list itself is the control plane's.)
        assert _project_ids(app.state.backend) == []
        assert _project_ids(app.state.maintenance_backend)


def test_lifecycle_rollback_preserves_other_data_and_foreign_keys(roles):
    owner, app, maintenance = roles
    user = str(uuid4())
    first, second = seed_owned(owner, user), seed_owned(owner, str(uuid4()))
    with pytest.raises(RuntimeError, match="abort"):
        with maintenance.unit_of_work():
            maintenance.reset_project(first)
            raise RuntimeError("abort")
    for pid in (first, second):
        assert (
            sum(
                row.count
                for row in owner.open_project_backend(
                    pid
                ).feature.count_current_features_by_type()
            )
            == 3
        )
    with owner._connections.connection() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM pg_constraint WHERE contype='f' AND conrelid='observation_lineage'::regclass"
            ).fetchone()[0]
            > 0
        )


@pytest.mark.parametrize("identity", ["owner", "outsider", None])
def test_real_worker_process_has_only_project_scoped_access(roles, identity):
    import json
    import subprocess
    import sys

    from ghsci.settings.deployment import DeploymentConfig

    owner, app, maintenance = roles
    user = str(uuid4())
    project = seed_owned(owner, user)
    principal = user if identity == "owner" else str(uuid4()) if identity else None
    deployment = DeploymentConfig.model_validate(
        {
            "edition": "server",
            "storage": {
                "backend": "postgres",
                "dsn": app._connections._dsn,
                "runtime_role": "application",
                "migrate_on_start": False,
                "schema_name": owner._connections.names["global"],
            },
        }
    )
    # Exercise the actual worker backend selection in a fresh OS process.
    command = """
import json,sys
from uuid import UUID
from ghsci.principal import acting_as
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.ids import ProjectId
from ghsci.orchestration.worker import _open_project_backend_for
payload=json.load(sys.stdin)
with acting_as(payload["principal"]):
    backend=_open_project_backend_for(DeploymentConfig.model_validate(payload["deployment"]),ProjectId(UUID(payload["project"])))
    backend.feature_type.upsert_feature_type(type_slug="worker_probe",name="Worker probe",geometry_family="point")
    print("scoped-write-succeeded")
"""
    completed = subprocess.run(
        [sys.executable, "-c", command],
        text=True,
        capture_output=True,
        input=json.dumps(
            {
                "principal": principal,
                "project": str(project),
                "deployment": deployment.model_dump(
                    mode="json", context={"reveal_secrets": True}
                ),
            }
        ),
        timeout=30,
    )
    if identity == "owner":
        assert completed.returncode == 0, completed.stderr
        assert "scoped-write-succeeded" in completed.stdout
    else:
        assert completed.returncode != 0
        assert "InsufficientPrivilege" in completed.stderr
