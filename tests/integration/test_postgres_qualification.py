"""Read-only preflight and backfill of historical partition grants."""

import re
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("psycopg")
import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from ghsci_server.storage_postgres._connection import _render  # noqa: E402
from ghsci_server.storage_postgres._partitions import PARTITIONED_TABLES, partition_name  # noqa: E402
from ghsci_server.tools.postgres_qualification import failures, inspect_database  # noqa: E402
from tests._support.backends import open_backend, open_project  # noqa: E402


def test_partition_creation_preserves_lifecycle_lock_order(tmp_path: Path) -> None:
    with open_backend("postgres", tmp_path) as backend:
        with backend._connections.connection() as conn:
            definition = conn.execute(
                "SELECT pg_get_functiondef('ensure_project_partitions(uuid)'::regprocedure)"
            ).fetchone()[0]
        inventory = re.search(r"FOREACH tbl IN ARRAY ARRAY\[(.*?)\]", definition, re.S)
        assert inventory is not None
        assert tuple(re.findall(r"'([^']+)'", inventory[1])) == PARTITIONED_TABLES


def test_preflight_rejects_owner_and_accepts_restricted_catalog_access(
    tmp_path: Path,
) -> None:
    with open_backend("postgres", tmp_path) as backend:
        open_project(backend)
        connections = backend._connections
        with psycopg.connect(connections._dsn, row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            report = inspect_database(conn, connections.names["global"])
            assert report["version"]["read_only"] == "on"
            assert report["version"]["geos"] and report["version"]["proj"]
            assert failures(report, restricted=True, postgres_major=None)
            conn.execute("SET LOCAL ROLE ghsci_app")
            report = inspect_database(conn, connections.names["global"])
            assert not failures(report, restricted=True, postgres_major=None)


def test_migration_closes_existing_and_default_partition_grants(
    tmp_path: Path,
) -> None:
    with open_backend("postgres", tmp_path) as backend:
        project = open_project(backend)
        connections = backend._connections
        path = (
            Path(__file__).parents[2]
            / "src/ghsci_server/storage_postgres/migrations/0022_partition_access.sql"
        )
        migration = _render(path.read_text(), connections.names)
        with connections.connection() as conn:
            # Simulate the historical default grants, without changing any
            # applied migration or ledger entry.
            names = [
                name
                for table in PARTITIONED_TABLES
                for name in (
                    partition_name(table, project.project_id),
                    f"{table}_unassigned",
                )
            ]
            for name in names:
                relation = sql.Identifier(connections.names["curated"], name)
                conn.execute(sql.SQL("GRANT ALL ON {} TO ghsci_app").format(relation))
            conn.execute(migration)
            conn.execute(migration)  # idempotent, including future empty defaults
            for name in names:
                relation = f"{connections.names['curated']}.{name}"
                assert not conn.execute(
                    "SELECT has_table_privilege('ghsci_app', %s, 'SELECT,INSERT,UPDATE,DELETE')",
                    (relation,),
                ).fetchone()[0], name


@pytest.mark.parametrize("principal", [None, "not-the-owner"])
def test_partition_creation_cannot_impersonate_the_definer_owner(
    tmp_path: Path, principal: str | None
) -> None:
    with open_backend("postgres", tmp_path) as backend:
        project = open_project(backend)
        owner = str(uuid4())
        with backend._connections.connection() as conn:
            conn.execute(
                "UPDATE projects SET owner_id=%s WHERE id=%s",
                (owner, project.project_id),
            )
        # A privileged login SET ROLEing to the app must be checked as the app,
        # not accidentally authorized as the SECURITY DEFINER's owner.
        with backend._connections.connection() as conn, conn.transaction():
            conn.execute("SET LOCAL ROLE ghsci_app")
            if principal is not None:
                conn.execute(
                    "SELECT set_config('ghsci.principal', %s, true)", (principal,)
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():
                    conn.execute(
                        "SELECT ensure_project_partitions(%s)", (project.project_id,)
                    )
            conn.execute("SELECT set_config('ghsci.principal', %s, true)", (owner,))
            conn.execute("SELECT ensure_project_partitions(%s)", (project.project_id,))
            conn.execute("SELECT ensure_project_partitions(%s)", (project.project_id,))
            assert not conn.execute(
                "SELECT has_schema_privilege(current_user, %s, 'CREATE')",
                (backend._connections.names["curated"],),
            ).fetchone()[0]
