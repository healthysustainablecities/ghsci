"""Postgres migration ``0019``: the Transitland key leaves stored loader params.

The Postgres expression of ``project/0016``, pinned on the same rows as
``tests/contract/duckdb/test_gtfs_secret_scrub.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402
from tests.contract.duckdb.test_gtfs_secret_scrub import ROWS  # noqa: E402

pytestmark = pytest.mark.integration

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "src/ghsci_server/storage_postgres/migrations/0019_scrub_gtfs_secret.sql"
)


def test_the_key_is_removed_and_nothing_else_moves() -> None:
    import psycopg

    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    schema = f"scrub_{uuid4().hex[:12]}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        try:
            conn.execute(f'CREATE SCHEMA "{schema}"')
            conn.execute(
                f'CREATE TABLE "{schema}".ingestion_run (i INT, parameters_json JSONB)'
            )
            for i, (stored, _) in enumerate(ROWS):
                conn.execute(
                    f'INSERT INTO "{schema}".ingestion_run VALUES (%s, %s)',
                    (i, json.dumps(stored)),
                )
            conn.execute(MIGRATION.read_text().replace("@catalog@", f'"{schema}"'))
            got = [
                row[0]
                for row in conn.execute(
                    f'SELECT parameters_json FROM "{schema}".ingestion_run ORDER BY i'
                ).fetchall()
            ]
        finally:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    assert got == [after for _, after in ROWS]
