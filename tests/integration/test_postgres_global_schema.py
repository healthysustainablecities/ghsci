"""The Postgres global-tier schema applies, and says what it means (ADR 0007/0008).

Ported from the DuckDB baseline, which stays the source of truth for WHAT the
schema means. These tests assert the three deviations were deliberate and are what
they claim: the types the editions decided on, the DuckDB workarounds that must
NOT be mirrored, and the constraint semantics that must NOT change.

A schema that merely "applies" proves very little. Each assertion below would
fail for a plausible mistranslation rather than only for a typo.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")
import psycopg  # noqa: E402

from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

_DDL = (
    Path(__file__).resolve().parents[2]
    / "src/ghsci_server/storage_postgres/migrations/0001_orchestration.sql"
)


@pytest.fixture
def schema(tmp_path: Any) -> Any:
    """A throwaway schema with the DDL applied, dropped on the way out."""
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    name = "ghsci_ddl_" + str(abs(hash(str(tmp_path))))[:12]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{name}"')
        try:
            conn.execute(f'SET search_path TO "{name}"')
            conn.execute(_DDL.read_text())
            yield conn, name
        finally:
            conn.execute(f'DROP SCHEMA "{name}" CASCADE')


def test_every_baseline_table_exists(schema: Any) -> None:
    conn, name = schema
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema=%s",
        (name,),
    ).fetchall()

    assert {r[0] for r in rows} == {
        "projects",
        "project_config_snapshot",
        "runs",
        "tasks",
        "project_layers_manifest",
        "incidents",
    }


def test_json_columns_are_jsonb_and_timestamps_carry_a_zone(schema: Any) -> None:
    """The two decisions taken on 2026-08-25. `json` and `timestamp without time
    zone` both apply cleanly and would pass a smoke test — this is what
    distinguishes the port from a copy."""
    conn, name = schema
    types = dict(
        conn.execute(
            "SELECT column_name||'.'||table_name, data_type "
            "FROM information_schema.columns WHERE table_schema=%s "
            "AND (column_name LIKE %s OR data_type LIKE %s)",
            (name, "%_json", "timestamp%"),
        ).fetchall()
    )

    assert types, "no json or timestamp columns found — the query is wrong"
    for key, data_type in types.items():
        if key.startswith(
            ("created_at", "started_at", "completed_at", "built_at", "occurred_at")
        ):
            assert data_type == "timestamp with time zone", f"{key} is {data_type}"
        else:
            assert data_type == "jsonb", f"{key} is {data_type}"


def test_two_unowned_projects_cannot_share_a_codename(schema: Any) -> None:
    """The behaviour the baseline's COALESCE(owner_id,'') index exists to get: a
    plain UNIQUE would ALLOW this, because SQL treats NULLs as distinct.

    The idempotency keys are DISTINCT on purpose. An earlier version left them
    both NULL, and the insert was rejected by the IDEMPOTENCY index instead — the
    test passed while asserting nothing about codenames, and went on passing after
    the codename index was removed entirely.
    """
    conn, _ = schema
    conn.execute(
        "INSERT INTO projects (id, codename, name, creation_idempotency_key) "
        "VALUES (gen_random_uuid(), 'shared', 'first', 'k1')"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(
            "INSERT INTO projects (id, codename, name, creation_idempotency_key) "
            "VALUES (gen_random_uuid(), 'shared', 'second', 'k2')"
        )


def test_unowned_projects_may_share_a_null_idempotency_key(schema: Any) -> None:
    """The case NULLS NOT DISTINCT would have broken.

    Almost every project is created without an idempotency key, so folding the
    key's NULLs would have made the SECOND project impossible on this edition
    while the DuckDB edition accepted it — measured against the baseline, which
    allows this and rejects two unowned rows sharing a non-NULL key.
    """
    conn, _ = schema
    for codename in ("one", "two"):
        conn.execute(
            "INSERT INTO projects (id, codename, name) VALUES "
            "(gen_random_uuid(), %s, %s)",
            (codename, codename),
        )

    assert conn.execute("SELECT count(*) FROM projects").fetchone()[0] == 2

    with pytest.raises(psycopg.errors.UniqueViolation):
        for codename in ("three", "four"):
            conn.execute(
                "INSERT INTO projects (id, codename, name, "
                "creation_idempotency_key) VALUES (gen_random_uuid(), %s, %s, %s)",
                (codename, codename, "same-key"),
            )


def test_two_different_owners_may_share_a_codename(schema: Any) -> None:
    """The other half of the same rule: per-owner uniqueness, not global."""
    conn, _ = schema
    a, b = "a" * 36, "b" * 36
    conn.execute(
        "INSERT INTO projects (id, codename, name, owner_id) VALUES "
        "(gen_random_uuid(), 'same', 'A', %s)",
        (a,),
    )
    conn.execute(
        "INSERT INTO projects (id, codename, name, owner_id) VALUES "
        "(gen_random_uuid(), 'same', 'B', %s)",
        (b,),
    )
    count = conn.execute("SELECT count(*) FROM projects").fetchone()[0]
    assert count == 2


def test_an_empty_owner_id_is_still_refused(schema: Any) -> None:
    """`NULLS NOT DISTINCT` removes the baseline's reason for the length CHECK,
    but the CHECK is kept so both editions answer the same way."""
    conn, _ = schema
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO projects (id, codename, name, owner_id) VALUES "
            "(gen_random_uuid(), 'c', 'n', '')"
        )


def test_a_run_cannot_reference_a_project_that_does_not_exist(schema: Any) -> None:
    """The [UNMIRROR] foreign keys. The baseline omits these because DuckDB blocks
    UPDATE on an FK-referenced parent; Postgres has no such limitation, so an
    orphan run is refused by the database rather than by convention."""
    conn, _ = schema
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute(
            "INSERT INTO runs (id, project_id, config_snapshot_id, kind, "
            "intent_json, status, created_by, code_version) VALUES "
            "(gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), "
            "'analysis', '{}', 'pending', 'test', 'v1')"
        )


def test_the_stale_running_scan_has_a_partial_index(schema: Any) -> None:
    """[UNMIRROR]: the baseline settles for a (status, started_at) composite
    because DuckDB has no non-unique partial indexes. Here the index holds only
    the rows the scan looks for."""
    conn, name = schema
    defn = conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname=%s AND indexname=%s",
        (name, "ix_tasks_running_started"),
    ).fetchone()

    assert defn is not None, "the partial index was not created"
    assert "WHERE (status = 'running'" in defn[0].replace("::text", "")
