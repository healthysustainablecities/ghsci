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


#: The four rewrites no migration may contain, in any series. Each one destroys
#: or rewrites data that a deployed database already holds.
_REWRITE = (
    r"DROP\s+(?:TABLE|INDEX)|UPDATE\s+[^;]+\s+SET|"
    r"CREATE\s+(?:TABLE|INDEX|SCHEMA)\s+IF\s+NOT\s+EXISTS"
)
#: EVERY series is forward-only now, not just identity.
#:
#: `auth.sqlite` was the only one treated that way, on the grounds that the
#: others were "disposable" — dev databases you delete and rebuild, so a schema
#: change could be made by editing the baseline that declares the table. That
#: premise was false for any deployment holding real work. Editing
#: `global/0001` and `control_sqlite/0001` to scope project codenames by owner
#: bricked production: the runner saw checksum drift on an already-applied
#: migration and refused to open the database, which is exactly what it should
#: do. The recovery was a data reset.
#:
#: So the rule is uniform. One additive form is permitted — `ALTER TABLE … ADD
#: COLUMN` — and only that one: `RENAME TO`, `DROP COLUMN` and `ADD CONSTRAINT`
#: stay forbidden, as do the four rewrites, because destroying data in a store
#: somebody is using is precisely what this test exists to prevent.
_FORBIDDEN_FORWARD_ONLY = re.compile(
    rf"\b(?:ALTER\s+TABLE(?!\s+\w+(?:\.\w+)?\s+ADD\s+COLUMN)|{_REWRITE})\b",
    re.IGNORECASE | re.DOTALL,
)

#: Reviewed exemptions, one file at a time. A forward migration that DROPs is
#: the legal way to remove a table — forbidding it everywhere is what pushed
#: #293 into editing an applied baseline instead, which bricked databases.
#: Adding a file here is a deliberate review event: name the file, and the
#: drop must target something demonstrably safe to destroy, or the UPDATE must
#: leave every row meaning what it meant before.
_REVIEWED_EXEMPTIONS = frozenset(
    {
        # Empty registry table (no rows anywhere, readers deleted in #288);
        # forward re-expression of #293's baseline edit.
        "project/0013_drop_dataset_preset.sql",
        # Drops `observation.lineage_json` AFTER copying every non-empty value
        # into `curated.observation_lineage`, in the same migration — so this
        # relocates provenance rather than destroying it, which is the property
        # this list asks for. Measured motive: the column was 330 B of a 516 B
        # row and the value paths never read it (13,227 heap pages against
        # 4,672 for the same rows). The Postgres half is storage_postgres
        # migration 0010.
        "project/0015_observation_provenance_side_table.sql",
        # UPDATEs drafts that have no `aggregation` section to the one they
        # already resolved to (the fishnet, ProjectConfig's default until the
        # canonical lattice replaced it), so no stored draft changes meaning
        # and none silently moves grid. Reviewed 2026-10-06 (Rossano). The
        # Postgres half is storage_postgres migration 0017.
        "global/0002_pin_implicit_draft_aggregation.sql",
        # UPDATEs drafts missing `methodology` or `aggregation` to the value each
        # already resolved to (legacy_v0, the Standard grid: ProjectConfig's
        # defaults until legacy GHSCI 4.16's replaced them), key by key, so no
        # stored draft changes meaning. Reviewed 2026-10-08 (Rossano). The
        # Postgres half is storage_postgres migration 0018.
        "global/0003_pin_implicit_draft_defaults.sql",
        # UPDATEs drafts missing `methodology` or `aggregation` to the value each
        # already resolved to (legacy_v4_16, legacy GHSCI's grid: ProjectConfig's
        # defaults until the GHSCI method's came back, ADR 0021), key by key, so
        # no stored draft changes meaning. Decided 2026-11-08 (Rossano). The
        # Postgres half is storage_postgres migration 0025.
        "global/0004_pin_legacy_defaults.sql",
        # Drops `incidents`, `tasks`, `runs`, `project_config_snapshot` and
        # `projects` from the global DuckDB store: ADR 0026 moved projects to
        # the control plane and left these frozen, now read and written by no
        # code. `project_layers_manifest` stays. Decided 2026-12-14 (Rossano).
        # The Postgres half is storage_postgres migration 0026.
        "global/0005_drop_frozen_tables.sql",
        # Drops `workflow_events` and its allocator `workflow_runs.
        # next_event_sequence`: a log written for an SSE stream that was never
        # served, read by no code path, whose rows restate status changes the
        # workflow/phase/task rows already hold. Decided 2026-10-08 (Rossano).
        # Control plane only: Postgres never had the table.
        "control_sqlite/0008_drop_workflow_events.sql",
        # Rebuilds `cache_project_sources` to drop its foreign key to
        # `cache_sources` and key pins by source part: SQLite drops a foreign
        # key only by rebuilding the table. Every row is copied before the old
        # table is dropped and renamed over, and the view reading it is
        # recreated verbatim, so no pin is lost. Unified source pins design,
        # 2026-12-07; the rebuild approved by the owner.
        "control_sqlite/0013_unified_source_pins.sql",
        # Drops `control_plane_import`, the marker of the one-time project
        # import (0014, ADR 0026), deleted with the import itself: no
        # compatibility path, nothing reads or writes it. Decided 2026-12-14
        # (Rossano). Control plane only.
        "control_sqlite/0015_drop_control_plane_import.sql",
        # UPDATEs `ingestion_run.parameters_json` to remove only
        # `transitland_api_key`: a deployment credential the GTFS loader's
        # params used to carry into every stored run. Every other key and value
        # stays as it was, and no run's lineage depended on the key. Decided
        # with the GTFS secrets change (#672, 2026-10-13). The Postgres half is
        # storage_postgres migration 0020.
        "project/0017_scrub_gtfs_secret.sql",
        # Drops the grid block pyramid 0016 created (two tables and their RTREE):
        # derived data no code reads once value rasters (ADR 0027) replaced it,
        # so nothing is lost. Raster value tiles plan, 2026-12-15. The Postgres
        # half is storage_postgres migration 0026.
        "project/0019_drop_grid_pyramid.sql",
        # The UPDATE removes a square's copy of its population, which is now read
        # from the grid's layer only (ADR 0028). No value is left with another
        # meaning, and the project asks for the run that stores the layer.
        "project/0020_grid_layers.sql",
    }
)


@pytest.mark.unit
def test_migrations_never_rewrite_history() -> None:
    """Every series migrates forward; none may rewrite what is already applied.
    See the constants above."""

    root = Path(__file__).resolve().parents[3] / "src/ghsci/migrations/v1"
    for path in sorted(root.rglob("*.sql")):
        if path.relative_to(root).as_posix() in _REVIEWED_EXEMPTIONS:
            continue
        forbidden = _FORBIDDEN_FORWARD_ONLY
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
    assert (
        _FORBIDDEN_FORWARD_ONLY.search(
            "ALTER TABLE catalog.loader_output_manifest ADD COLUMN manifest_version INTEGER"
        )
        is None
    )
    for destructive in (
        "ALTER TABLE auth_invite RENAME TO auth_invitation",
        "ALTER TABLE auth_invite DROP COLUMN purpose",
        "ALTER TABLE catalog.loader_output_manifest DROP COLUMN feature_count",
        "DROP TABLE auth_invite",
        "UPDATE auth_invite SET purpose = 'invite'",
    ):
        assert _FORBIDDEN_FORWARD_ONLY.search(destructive) is not None, destructive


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
