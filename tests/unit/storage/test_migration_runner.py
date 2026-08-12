"""Tier 2 — migration runner: apply, idempotency, checksum drift, rollback."""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from ghsci.storage.duckdb.migrations import (
    Migration,
    MigrationChecksumMismatch,
    MigrationError,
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

    # Fresh bootstrap is one transaction: a late failure leaves no partial
    # domain schema and records no migration rows.
    tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
    assert "ok" not in tables
    rowcount = conn.execute("SELECT COUNT(*) FROM _migration").fetchone()
    assert rowcount is not None and rowcount[0] == 0


@pytest.mark.unit
def test_discover_rejects_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(MigrationError, match="directory not found"):
        discover_migrations(tmp_path / "does-not-exist")


#: The four rewrites a DISPOSABLE baseline must never contain. It states its
#: final shape directly, so an `ALTER` in one is a history nobody needs.
_REWRITE = (
    r"DROP\s+(?:TABLE|INDEX)|UPDATE\s+[^;]+\s+SET|"
    r"CREATE\s+(?:TABLE|INDEX|SCHEMA)\s+IF\s+NOT\s+EXISTS"
)
_FORBIDDEN = re.compile(rf"\b(?:ALTER\s+TABLE|{_REWRITE})\b", re.IGNORECASE | re.DOTALL)
#: The identity series is the one that is NOT disposable: `auth.sqlite` survives
#: every data reset by construction (`0001_identity.sql`), so its migrations are
#: applied on running deployments and can never be edited afterwards. A series
#: like that cannot state a final shape — it can only move forward, which is
#: what `MigrationChecksumMismatch` already tells an operator to do. So one
#: additive form is permitted here, and ONLY that one: `RENAME TO`,
#: `DROP COLUMN` and `ADD CONSTRAINT` stay forbidden, as do the other three
#: rewrites, because destroying data in the store that outlives every reset is
#: precisely what this test exists to prevent.
_FORBIDDEN_FORWARD_ONLY = re.compile(
    rf"\b(?:ALTER\s+TABLE(?!\s+\w+\s+ADD\s+COLUMN)|{_REWRITE})\b",
    re.IGNORECASE | re.DOTALL,
)


@pytest.mark.unit
def test_clean_start_baselines_have_no_historical_rewrites() -> None:
    """A disposable-schema baseline states the final shape directly; the
    identity series migrates forward. See the constants above."""

    root = Path(__file__).resolve().parents[3] / "src/ghsci/migrations/v1"
    for path in sorted(root.rglob("*.sql")):
        # Per path, not per pattern: a regex cannot be conditional on where the
        # file it is matching lives.
        forbidden = (
            _FORBIDDEN_FORWARD_ONLY
            if path.is_relative_to(root / "auth")
            else _FORBIDDEN
        )
        body = "\n".join(
            line
            for line in path.read_text().splitlines()
            if not line.lstrip().startswith("--")
        )
        assert forbidden.search(body) is None, f"historical rewrite in {path}"


@pytest.mark.unit
def test_the_forward_only_carve_out_is_only_for_adding_columns() -> None:
    """The exemption is one form wide. A future auth migration that renames or
    drops must still fail — the carve-out exists so a column can be ADDED to a
    table holding production identity rows, not so that table can be rewritten.
    """

    assert (
        _FORBIDDEN_FORWARD_ONLY.search("ALTER TABLE auth_invite ADD COLUMN x TEXT")
        is None
    )
    # …including across the line break a formatter may introduce.
    assert (
        _FORBIDDEN_FORWARD_ONLY.search("ALTER TABLE auth_invite\n  ADD COLUMN x TEXT")
        is None
    )
    for destructive in (
        "ALTER TABLE auth_invite RENAME TO auth_invitation",
        "ALTER TABLE auth_invite DROP COLUMN purpose",
        "DROP TABLE auth_invite",
        "UPDATE auth_invite SET purpose = 'invite'",
    ):
        assert _FORBIDDEN_FORWARD_ONLY.search(destructive) is not None, destructive
    # And the disposable series keeps the original, stricter rule.
    assert _FORBIDDEN.search("ALTER TABLE t ADD COLUMN x TEXT") is not None


@pytest.mark.unit
def test_baseline_numbers_are_contiguous_per_database() -> None:
    root = Path(__file__).resolve().parents[3] / "src/ghsci/migrations/v1"
    for directory in sorted(path for path in root.iterdir() if path.is_dir()):
        numbers = [int(path.name[:4]) for path in sorted(directory.glob("*.sql"))]
        assert numbers == list(range(1, len(numbers) + 1)), (
            f"non-contiguous baseline in {directory}: {numbers}"
        )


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
