"""The pre-#293-window upgrade contract.

#293/#294 edited applied baselines in place, so every database stamped before
the edit refused to open. PR "restore migration history" reverted the baselines
byte-for-byte and re-expressed the schema change as forward ``0013``. These
tests pin the two behaviours that repair depends on:

* a database stamped under the restored baselines WITHOUT later forward
  migrations (i.e. any pre-window deployment) upgrades by applying exactly
  those migrations;
* an edited already-applied baseline is still rejected loudly.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import duckdb
import pytest

from ghsci.storage._migrations import MigrationChecksumMismatch
from ghsci.storage.duckdb.migrations import MigrationRunner

_PROJECT_SERIES = (
    Path(__file__).resolve().parents[3] / "src/ghsci/migrations/v1/project"
)
_TAIL = "0013_drop_dataset_preset.sql"
_PUBLICATION_TAIL = "0014_indicator_result_generations.sql"


def _catalog_tables(con: duckdb.DuckDBPyConnection) -> set[str]:
    return {
        row[0]
        for row in con.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema='catalog'"
        ).fetchall()
    }


@pytest.mark.contract
def test_pre_window_database_upgrades_by_applying_only_the_tail(
    tmp_path: Path,
) -> None:
    old_tree = tmp_path / "pre_window"
    old_tree.mkdir()
    series = sorted(_PROJECT_SERIES.glob("*.sql"))
    for sql in series:
        if sql.name < _TAIL:
            shutil.copy(sql, old_tree / sql.name)

    db = tmp_path / "project.duckdb"
    con = duckdb.connect(str(db))
    MigrationRunner(con).apply_directory(old_tree)
    assert "dataset_preset" in _catalog_tables(con)
    con.close()

    con = duckdb.connect(str(db))
    newly = MigrationRunner(con).apply_directory(_PROJECT_SERIES)
    assert [m.id for m in newly] == [sql.name for sql in series if sql.name >= _TAIL]
    assert "dataset_preset" not in _catalog_tables(con)
    con.close()


@pytest.mark.contract
def test_editing_an_applied_baseline_is_still_rejected(tmp_path: Path) -> None:
    db = tmp_path / "project.duckdb"
    con = duckdb.connect(str(db))
    MigrationRunner(con).apply_directory(_PROJECT_SERIES)
    con.close()

    edited_tree = tmp_path / "edited"
    shutil.copytree(_PROJECT_SERIES, edited_tree)
    baseline = edited_tree / "0001_canonical.sql"
    baseline.write_text(baseline.read_text() + "\n-- drift\n")

    con = duckdb.connect(str(db))
    try:
        with pytest.raises(MigrationChecksumMismatch):
            MigrationRunner(con).apply_directory(edited_tree)
    finally:
        con.close()


@pytest.mark.contract
def test_indicator_publication_upgrade_preserves_latest_serving_results(
    tmp_path: Path,
) -> None:
    """The forward migration seeds one coherent pointer from the old view."""
    old_tree = tmp_path / "before_publication"
    old_tree.mkdir()
    for sql in sorted(_PROJECT_SERIES.glob("*.sql")):
        if sql.name < _PUBLICATION_TAIL:
            shutil.copy(sql, old_tree / sql.name)

    con = duckdb.connect(str(tmp_path / "publication.duckdb"))
    MigrationRunner(con).apply_directory(old_tree)
    con.execute(
        "INSERT INTO curated.indicator_definition "
        "(slug, name, version, status, computation_kind, implementation_ref, "
        "result_grain, value_type) VALUES "
        "('metric', 'Metric', '1', 'active', 'direct', 'tests:metric', "
        "'grid_cell', 'numeric')"
    )
    snapshot = uuid4()
    older, newer = uuid4(), uuid4()
    completed = datetime.now(UTC)
    for result_set_id, fingerprint, completed_at in (
        (older, "old", completed),
        (newer, "new", completed + timedelta(seconds=1)),
    ):
        con.execute(
            "INSERT INTO curated.indicator_result_set "
            "(id, indicator_slug, task_run_id, scenario_id, network_mode, "
            "config_snapshot_id, parameters_hash, input_fingerprint, "
            "code_version, status, completed_at) "
            "VALUES (?, 'metric', ?, NULL, 'walking', ?, 'h', ?, 'test', "
            "'succeeded', ?)",
            [result_set_id, uuid4(), snapshot, fingerprint, completed_at],
        )
    assert con.execute("SELECT id FROM serving.indicator_result_set_v").fetchone() == (
        newer,
    )

    shutil.copy(_PROJECT_SERIES / _PUBLICATION_TAIL, old_tree)
    newly = MigrationRunner(con).apply_directory(old_tree)

    assert [migration.id for migration in newly] == [_PUBLICATION_TAIL]
    assert con.execute("SELECT id FROM serving.indicator_result_set_v").fetchall() == [
        (newer,)
    ]
    assert con.execute(
        "SELECT count(*) FROM curated.indicator_result_publication"
    ).fetchone() == (1,)
    con.close()
