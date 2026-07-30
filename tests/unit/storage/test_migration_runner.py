"""Tier 2 — migration runner: apply, idempotency, checksum drift, rollback."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from ghsci.storage.duckdb.migrations import (
    Migration,
    MigrationChecksumMismatch,
    MigrationRunner,
    discover_migrations,
)


@pytest.fixture
def conn() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(":memory:")


def _write(directory: Path, name: str, sql: str) -> None:
    (directory / name).write_text(sql, encoding="utf-8")


@pytest.mark.unit
def test_apply_in_lexical_order(
    tmp_path: Path, conn: duckdb.DuckDBPyConnection
) -> None:
    _write(tmp_path, "0001_a.sql", "CREATE TABLE a (id INTEGER);")
    _write(tmp_path, "0002_b.sql", "CREATE TABLE b (id INTEGER);")

    runner = MigrationRunner(conn)
    applied = runner.apply_directory(tmp_path)

    assert [m.id for m in applied] == ["0001_a.sql", "0002_b.sql"]
    tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
    assert {"a", "b", "_migration"} <= tables


@pytest.mark.unit
def test_idempotent_reapply(tmp_path: Path, conn: duckdb.DuckDBPyConnection) -> None:
    _write(tmp_path, "0001_x.sql", "CREATE TABLE x (id INTEGER);")
    runner = MigrationRunner(conn)
    runner.apply_directory(tmp_path)

    second = runner.apply_directory(tmp_path)
    assert second == []  # nothing new to apply
    rowcount = conn.execute("SELECT COUNT(*) FROM _migration").fetchone()
    assert rowcount is not None and rowcount[0] == 1


@pytest.mark.unit
def test_checksum_drift_rejected(
    tmp_path: Path, conn: duckdb.DuckDBPyConnection
) -> None:
    _write(tmp_path, "0001_y.sql", "CREATE TABLE y (id INTEGER);")
    MigrationRunner(conn).apply_directory(tmp_path)

    # User edits a published migration in place — recovery is a new
    # additive migration, not silent re-apply.
    _write(tmp_path, "0001_y.sql", "CREATE TABLE y (id INTEGER, name TEXT);")
    with pytest.raises(MigrationChecksumMismatch) as exc:
        MigrationRunner(conn).apply_directory(tmp_path)
    assert exc.value.migration_id == "0001_y.sql"


@pytest.mark.unit
def test_failed_migration_rolls_back(
    tmp_path: Path, conn: duckdb.DuckDBPyConnection
) -> None:
    _write(tmp_path, "0001_ok.sql", "CREATE TABLE ok (id INTEGER);")
    _write(tmp_path, "0002_bad.sql", "INVALID SQL DEFINITELY;")

    runner = MigrationRunner(conn)
    with pytest.raises(Exception):  # noqa: B017 — DuckDB raises a CatalogException
        runner.apply_directory(tmp_path)

    # The first migration succeeded; the second neither created any
    # tables nor wrote a tracking row.
    tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
    assert "ok" in tables
    rowcount = conn.execute("SELECT COUNT(*) FROM _migration").fetchone()
    assert rowcount is not None and rowcount[0] == 1


@pytest.mark.unit
def test_discover_returns_empty_for_missing_directory(tmp_path: Path) -> None:
    assert discover_migrations(tmp_path / "does-not-exist") == []


@pytest.mark.unit
def test_spatial_extension_loaded_at_construction(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    """Migrations later in the v1 set use GEOMETRY / R-tree, so the
    runner must guarantee the extension is loaded before any DDL runs."""

    MigrationRunner(conn)  # constructor loads spatial
    rows = conn.execute(
        "SELECT loaded FROM duckdb_extensions() WHERE extension_name = 'spatial'"
    ).fetchone()
    assert rows is not None and rows[0] is True


@pytest.mark.unit
def test_migration_rollback_failure_does_not_replace_the_original_error() -> None:
    """Migrations run at EVERY project open, so a failure here is the first
    thing an operator sees.

    The old hand-rolled shape was ``except Exception: con.execute("ROLLBACK");
    raise`` — and if that ROLLBACK itself raised (what happens on an invalidated
    instance) it replaced the migration's real failure with a rollback error,
    losing the diagnosis at the exact moment it mattered. Routing through the
    shared ``atomic()`` preserves the original and records the rollback failure
    as a note instead.
    """

    class _RollbackBreaks:
        """Fails the migration, then fails its rollback with a non-duckdb error."""

        def __init__(self) -> None:
            self._rollbacks = 0

        def execute(self, sql: str, *args: object, **kwargs: object) -> object:
            upper = sql.strip().upper()
            if upper.startswith("ROLLBACK"):
                self._rollbacks += 1
                if self._rollbacks >= 2:  # not the defensive entry rollback
                    raise RuntimeError("rollback lost the connection")
                return self
            if "BOOM" in sql:
                raise ValueError("the real migration failure")
            return self

        def fetchall(self) -> list[object]:
            return []

    con = _RollbackBreaks()
    runner = MigrationRunner.__new__(MigrationRunner)
    runner._con = con  # type: ignore[attr-defined]

    migration = Migration(
        id="9999_boom.sql",
        path=Path("9999_boom.sql"),
        sql="SELECT BOOM;",
        checksum="deadbeef",
    )
    runner.applied = lambda: {}  # type: ignore[method-assign]

    with pytest.raises(ValueError) as excinfo:
        runner.apply_migrations([migration])

    assert str(excinfo.value) == "the real migration failure"
    notes = getattr(excinfo.value, "__notes__", [])
    assert any("rollback also failed" in note for note in notes), notes
