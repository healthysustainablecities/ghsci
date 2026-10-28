"""The compaction copy survives rows the source's unique index failed to refuse.

Real project files carried two (and five) ``catalog.file_asset`` rows for one
``storage_uri``: the ``ux_file_asset_storage_uri`` index had desynced from its
table, so a point lookup saw one row and a scan saw several. The fresh file's
rebuilt index refused the copy and compaction crashed mid-run. The source here
has no index at all — what a scan of the desynced one sees.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import duckdb
import pytest

from ghsci.storage.duckdb.backend import copy_project_tables

pytestmark = pytest.mark.contract

_TABLE = "CREATE TABLE catalog.file_asset (id INTEGER, storage_uri TEXT, created_at TIMESTAMP)"


def test_the_copy_keeps_the_first_registration_per_storage_uri(tmp_path: Path) -> None:
    source = tmp_path / "project.duckdb"
    con = duckdb.connect(str(source))
    con.execute("CREATE SCHEMA catalog")
    con.execute(_TABLE)
    con.execute(
        "INSERT INTO catalog.file_asset VALUES "
        "(2, 'feed.zip', TIMESTAMP '2026-08-21'), "
        "(1, 'feed.zip', TIMESTAMP '2026-08-17'), "
        "(3, 'other.zip', TIMESTAMP '2026-08-21')"
    )
    con.close()

    fresh = duckdb.connect()
    fresh.execute("CREATE SCHEMA catalog")
    fresh.execute(_TABLE)
    fresh.execute("CREATE UNIQUE INDEX ux ON catalog.file_asset (storage_uri)")
    copy_project_tables(fresh, source)

    assert fresh.execute(
        "SELECT id, storage_uri, created_at FROM catalog.file_asset ORDER BY id"
    ).fetchall() == [
        (1, "feed.zip", datetime(2026, 8, 17)),
        (3, "other.zip", datetime(2026, 8, 21)),
    ]
