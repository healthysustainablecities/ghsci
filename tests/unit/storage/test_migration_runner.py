"""Tier 2 — migration runner: apply, idempotency, checksum drift, rollback."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from ghsci.storage.duckdb.migrations import (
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
