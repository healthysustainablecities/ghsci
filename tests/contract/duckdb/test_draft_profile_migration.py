"""Tier 3 — the 0007 one-shot draft-profile data migration.

Before ``ghsci_pedestrian`` existed, ``"walking"`` was the only pedestrian
profile and carried the published GHSCI filter — so every pre-change draft
with ``walking`` intended what is now ``ghsci_pedestrian``. Migration 0007
rewrites exactly those drafts, once. This test exercises the SQL semantics on
the real data shapes (walking / other profile / section-less / NULL); the
runner's idempotency + checksum discipline is covered by
``tests/unit/storage/test_migration_runner.py``.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from uuid import uuid4

import duckdb
import pytest

from ghsci.storage.duckdb.migrations import MigrationRunner

_PACKAGE_ROOT = resources.files("ghsci")
_GLOBAL_MIGRATIONS = Path(str(_PACKAGE_ROOT / "migrations" / "v1" / "global"))
_MIGRATION_0007 = _GLOBAL_MIGRATIONS / "0007_draft_profile_ghsci_pedestrian.sql"


def _insert_draft(con: duckdb.DuckDBPyConnection, draft: dict | None) -> str:
    pid = str(uuid4())
    con.execute(
        "INSERT INTO projects (id, codename, name, draft_config_json) "
        "VALUES (?, ?, ?, ?)",
        [pid, f"p-{pid[:8]}", "t", json.dumps(draft) if draft is not None else None],
    )
    return pid


def _profile(con: duckdb.DuckDBPyConnection, pid: str) -> str | None:
    row = con.execute(
        "SELECT json_extract_string(draft_config_json, '$.street_network.profile') "
        "FROM projects WHERE id = ?",
        [pid],
    ).fetchone()
    assert row is not None
    return row[0]


@pytest.mark.contract
def test_0007_rewrites_only_walking_drafts() -> None:
    con = duckdb.connect(":memory:")
    MigrationRunner(con, load_spatial=False).apply_directory(_GLOBAL_MIGRATIONS)

    walking = _insert_draft(
        con,
        {
            "name": "w",
            "street_network": {"profile": "walking", "simplify": True},
            "target_year": 2026,
        },
    )
    cycling = _insert_draft(
        con, {"name": "c", "street_network": {"profile": "cycling"}}
    )
    sectionless = _insert_draft(con, {"name": "s"})
    null_draft = _insert_draft(con, None)

    # A fresh DB has the migration applied before any drafts exist; existing
    # deployments run it against real rows. Re-execute the body directly to
    # exercise the UPDATE against the seeded shapes.
    con.execute(_MIGRATION_0007.read_text(encoding="utf-8"))

    assert _profile(con, walking) == "ghsci_pedestrian"
    # Sibling keys survive the merge patch.
    row = con.execute(
        "SELECT json_extract_string(draft_config_json, '$.street_network.simplify'),"
        "       json_extract_string(draft_config_json, '$.target_year') "
        "FROM projects WHERE id = ?",
        [walking],
    ).fetchone()
    assert row == ("true", "2026")
    # Everything else untouched.
    assert _profile(con, cycling) == "cycling"
    assert _profile(con, sectionless) is None
    assert _profile(con, null_draft) is None
