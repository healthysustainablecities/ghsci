"""Scoped statistics maintenance must not broaden tenant or DDL privileges."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from ghsci_server.storage_postgres._partitions import partition_name
from tests._support.backends import open_project
from tests.contract.test_sample_point_loader_contract import _make_region_upstream
from tests.integration.test_postgres_rls import rig  # noqa: F401 - shared fixture

pytestmark = pytest.mark.integration


@pytest.fixture
def projects(rig):  # noqa: F811 - pytest fixture injection
    backend, conn, schema = rig
    own = open_project(backend).backend
    other = open_project(backend).backend
    _make_region_upstream(own)
    _make_region_upstream(other)
    conn.execute(
        "UPDATE projects SET owner_id=%s WHERE id=%s",
        ("11111111-1111-4111-8111-111111111111", own.project_id),
    )
    conn.execute(
        "UPDATE projects SET owner_id=%s WHERE id=%s",
        ("22222222-2222-4222-8222-222222222222", other.project_id),
    )
    conn.commit()
    return conn, schema, own.project_id, other.project_id


def refresh(conn, schema, pid, table="feature"):
    conn.execute(
        sql.SQL("SELECT {}(%s,%s)").format(
            sql.Identifier(schema, "refresh_project_statistics")
        ),
        (pid, table),
    )


def test_statistics_refresh_succeeds_without_maintain_or_rls_bypass(projects):
    conn, schema, own, other = projects
    before = conn.execute(
        "SELECT reltuples FROM pg_class WHERE oid=%s::regclass",
        (f"{schema}_curated.{partition_name('feature', other)}",),
    ).fetchone()
    conn.commit()
    with conn.transaction():
        conn.execute("SET LOCAL ROLE ghsci_app")
        conn.execute(
            "SELECT set_config('ghsci.principal','11111111-1111-4111-8111-111111111111',true)"
        )
        assert conn.execute(
            "SELECT row_security_active('feature'::regclass), has_table_privilege(current_user, 'feature', 'MAINTAIN')"
        ).fetchone() == (True, False)
        notices = []

        def handler(diagnostic):
            notices.append(diagnostic.message_primary)

        conn.add_notice_handler(handler)
        try:
            refresh(conn, schema, own)
        finally:
            conn.remove_notice_handler(handler)
        assert not notices
        assert (
            conn.execute(
                "SELECT reltuples FROM pg_class WHERE oid=%s::regclass",
                (f"{schema}_curated.{partition_name('feature', own)}",),
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM feature WHERE project_id=%s", (other,)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT reltuples FROM pg_class WHERE oid=%s::regclass",
                (f"{schema}_curated.{partition_name('feature', other)}",),
            ).fetchone()
            == before
        )


@pytest.mark.parametrize(
    "principal,target",
    [
        ("11111111-1111-4111-8111-111111111111", "other"),
        ("", "own"),
        (None, "own"),
        ("22222222-2222-4222-8222-222222222222", "own"),
        ("11111111-1111-4111-8111-111111111111", "unknown"),
    ],
)
def test_denies_unauthorized_statistics(projects, principal, target):
    conn, schema, own, other = projects
    pid = {"own": own, "other": other, "unknown": uuid4()}[target]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with conn.transaction():
            conn.execute("SET LOCAL ROLE ghsci_app")
            if principal is not None:
                conn.execute(
                    "SELECT set_config('ghsci.principal',%s,true)", (principal,)
                )
            refresh(conn, schema, pid)


@pytest.mark.parametrize(
    "table",
    [None, "projects", "feature_unassigned", "feature; SELECT 1", "public.feature"],
)
def test_rejects_arbitrary_relation_names(projects, table):
    conn, schema, own, _ = projects
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        with conn.transaction():
            conn.execute("SET LOCAL ROLE ghsci_app")
            conn.execute(
                "SELECT set_config('ghsci.principal','11111111-1111-4111-8111-111111111111',true)"
            )
            refresh(conn, schema, own, table)


def test_temp_project_shadow_cannot_authorize_other_tenant(projects):
    conn, schema, _, other = projects
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with conn.transaction():
            conn.execute("SET LOCAL ROLE ghsci_app")
            conn.execute(
                "SELECT set_config('ghsci.principal','11111111-1111-4111-8111-111111111111',true)"
            )
            conn.execute(
                "CREATE TEMP TABLE projects (id uuid, owner_id text) ON COMMIT DROP"
            )
            conn.execute(
                "INSERT INTO pg_temp.projects VALUES (%s,%s)",
                (other, "11111111-1111-4111-8111-111111111111"),
            )
            refresh(conn, schema, other)


def test_missing_partition_fails_instead_of_analyzing_shared_parent(projects):
    conn, schema, own, _ = projects
    conn.execute(
        sql.SQL("ALTER TABLE {} DETACH PARTITION {}").format(
            sql.Identifier(schema + "_curated", "feature"),
            sql.Identifier(schema + "_curated", partition_name("feature", own)),
        )
    )
    conn.commit()
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
        with conn.transaction():
            conn.execute("SET LOCAL ROLE ghsci_app")
            conn.execute(
                "SELECT set_config('ghsci.principal','11111111-1111-4111-8111-111111111111',true)"
            )
            refresh(conn, schema, own)


def test_definer_has_fixed_search_path_and_no_public_execute(projects):
    conn, schema, _, _ = projects
    definition = conn.execute(
        "SELECT p.prosecdef, p.proconfig, EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee=0 AND a.privilege_type='EXECUTE') FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname=%s AND p.proname='refresh_project_statistics'",
        (schema,),
    ).fetchone()
    assert definition == (True, ["search_path=pg_catalog, pg_temp"], False)
