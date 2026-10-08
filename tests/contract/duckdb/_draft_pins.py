"""Apply one draft-pinning migration to stored DuckDB drafts, as an upgrade does.

A pin migration writes an old default into the drafts that relied on it, so a
change of ``ProjectConfig`` default does not move existing projects. The drafts
are stored one release behind (``pin`` not yet applied), the series is upgraded,
and the drafts come back as stored afterwards, in order. The Postgres half is
``tests/_support/draft_pins.py``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb.migrations import MigrationRunner

GLOBAL_SERIES = Path(__file__).resolve().parents[3] / "src/ghsci/migrations/v1/global"


def duckdb_pinned(tmp_path: Path, pin: str, drafts: list[Any]) -> list[Any]:
    pre = tmp_path / "pre"
    pre.mkdir()
    for sql in sorted(GLOBAL_SERIES.glob("*.sql")):
        if sql.name != pin:
            shutil.copy(sql, pre / sql.name)
    db = tmp_path / "global.duckdb"
    ids = [str(uuid4()) for _ in drafts]
    con = duckdb.connect(str(db))
    try:
        MigrationRunner(con, load_spatial=False).apply_directory(pre)
        for i, (pid, draft) in enumerate(zip(ids, drafts, strict=True)):
            con.execute(
                "INSERT INTO projects (id, codename, name, draft_config_json) "
                "VALUES (?, ?, ?, ?)",
                [pid, f"p{i}", f"p{i}", None if draft is None else json.dumps(draft)],
            )
    finally:
        con.close()

    con = duckdb.connect(str(db))
    try:
        newly = MigrationRunner(con, load_spatial=False).apply_directory(GLOBAL_SERIES)
        assert [m.id for m in newly] == [pin]
        stored = []
        for pid in ids:
            row = con.execute(
                "SELECT draft_config_json FROM projects WHERE id = ?", [pid]
            ).fetchone()
            assert row is not None
            stored.append(None if row[0] is None else json.loads(row[0]))
        return stored
    finally:
        con.close()
