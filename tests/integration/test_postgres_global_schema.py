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
            "'data_preparation', '{}', 'pending', 'test', 'v1')"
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
    assert "WHERE (status = 'running'::task_status)" in defn[0]


def test_lifecycle_columns_are_native_enums(schema: Any) -> None:
    """The baseline's TEXT + CHECK is a DuckDB constraint, not a modelling one:
    DuckDB cannot extend an ENUM's value list without rewriting the column, and
    these vocabularies are still moving. `ALTER TYPE ... ADD VALUE` is catalog-only
    on Postgres, so the reason for TEXT does not survive the port.

    Asserted through `information_schema`, where an enum reports as USER-DEFINED
    with its type name — a plain TEXT column would report `text` and pass nothing.
    """
    conn, name = schema
    rows = conn.execute(
        "SELECT table_name||'.'||column_name, data_type, udt_name "
        "FROM information_schema.columns WHERE table_schema=%s "
        "AND column_name IN ('status','kind','source','severity')",
        (name,),
    ).fetchall()

    assert dict((r[0], r[2]) for r in rows) == {
        "project_config_snapshot.source": "config_source",
        "runs.kind": "run_kind",
        "runs.status": "run_status",
        "tasks.kind": "task_kind",
        "tasks.status": "task_status",
        "incidents.severity": "incident_severity",
    }
    for key, data_type, _ in rows:
        assert data_type == "USER-DEFINED", f"{key} is {data_type}"


def test_enum_values_are_declared_in_lifecycle_order(schema: Any) -> None:
    """An enum compares by DECLARATION order, so the order is part of the schema's
    meaning rather than cosmetic. Declared alphabetically, `ORDER BY status` would
    put 'cancelled' first and `status < 'succeeded'` would be nonsense."""
    conn, _ = schema
    order = [
        r[0]
        for r in conn.execute(
            "SELECT v::text FROM unnest(enum_range(NULL::task_status)) v"
        ).fetchall()
    ]

    assert order == [
        "pending",
        "ready",
        "running",
        "succeeded",
        "failed",
        "skipped",
        "cancelled",
    ]
    assert conn.execute(
        "SELECT 'running'::task_status < 'succeeded'::task_status"
    ).fetchone()[0]


def test_a_binary_cursor_returns_str_only_once_the_enum_loaders_are_registered(
    schema: Any,
) -> None:
    """The one way native enums can silently break the adapter.

    Every status port is typed `Literal[...]`, i.e. `str`. Text-format reads give
    `str` for free, so a smoke test passes — but psycopg has no BINARY loader for
    an OID it has never seen, and hands back `bytes` instead of raising. This test
    exists so that failure is found here rather than in whichever query first uses
    a binary cursor. The registration below is what the adapter's connection setup
    owes; the OIDs come from `pg_type` because CREATE TYPE assigns them per schema.
    """
    from psycopg.types.string import TextBinaryLoader, TextLoader

    conn, name = schema
    conn.execute(
        "INSERT INTO projects (id, codename, name) VALUES "
        "(gen_random_uuid(), 'enum', 'enum')"
    )
    pid = conn.execute("SELECT id FROM projects").fetchone()[0]
    conn.execute(
        "INSERT INTO project_config_snapshot (id, project_id, config_version, "
        "config_hash, config_json, resolved_sources_json, source, code_version) "
        "VALUES (gen_random_uuid(), %s, 1, 'h', '{}', '{}', %s, 'v')",
        (pid, "web_form"),
    )
    sid = conn.execute("SELECT id FROM project_config_snapshot").fetchone()[0]
    conn.execute(
        "INSERT INTO runs (id, project_id, config_snapshot_id, kind, intent_json, "
        "status, created_by, code_version) VALUES (gen_random_uuid(), %s, %s, %s, "
        "'{}', %s, 't', 'v')",
        (pid, sid, "data_preparation", "pending"),
    )

    # Plain str parameters and list parameters already work, unregistered.
    assert (
        conn.execute(
            "SELECT count(*) FROM runs WHERE status = ANY(%s)",
            (["pending", "running"],),
        ).fetchone()[0]
        == 1
    )

    with conn.cursor(binary=True) as cur:
        cur.execute("SELECT status FROM runs")
        unregistered = cur.fetchone()[0]
    assert isinstance(unregistered, bytes), (
        "psycopg grew a default binary loader for unknown enum OIDs; if so the "
        "registration below is no longer required and this test should say so"
    )

    for (oid,) in conn.execute(
        "SELECT oid FROM pg_type WHERE typtype='e' AND typnamespace=%s::regnamespace",
        (name,),
    ).fetchall():
        conn.adapters.register_loader(oid, TextLoader)
        conn.adapters.register_loader(oid, TextBinaryLoader)

    with conn.cursor(binary=True) as cur:
        cur.execute("SELECT status, kind FROM runs")
        assert cur.fetchone() == ("pending", "data_preparation")


def test_every_foreign_key_column_is_indexed(schema: Any) -> None:
    """Postgres indexes only the REFERENCED side of a foreign key. DuckDB builds an
    ART index on the referencing column itself, so the baseline gets this for free
    and never had to write it down — `runs.config_snapshot_id` was uncovered here,
    and project deletion removes every snapshot a project ever had, one statement
    each, each one scanning `runs` to prove no child references it.

    Asserted generically rather than by name, so a foreign key added later without
    its index fails this test instead of shipping.
    """
    conn, name = schema
    uncovered = conn.execute(
        """
        SELECT c.conrelid::regclass::text, a.attname
        FROM pg_constraint c
        JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
        WHERE c.contype = 'f'
          AND c.connamespace = %s::regnamespace
          AND k.ord = 1
          AND NOT EXISTS (
              SELECT 1 FROM pg_index i
              WHERE i.indrelid = c.conrelid
                AND i.indkey[0] = k.attnum
          )
        """,
        (name,),
    ).fetchall()

    assert uncovered == [], (
        f"foreign keys with no index on the referencing side: {uncovered}"
    )


def test_the_owner_index_holds_only_owned_projects(schema: Any) -> None:
    """[PG] DuckDB has no non-unique partial index, so the baseline indexes every
    row. On the community edition authentication is off and `owner_id` is NULL for
    essentially every project, which makes the baseline's index a full-size
    structure that answers no query."""
    conn, name = schema
    defn = conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname=%s AND indexname=%s",
        (name, "ix_projects_owner"),
    ).fetchone()

    assert defn is not None
    assert "WHERE (owner_id IS NOT NULL)" in defn[0]
