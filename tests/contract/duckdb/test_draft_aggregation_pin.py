"""Migration ``global/0002``: drafts that never chose a grid keep the fishnet.

ProjectConfig's default analysis grid moved from the metric fishnet to the
canonical lattice. A stored draft without an ``aggregation`` section would follow
the new default on its next run, so the migration writes the fishnet into exactly
those drafts, and into nothing else. The Postgres expression (``0017``) is pinned
on the same cases by ``tests/integration/test_postgres_draft_aggregation_pin.py``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from uuid import uuid4

import duckdb
import pytest

from ghsci.settings.draft import normalize_draft
from ghsci.storage.duckdb.migrations import MigrationRunner

_GLOBAL_SERIES = Path(__file__).resolve().parents[3] / "src/ghsci/migrations/v1/global"
_PIN = "0002_pin_implicit_draft_aggregation.sql"
_FISHNET = {"method": "metric_regular"}

# (label, stored draft, whether the migration pins it, grid it must resolve to)
CASES: list[tuple[str, object, bool, str | None]] = [
    (
        "never chose",
        {"name": "a", "population": {"round_value": False}},
        True,
        "metric_regular",
    ),
    ("population null", {"name": "b", "population": None}, True, "metric_regular"),
    (
        "chose the standard grid",
        {
            "aggregation": {
                "method": "canonical",
                "active_grid_name": "g1_mollweide_200m",
            }
        },
        False,
        "canonical",
    ),
    (
        "chose a 30 m fishnet",
        {"aggregation": {"method": "metric_regular", "grid_size_m": 30}},
        False,
        "metric_regular",
    ),
    # Pre-`aggregation` drafts: draft.py moves these keys at read, so the stored
    # bytes stay as they are and the grid comes from the legacy keys.
    (
        "legacy canonical keys",
        {"population": {"grid_method": "canonical"}},
        False,
        "canonical",
    ),
    (
        "legacy grain only",
        {"population": {"grid_size_m": 250}},
        False,
        "metric_regular",
    ),
    ("explicit null", {"aggregation": None}, False, None),
    ("no draft", None, False, None),
]


@pytest.mark.contract
def test_upgrade_pins_only_drafts_that_never_chose_a_grid(tmp_path: Path) -> None:
    pre = tmp_path / "pre"
    pre.mkdir()
    for sql in sorted(_GLOBAL_SERIES.glob("*.sql")):
        if sql.name != _PIN:
            shutil.copy(sql, pre / sql.name)

    db = tmp_path / "global.duckdb"
    con = duckdb.connect(str(db))
    MigrationRunner(con, load_spatial=False).apply_directory(pre)
    ids = {label: str(uuid4()) for label, *_ in CASES}
    for i, (label, draft, _pinned, _grid) in enumerate(CASES):
        con.execute(
            "INSERT INTO projects (id, codename, name, draft_config_json) "
            "VALUES (?, ?, ?, ?)",
            [ids[label], f"p{i}", label, None if draft is None else json.dumps(draft)],
        )
    con.close()

    con = duckdb.connect(str(db))
    newly = MigrationRunner(con, load_spatial=False).apply_directory(_GLOBAL_SERIES)
    assert [m.id for m in newly] == [_PIN]
    for label, draft, pinned, grid in CASES:
        row = con.execute(
            "SELECT draft_config_json FROM projects WHERE id = ?", [ids[label]]
        ).fetchone()
        assert row is not None
        stored = None if row[0] is None else json.loads(row[0])
        expected = {**draft, "aggregation": _FISHNET} if pinned else draft  # type: ignore[dict-item]
        assert stored == expected, label
        if grid is not None:
            assert normalize_draft(stored)["aggregation"]["method"] == grid, label
    con.close()
