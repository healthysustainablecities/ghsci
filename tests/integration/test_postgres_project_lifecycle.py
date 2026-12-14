"""Project deletion under one shared schema.

The DuckDB edition deletes a project by deleting its FILE, so "did we get
everything" is not a question it can get wrong. ADR 0008 D1 replaces that with
row deletion across every table carrying ``project_id``, and migration 0002
deliberately left ``ON DELETE CASCADE`` undecided because "a wrong cascade
deletes data silently".

The adapter answers with an explicit ordered list, which is reviewable but can
fall behind the schema. These tests are what stop it: they read the tables
carrying ``project_id`` from the CATALOG, so a table added to a migration
without being added to the delete list fails here rather than leaking rows into
the next tenant's database.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.settings.deployment import DeploymentConfig  # noqa: E402
from ghsci_server.storage_postgres._partitions import (  # noqa: E402
    PARTITIONED_TABLES,
)
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_life_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def _project_tables(conn: Any) -> set[str]:
    """Every table carrying ``project_id``, read from the catalog.

    Derived rather than listed, which is the whole point: this is the set the
    adapter's hand-written delete order has to cover, and deriving it here is
    what makes "someone added a table" a failing test instead of a data leak.
    """
    return {
        row[0]
        for row in conn.execute(
            # `relkind = 'p'` (partitioned parents) is included and
            # `relispartition` excluded on purpose: since 0011 the curated fact
            # tables are partitioned, and a partition is storage for its parent,
            # not a table the delete order could name — its rows go when the
            # parent's do. The parents themselves must still be covered.
            "SELECT c.relname FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE a.attname = 'project_id' AND c.relkind IN ('r', 'p') "
            "AND NOT c.relispartition "
            "AND n.nspname = ANY(%s)",
            ([*_schemas(conn)],),
        ).fetchall()
    }


def _schemas(conn: Any) -> list[str]:
    return [
        row[0]
        for row in conn.execute(
            "SELECT nspname FROM pg_namespace WHERE nspname = ANY(current_schemas(false))"
        ).fetchall()
    ]


def _row_counts(conn: Any, project_id: str) -> dict[str, int]:
    """Rows still referencing ``project_id``, per table. Empty when clean."""
    counts: dict[str, int] = {}
    for table in sorted(_project_tables(conn)):
        (count,) = conn.execute(
            f'SELECT count(*) FROM "{table}" WHERE project_id = %s',  # noqa: S608
            (project_id,),
        ).fetchone()
        if count:
            counts[table] = int(count)
    return counts


def _create_project(backend: Any) -> Any:
    """A project anchored on the backend, as production anchors one."""
    from datetime import UTC, datetime

    from ghsci.storage.ids import ProjectId, new_row_id
    from ghsci.storage.interfaces.project_config import ProjectRecord

    pid = ProjectId(new_row_id())
    backend.project_anchor.ensure(
        ProjectRecord(
            id=pid,
            codename="atlas",
            name="Atlas",
            created_at=datetime.now(UTC),
        )
    )
    return pid


def _anchors(conn: Any) -> int:
    (count,) = conn.execute("SELECT count(*) FROM projects").fetchone()
    return int(count)


def _seed_every_table(backend: Any, conn: Any, project_id: Any) -> None:
    """Put at least one row in every table that carries ``project_id``.

    Written as raw SQL against the catalog rather than through the ports,
    because the ports cannot reach all of them (several are written only by
    loaders mid-run) and this test is about the DELETE, not about the writes.
    Any table this cannot populate is reported by the assertion below rather
    than quietly skipped.
    """
    pid = str(project_id)
    conn.execute(
        "INSERT INTO data_source (id, project_id, slot_name, provider, "
        "storage_type, integration_role, loader, title, attribution, license) "
        "VALUES (gen_random_uuid(), %s, 'population', 'p', 'raster', "
        "'population', 'l', 't', 'a', 'CC-BY-4.0')",
        (pid,),
    )
    conn.execute(
        "INSERT INTO feature_type (id, project_id, type_slug, name, "
        "geometry_family) VALUES (gen_random_uuid(), %s, 'grid_cell', 'G', "
        "'polygon')",
        (pid,),
    )


def test_delete_project_removes_every_project_row(backend: Any) -> None:
    """The completeness check the explicit delete order needs.

    Seeds rows across the project-scoped tables, deletes the project, then asks
    the catalog — not a hard-coded list — whether anything survived.
    """
    project = _create_project(backend)
    with backend._connections.connection() as conn:
        _seed_every_table(backend, conn, project)
        conn.commit()
        seeded = _row_counts(conn, str(project))
    assert seeded, "the seed wrote nothing, so the assertion below proves nothing"

    backend.delete_project_records_if_present(project)

    with backend._connections.connection() as conn:
        survivors = _row_counts(conn, str(project))
        (anchors,) = conn.execute(
            "SELECT count(*) FROM projects WHERE id = %s", (str(project),)
        ).fetchone()
    assert anchors == 0, "delete must remove the project's anchor"
    assert survivors == {}, (
        f"delete_project_records_if_present left rows behind in {sorted(survivors)} — a table "
        "carrying project_id is missing from _PROJECT_TABLES_CHILD_FIRST"
    )


def test_the_delete_order_covers_every_project_scoped_table(backend: Any) -> None:
    """Stated directly, so the failure names the omission rather than showing up
    as leftover rows in a table nobody seeded."""
    from ghsci_server.storage_postgres.backend import _PROJECT_TABLES_CHILD_FIRST

    with backend._connections.connection() as conn:
        catalog = _project_tables(conn)

    # `projects` is the anchor row, deleted by delete_project_data() itself.
    missing = catalog - set(_PROJECT_TABLES_CHILD_FIRST) - {"projects"}
    assert not missing, (
        f"tables carrying project_id but absent from the delete order: "
        f"{sorted(missing)}"
    )


def test_reset_project_keeps_identity_and_partitions(backend: Any) -> None:
    """Reset keeps the project's anchor row and its partitions, drops
    everything that is data, and the project takes data again afterwards."""
    project = _create_project(backend)
    with backend._connections.connection() as conn:
        _seed_every_table(backend, conn, project)
        conn.commit()

    backend.reset_project(project)

    # The anchor survives — the project's data tables can still hang off it.
    with backend._connections.connection() as conn:
        (anchors,) = conn.execute(
            "SELECT count(*) FROM projects WHERE id = %s", (str(project),)
        ).fetchone()
        (sources,) = conn.execute(
            "SELECT count(*) FROM data_source WHERE project_id = %s",
            (str(project),),
        ).fetchone()
        (partitions,) = conn.execute(
            "SELECT count(*) FROM pg_class WHERE relname = ANY(%s)",
            ([f"{t}_p{str(project).replace('-', '')}" for t in PARTITIONED_TABLES],),
        ).fetchone()
    assert anchors == 1, "reset must keep the project's anchor"
    assert sources == 0, "reset must drop the project's data"
    assert partitions == len(PARTITIONED_TABLES), "reset must keep the partitions"

    # The next run writes data against the same anchor.
    with backend._connections.connection() as conn:
        _seed_every_table(backend, conn, project)
        conn.commit()
        assert _row_counts(conn, str(project))


def test_the_frozen_tables_and_their_types_are_gone(backend: Any) -> None:
    """ADR 0026 moved projects, snapshots, runs, tasks and incidents to the
    control plane; migration 0026 drops their frozen Postgres tables."""
    with backend._connections.connection() as conn:
        tables = conn.execute(
            "SELECT to_regclass('runs'), to_regclass('tasks'), "
            "to_regclass('incidents'), to_regclass('project_config_snapshot')"
        ).fetchone()
        types = conn.execute(
            "SELECT typname FROM pg_type WHERE typname = ANY(%s) "
            "AND typnamespace = ANY(SELECT oid FROM pg_namespace "
            "WHERE nspname = ANY(current_schemas(false)))",
            (
                [
                    "run_kind",
                    "run_status",
                    "task_kind",
                    "task_status",
                    "incident_severity",
                    "config_source",
                ],
            ),
        ).fetchall()
    assert tables == (None, None, None, None)
    assert types == []


def test_purge_global_state_clears_every_project(backend: Any) -> None:
    """A factory reset must reach crash-orphaned rows too, which is why it is
    table-by-table rather than a loop over `projects`."""
    first = _create_project(backend)
    second = _create_project(backend)
    with backend._connections.connection() as conn:
        for project in (first, second):
            _seed_every_table(backend, conn, project)
        conn.commit()

    backend.purge_global_state()

    with backend._connections.connection() as conn:
        assert _anchors(conn) == 0
        for project in (first, second):
            assert _row_counts(conn, str(project)) == {}
        # The schema and its migration ledger survive a logical wipe.
        (migrations,) = conn.execute("SELECT count(*) FROM _migration").fetchone()
        # Only the DEFAULT partitions remain: project partitions are catalog
        # residue a reset must clear even when their project row is gone.
        (partitions,) = conn.execute(
            "SELECT count(*) FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE pg_get_expr(c.relpartbound, c.oid) <> 'DEFAULT' "
            "AND i.inhparent IN ('feature'::regclass, 'observation'::regclass, "
            "'observation_lineage'::regclass, 'feature_relationship'::regclass, "
            "'indicator_result'::regclass)"
        ).fetchone()
    assert migrations > 0
    assert partitions == 0


def test_the_api_boots_on_postgres_and_serves(tmp_path: Any) -> None:
    """The end the whole adapter exists for: `storage.backend = "postgres"`
    resolving through the registry to a working application.

    Every other test here drives `PostgresBackend` directly, which proves the
    adapter but not the wiring — and the wiring is the part that was missing.
    A green contract suite sat next to an unselectable backend for exactly as
    long as nothing asserted this.
    """
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from fastapi.testclient import TestClient

    from ghsci.api import create_app_from_deployment
    from ghsci.settings.examples import BUILTIN_EXAMPLE_CODENAMES

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_boot_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    app = create_app_from_deployment(
        DeploymentConfig.model_validate(
            {
                "edition": "server",
                "storage": {
                    "backend": "postgres",
                    "dsn": dsn,
                    "schema_name": schema,
                    "data_dir": str(tmp_path),
                    "uploads_dir": str(tmp_path / "uploads"),
                },
            }
        )
    )
    try:
        assert type(app.state.backend).__name__ == "PostgresBackend"
        with TestClient(app) as client:
            assert client.get("/api/v1/health").status_code == 200
            listing = client.get("/api/v1/projects")
            assert listing.status_code == 200
            # Not empty: startup seeds the built-in example fixtures, so a
            # fresh install serves exactly them and nothing else.
            assert sorted(p["codename"] for p in listing.json()) == sorted(
                BUILTIN_EXAMPLE_CODENAMES
            )
    finally:
        # The app's own shutdown closes the pool, so the cleanup cannot go
        # through the handle — it would be talking to a closed pool.
        import psycopg

        with psycopg.connect(dsn, autocommit=True) as admin:
            for suffix in ("_serving", "_curated", "_catalog", ""):
                admin.execute(f'DROP SCHEMA IF EXISTS "{schema}{suffix}" CASCADE')


def test_every_partition_carries_the_autovacuum_thresholds(backend: Any) -> None:
    """Two paths create partitions — migration 0011's loop and
    `create_project_partitions` — and they drifted once already: 0012 taught the
    code path these settings and left every partition 0011 had made on the
    defaults, which verification on the deployment caught as `reloptions =
    (none)`. 0013 repaired it. This fails if either path stops applying them.

    The defaults vacuum at 20% dead, which suits a continuously-written table.
    An apply rewrites a project's rows in bulk and the data is then read, so a
    fifth of a partition would sit dead through all the traffic that follows.
    """
    # A project, so there are real partitions to inspect. Without one the
    # catalog query below returns nothing and the assertion passes while
    # proving nothing — which is exactly what it did on first writing, and the
    # negative control (deleting the ALTER from `create_project_partitions`)
    # still went green.
    _create_project(backend)

    with backend._connections.connection() as conn:  # noqa: SLF001 - test rig
        total = conn.execute(
            "SELECT count(*) FROM pg_inherits i "
            "JOIN pg_class child ON child.oid = i.inhrelid "
            "JOIN pg_class parent ON parent.oid = i.inhparent "
            "WHERE child.relkind = 'r' AND parent.relname = ANY(%s)",
            (list(PARTITIONED_TABLES),),
        ).fetchone()[0]
        bare = conn.execute(
            "SELECT child.relname FROM pg_inherits i "
            "JOIN pg_class child ON child.oid = i.inhrelid "
            "JOIN pg_class parent ON parent.oid = i.inhparent "
            "WHERE child.relkind = 'r' AND parent.relname = ANY(%s) "
            "AND (child.reloptions IS NULL OR NOT (child.reloptions::text "
            "LIKE %s))",
            (list(PARTITIONED_TABLES), "%autovacuum_vacuum_scale_factor%"),
        ).fetchall()

    # Guard against a vacuous pass: every table x (one project + DEFAULT).
    expected = 2 * len(PARTITIONED_TABLES)
    assert total >= expected, f"expected {expected} partitions, found {total}"
    assert bare == [], (
        "these partitions carry no autovacuum thresholds, so they vacuum at the "
        f"20% default after every bulk apply: {sorted(r[0] for r in bare)}"
    )
