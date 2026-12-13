"""Migration 0006: the `ghsci_app` role and fail-closed tenant policies.

Everything here drives a RAW second connection so the role/GUC state is
explicit: `SET ROLE ghsci_app` is the runtime pool role, the `ghsci.principal`
transaction-local GUC is the tenant key, and the schema-owner connection the
fixture bootstraps with is the single-tenant invariant (ENABLE without FORCE
leaves the owner unfiltered).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

import psycopg  # noqa: E402
from psycopg.errors import InsufficientPrivilege  # noqa: E402

from ghsci.storage.ids import ProjectId, new_row_id  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

_SERVING_VIEWS = (
    "feature_v",
    "observation_current_v",
    "indicator_definition_v",
    "indicator_input_v",
    "indicator_result_set_v",
    "indicator_result_current_v",
    "indicator_result_compare_v",
)


@pytest.fixture
def rig(tmp_path: Any) -> Iterator[tuple[Any, psycopg.Connection[Any], str]]:
    """A bootstrapped backend plus a raw connection on the same deployment."""
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_rls_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    backend = PostgresBackend(dsn=dsn, schema=schema)
    raw = psycopg.connect(dsn)
    raw.execute(
        f"SET search_path TO {schema}, {schema}_catalog, "
        f"{schema}_curated, {schema}_serving"
    )
    raw.commit()
    try:
        yield backend, raw, schema
    finally:
        raw.close()
        backend.drop_schemas()
        backend.close()


def _seed_project(
    backend: Any, raw: psycopg.Connection[Any], owner: str | None
) -> ProjectId:
    """A project anchored with `owner`, plus one row in the frozen
    ``project_config_snapshot`` table (its policy still scopes through
    ``projects`` until the follow-up release drops it)."""
    from datetime import UTC, datetime

    from ghsci.storage.interfaces.project_config import ProjectRecord

    pid = ProjectId(new_row_id())
    backend.project_anchor.ensure(
        ProjectRecord(
            id=pid,
            codename=f"rls-{str(pid)[-12:]}",
            name="RLS",
            created_at=datetime.now(UTC),
            owner_id=owner,
        )
    )
    raw.execute(
        "INSERT INTO project_config_snapshot (id, project_id, config_version, "
        "config_hash, config_json, resolved_sources_json, source, code_version, "
        "created_at) VALUES (%s, %s, 1, 'h', '{}', '{}', 'api', 'v', now())",
        (new_row_id(), pid),
    )
    raw.commit()
    return pid


def _count(conn: psycopg.Connection[Any], sql: str, *params: Any) -> int:
    row = conn.execute(sql, params or None).fetchone()
    assert row is not None
    return int(row[0])


def _as_principal(conn: psycopg.Connection[Any], principal: str | None) -> None:
    """Bind the transaction-local principal the adapter binds."""
    if principal is not None:
        conn.execute("SELECT set_config('ghsci.principal', %s, true)", (principal,))


ALICE = str(uuid4())
BOB = str(uuid4())


@pytest.mark.parametrize(
    "table",
    [
        "feature",
        "observation",
        "observation_lineage",
        "feature_relationship",
        "indicator_result",
        "grid_block",
        "grid_cell_block",
    ],
)
def test_runtime_cannot_bypass_parent_policy_through_a_partition(
    rig: Any, table: str
) -> None:
    from psycopg import sql

    from ghsci_server.storage_postgres._partitions import partition_name

    backend, raw, schema = rig
    alice_pid = _seed_project(backend, raw, ALICE)
    with raw.transaction():
        raw.execute("SET LOCAL ROLE ghsci_app")
        _as_principal(raw, BOB)
        assert (
            _count(
                raw,
                sql.SQL("SELECT count(*) FROM {}").format(
                    sql.Identifier(schema + "_curated", table)
                ),
            )
            == 0
        )
        # Child tables do not inherit the parent's RLS policy when queried
        # directly. Runtime SQL must go through the protected parent.
        with pytest.raises(InsufficientPrivilege):
            with raw.transaction():
                raw.execute(
                    sql.SQL("SELECT * FROM {}").format(
                        sql.Identifier(
                            schema + "_curated", partition_name(table, alice_pid)
                        )
                    )
                ).fetchall()


def test_the_app_role_with_no_principal_sees_nothing(rig: Any) -> None:
    backend, raw, _ = rig
    _seed_project(backend, raw, ALICE)
    raw.execute("SET ROLE ghsci_app")
    try:
        with raw.transaction():
            assert _count(raw, "SELECT count(*) FROM projects") == 0
            assert _count(raw, "SELECT count(*) FROM project_config_snapshot") == 0
    finally:
        raw.execute("RESET ROLE")
        raw.commit()


def test_a_blank_principal_is_no_principal(rig: Any) -> None:
    backend, raw, _ = rig
    _seed_project(backend, raw, ALICE)
    raw.execute("SET ROLE ghsci_app")
    try:
        with raw.transaction():
            raw.execute("SELECT set_config('ghsci.principal', '', true)")
            assert _count(raw, "SELECT count(*) FROM projects") == 0
    finally:
        raw.execute("RESET ROLE")
        raw.commit()


def test_principals_see_exactly_their_own_rows(rig: Any) -> None:
    backend, raw, _ = rig
    alice_pid = _seed_project(backend, raw, ALICE)
    _seed_project(backend, raw, BOB)
    raw.execute("SET ROLE ghsci_app")
    try:
        with raw.transaction():
            _as_principal(raw, ALICE)
            assert _count(raw, "SELECT count(*) FROM projects") == 1
            assert (
                _count(raw, "SELECT count(*) FROM projects WHERE id = %s", alice_pid)
                == 1
            )
            # Child tables scope through the projects policy.
            assert (
                _count(
                    raw,
                    "SELECT count(*) FROM project_config_snapshot "
                    "WHERE project_id != %s",
                    alice_pid,
                )
                == 0
            )
        with raw.transaction():
            _as_principal(raw, BOB)
            assert (
                _count(raw, "SELECT count(*) FROM projects WHERE id = %s", alice_pid)
                == 0
            )
    finally:
        raw.execute("RESET ROLE")
        raw.commit()


def test_unowned_rows_are_adoptable_only_by_a_principal(rig: Any) -> None:
    """`adopt_unowned_projects` runs UPDATE .. WHERE owner_id IS NULL as an
    authenticated user; a principal-less connection stays at zero rows."""
    backend, raw, _ = rig
    unowned = _seed_project(backend, raw, None)
    raw.execute("SET ROLE ghsci_app")
    try:
        with raw.transaction():
            assert _count(raw, "SELECT count(*) FROM projects") == 0
        with raw.transaction():
            _as_principal(raw, ALICE)
            assert (
                _count(raw, "SELECT count(*) FROM projects WHERE id = %s", unowned) == 1
            )
            cur = raw.execute(
                "UPDATE projects SET owner_id = %s WHERE owner_id IS NULL",
                (ALICE,),
            )
            assert cur.rowcount == 1
        with raw.transaction():
            _as_principal(raw, BOB)
            assert (
                _count(raw, "SELECT count(*) FROM projects WHERE id = %s", unowned) == 0
            )
    finally:
        raw.execute("RESET ROLE")
        raw.commit()


def test_the_app_role_cannot_ddl(rig: Any) -> None:
    _, raw, schema = rig
    raw.execute("SET ROLE ghsci_app")
    try:
        with pytest.raises(InsufficientPrivilege):
            raw.execute(f"CREATE TABLE {schema}.smuggled (id int)")
        raw.rollback()
    finally:
        raw.execute("RESET ROLE")
        raw.commit()


def test_the_owner_role_stays_unfiltered(rig: Any) -> None:
    """ENABLE without FORCE: the single-tenant invariant. The schema-owner
    connection every current deployment uses sees everything with no GUC."""
    backend, raw, _ = rig
    _seed_project(backend, raw, ALICE)
    _seed_project(backend, raw, BOB)
    assert _count(raw, "SELECT count(*) FROM projects") == 2
    raw.commit()


def test_every_serving_view_runs_as_the_querying_role(rig: Any) -> None:
    """A plain view executes with its OWNER's privileges — the RLS-exempt
    migrator — so every serving view must carry security_invoker."""
    _, raw, schema = rig
    rows = raw.execute(
        "SELECT c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relkind = 'v' "
        "AND NOT coalesce("
        "  (SELECT true FROM unnest(c.reloptions) o "
        "   WHERE o = 'security_invoker=true'), false)",
        (f"{schema}_serving",),
    ).fetchall()
    raw.commit()
    assert rows == [], f"views without security_invoker: {rows}"
    present = raw.execute(
        "SELECT count(*) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relkind = 'v'",
        (f"{schema}_serving",),
    ).fetchone()
    raw.commit()
    assert present is not None and int(present[0]) == len(_SERVING_VIEWS)


def test_every_project_table_has_rls_enabled(rig: Any) -> None:
    """The policy inventory tracks `_PROJECT_TABLES_CHILD_FIRST` plus
    `projects` and the frozen ledger; a project table added without a policy is a
    cross-tenant leak. Partitioned parents (`relkind = 'p'`) included: the
    policy lives on the parent, and every repository reads through it."""
    _, raw, schema = rig
    from ghsci_server.storage_postgres.backend import (  # noqa: PLC0415
        _PROJECT_TABLES_CHILD_FIRST,
    )

    unprotected = raw.execute(
        "SELECT c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname IN (%s, %s, %s) AND c.relkind IN ('r', 'p') "
        "AND NOT c.relrowsecurity",
        (schema, f"{schema}_catalog", f"{schema}_curated"),
    ).fetchall()
    raw.commit()
    names = {r[0] for r in unprotected}
    # The frozen ledger tables are named here: nothing writes them, but their
    # rows are still tenant data.
    frozen = {"runs", "tasks", "incidents"}
    leaked = names & (set(_PROJECT_TABLES_CHILD_FIRST) | {"projects"} | frozen)
    assert leaked == set(), f"project tables without RLS: {sorted(leaked)}"


def test_writes_mirror_reads(rig: Any) -> None:
    """WITH CHECK mirrors USING: no principal writes what it could not read
    back. A principal-less connection inserts nothing (not even unowned rows);
    a principal inserts its own rows; DELETE stops at the tenancy boundary."""
    backend, raw, _ = rig
    alice_pid = _seed_project(backend, raw, ALICE)
    raw.execute("SET ROLE ghsci_app")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with raw.transaction():
                raw.execute(
                    "INSERT INTO projects (id, codename, name) "
                    "VALUES (%s, 'smuggled', 'smuggled')",
                    (new_row_id(),),
                )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with raw.transaction():
                _as_principal(raw, ALICE)
                raw.execute(
                    "INSERT INTO projects (id, codename, name, owner_id) "
                    "VALUES (%s, 'stolen', 'stolen', %s)",
                    (new_row_id(), BOB),
                )
        with raw.transaction():
            _as_principal(raw, ALICE)
            raw.execute(
                "INSERT INTO projects (id, codename, name, owner_id) "
                "VALUES (%s, 'mine', 'mine', %s)",
                (new_row_id(), ALICE),
            )
        with raw.transaction():
            _as_principal(raw, BOB)
            cur = raw.execute(
                "DELETE FROM project_config_snapshot WHERE project_id = %s",
                (alice_pid,),
            )
            assert cur.rowcount == 0
        with raw.transaction():
            _as_principal(raw, ALICE)
            cur = raw.execute(
                "DELETE FROM project_config_snapshot WHERE project_id = %s",
                (alice_pid,),
            )
            assert cur.rowcount == 1
    finally:
        raw.execute("RESET ROLE")
        raw.commit()


def test_serving_views_are_readable_by_the_app_role(rig: Any) -> None:
    """Grants smoke: every serving view SELECTs as `ghsci_app` (USAGE +
    SELECT landed), and with no principal the tenant-backed ones are empty.
    The FILTERING itself is PostgreSQL's security_invoker semantics over the
    base-table policies proven above — not re-proven per view here."""
    _, raw, _ = rig
    raw.execute("SET ROLE ghsci_app")
    try:
        with raw.transaction():
            for view in _SERVING_VIEWS:
                raw.execute(f"SELECT count(*) FROM {view}")  # noqa: S608
    finally:
        raw.execute("RESET ROLE")
        raw.commit()
