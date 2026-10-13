"""Migration ``project/0016``: the Transitland key leaves stored loader params.

The key reached ``catalog.ingestion_run.parameters_json`` through the GTFS
loader's params. The migration removes it from every row that has it and
leaves everything else as it was. The Postgres expression (``0019``) is pinned
on the same rows by ``tests/integration/test_postgres_gtfs_secret_scrub.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

pytestmark = pytest.mark.contract

MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "src/ghsci/migrations/v1/project/0016_scrub_gtfs_secret.sql"
)

# (stored params, params after the migration)
ROWS = [
    ({"feed_paths": ["a.zip"], "transitland_api_key": "k"}, {"feed_paths": ["a.zip"]}),
    ({"feed_paths": ["a.zip"], "transitland_api_key": None}, {"feed_paths": ["a.zip"]}),
    ({"feed_paths": ["a.zip"]}, {"feed_paths": ["a.zip"]}),
    ({}, {}),
]


def test_the_key_is_removed_and_nothing_else_moves() -> None:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA catalog")
    con.execute("CREATE TABLE catalog.ingestion_run (i INTEGER, parameters_json JSON)")
    for i, (stored, _) in enumerate(ROWS):
        con.execute(
            "INSERT INTO catalog.ingestion_run VALUES (?, ?)", [i, json.dumps(stored)]
        )
    con.execute(MIGRATION.read_text())
    got = [
        json.loads(row[0])
        for row in con.execute(
            "SELECT parameters_json FROM catalog.ingestion_run ORDER BY i"
        ).fetchall()
    ]
    assert got == [after for _, after in ROWS]
