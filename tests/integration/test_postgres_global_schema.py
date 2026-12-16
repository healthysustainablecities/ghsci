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


def test_an_empty_owner_id_is_still_refused(schema: Any) -> None:
    """The anchor keeps the length CHECK: an owner is a 36-character id or NULL."""
    conn, _ = schema
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO projects (id, codename, name, owner_id) VALUES "
            "(gen_random_uuid(), 'c', 'n', '')"
        )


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
