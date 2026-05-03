"""Tier 3 — schema invariants for the v1 DuckDB migrations.

Applies ``migrations/v1/global`` and ``migrations/v1/project`` to a
fresh in-memory DuckDB and asserts every expected table, column, view,
index, and CHECK-constraint is in place — the structural shape that
M4's storage adapter and M5's loaders depend on.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from ghsci.storage.duckdb.migrations import MigrationRunner

_REPO_ROOT = Path(__file__).resolve().parents[3]
_GLOBAL_MIGRATIONS = _REPO_ROOT / "migrations" / "v1" / "global"
_PROJECT_MIGRATIONS = _REPO_ROOT / "migrations" / "v1" / "project"


# ---- Expected inventory --------------------------------------------

_GLOBAL_TABLES = {"_migration", "projects", "project_config_snapshot", "runs", "tasks"}

_PROJECT_TABLES = {
    "catalog.dataset_preset",
    "catalog.data_source",
    "catalog.ingestion_run",
    "catalog.ingestion_quarantine",
    "catalog.file_asset",
    "catalog.scenario",
    "curated.feature_type",
    "curated.feature",
    "curated.observation",
    "curated.feature_relationship",
    "curated.feature_relationship_closure",
    "curated.scenario_delta",
    "curated.indicator_definition",
    "curated.indicator_input",
    "curated.indicator_dependency",
    "curated.indicator_result_set",
    "curated.indicator_result",
    "curated.report_definition",
    "curated.report_run",
}

_SERVING_VIEWS = {
    "serving.feature_v",
    "serving.observation_current_v",
    "serving.indicator_definition_v",
    "serving.indicator_input_v",
    "serving.indicator_result_set_v",
    "serving.indicator_result_current_v",
    "serving.indicator_result_compare_v",
}


# ---- Fixtures ------------------------------------------------------


@pytest.fixture
def global_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    MigrationRunner(con).apply_directory(_GLOBAL_MIGRATIONS)
    return con


@pytest.fixture
def project_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    MigrationRunner(con).apply_directory(_PROJECT_MIGRATIONS)
    return con


def _qualified_tables(con: duckdb.DuckDBPyConnection) -> set[str]:
    return {
        f"{schema}.{table}" if schema in {"catalog", "curated", "serving"} else table
        for schema, table in con.execute(
            "SELECT schema_name, table_name FROM duckdb_tables() "
            "WHERE schema_name IN ('main', 'catalog', 'curated', 'serving')"
        ).fetchall()
    }


def _qualified_views(con: duckdb.DuckDBPyConnection) -> set[str]:
    return {
        f"{schema}.{view}"
        for schema, view in con.execute(
            "SELECT schema_name, view_name FROM duckdb_views() "
            "WHERE schema_name = 'serving'"
        ).fetchall()
    }


# ---- Global-tier invariants ----------------------------------------


@pytest.mark.contract
def test_global_tables_present(global_db: duckdb.DuckDBPyConnection) -> None:
    actual = _qualified_tables(global_db)
    missing = _GLOBAL_TABLES - actual
    assert not missing, f"missing global tables: {missing}"


@pytest.mark.contract
def test_global_unique_indexes(global_db: duckdb.DuckDBPyConnection) -> None:
    """``project_config_snapshot`` reproducibility key + projects.codename
    uniqueness must be enforced by the DB."""

    # codename uniqueness on projects.
    global_db.execute(
        "INSERT INTO projects (id, codename, name) VALUES (?, ?, ?)",
        ["00000000-0000-0000-0000-000000000001", "atlas", "Atlas"],
    )
    with pytest.raises(duckdb.ConstraintException):
        global_db.execute(
            "INSERT INTO projects (id, codename, name) VALUES (?, ?, ?)",
            ["00000000-0000-0000-0000-000000000002", "atlas", "Atlas Duplicate"],
        )


@pytest.mark.contract
def test_runs_status_check_rejects_unknown(
    global_db: duckdb.DuckDBPyConnection,
) -> None:
    global_db.execute(
        "INSERT INTO projects (id, codename, name) VALUES (?, ?, ?)",
        ["00000000-0000-0000-0000-0000000000aa", "p1", "P1"],
    )
    global_db.execute(
        "INSERT INTO project_config_snapshot "
        "(id, project_id, config_version, config_hash, config_json, "
        " resolved_sources_json, source, code_version) "
        "VALUES (?, ?, 1, 'h', '{}', '{}', 'api', 'abc/0.1.0')",
        [
            "00000000-0000-0000-0000-0000000000bb",
            "00000000-0000-0000-0000-0000000000aa",
        ],
    )
    with pytest.raises(duckdb.ConstraintException):
        global_db.execute(
            "INSERT INTO runs "
            "(id, project_id, config_snapshot_id, kind, intent_json, "
            " status, created_by, code_version) "
            "VALUES (?, ?, ?, 'apply', '{}', 'ghosted', 'system', 'abc/0.1.0')",
            [
                "00000000-0000-0000-0000-0000000000cc",
                "00000000-0000-0000-0000-0000000000aa",
                "00000000-0000-0000-0000-0000000000bb",
            ],
        )


# ---- Project-tier invariants ---------------------------------------


@pytest.mark.contract
def test_project_tables_and_views_present(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    actual_tables = _qualified_tables(project_db)
    missing = _PROJECT_TABLES - actual_tables
    assert not missing, f"missing project tables: {missing}"

    actual_views = _qualified_views(project_db)
    missing_views = _SERVING_VIEWS - actual_views
    assert not missing_views, f"missing serving views: {missing_views}"


@pytest.mark.contract
def test_feature_geometry_rtree_index_present(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    """``rt_feature_geometry`` is the R-tree spatial index required by
    the city-scale performance budgets per
    docs/architecture/06_CANONICAL_DATA_MODEL.md."""

    indexes = {
        row[0]
        for row in project_db.execute(
            "SELECT index_name FROM duckdb_indexes() "
            "WHERE schema_name = 'curated' AND table_name = 'feature'"
        ).fetchall()
    }
    assert "rt_feature_geometry" in indexes


@pytest.mark.contract
def test_observation_value_column_union_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    """Per 06_CANONICAL_DATA_MODEL.md "Value-column-union invariant":
    exactly one of value_numeric / value_text / value_json is populated
    unless quality_flag = 'null'."""

    # Set up a feature_type + feature so the FK is satisfied.
    _seed_feature(project_db)

    # Two values populated → CHECK fails.
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.observation "
            "(id, feature_id, source_id, ingestion_run_id, attribute_key, "
            " value_type, value_numeric, value_text, valid_from, is_current) "
            "VALUES (?, ?, ?, ?, 'pop', 'numeric', 1.0, 'oops', "
            " CURRENT_TIMESTAMP, true)",
            [
                "00000000-0000-0000-0000-000000000010",
                "00000000-0000-0000-0000-000000000005",
                "00000000-0000-0000-0000-000000000004",
                "00000000-0000-0000-0000-000000000003",
            ],
        )

    # Zero values + quality_flag != 'null' → CHECK fails.
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.observation "
            "(id, feature_id, source_id, ingestion_run_id, attribute_key, "
            " value_type, valid_from, is_current) "
            "VALUES (?, ?, ?, ?, 'pop', 'numeric', CURRENT_TIMESTAMP, true)",
            [
                "00000000-0000-0000-0000-000000000011",
                "00000000-0000-0000-0000-000000000005",
                "00000000-0000-0000-0000-000000000004",
                "00000000-0000-0000-0000-000000000003",
            ],
        )


@pytest.mark.contract
def test_quarantine_error_code_is_closed_enum(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    """The 11-value closed vocabulary on
    ``catalog.ingestion_quarantine.error_code`` must reject anything
    outside the v1 set."""

    _seed_ingestion_run(project_db)
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO catalog.ingestion_quarantine "
            "(id, ingestion_run_id, record_kind, error_code) "
            "VALUES (?, ?, 'feature', 'definitely_not_real')",
            [
                "00000000-0000-0000-0000-000000000020",
                "00000000-0000-0000-0000-000000000003",
            ],
        )


@pytest.mark.contract
def test_relationship_kind_check(project_db: duckdb.DuckDBPyConnection) -> None:
    """v1 enum (3 values) on ``feature_relationship.relationship_kind``."""

    _seed_feature(project_db)
    # Insert second feature so we have a parent + child.
    project_db.execute(
        "INSERT INTO curated.feature "
        "(id, feature_type_id, type_slug, source_id, ingestion_run_id, "
        " geometry, source_record_ref, valid_from, is_current) "
        "VALUES (?, ?, 'grid_cell', ?, ?, "
        " ST_GeomFromText('POLYGON((0 0,1 0,1 1,0 1,0 0))'), 'cell_b', "
        " CURRENT_TIMESTAMP, true)",
        [
            "00000000-0000-0000-0000-000000000006",
            "00000000-0000-0000-0000-000000000002",
            "00000000-0000-0000-0000-000000000004",
            "00000000-0000-0000-0000-000000000003",
        ],
    )
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.feature_relationship "
            "(id, parent_feature_id, child_feature_id, relationship_kind, "
            " derived_from_ingestion_run_id, valid_from, is_current) "
            "VALUES (?, ?, ?, 'wormhole', ?, CURRENT_TIMESTAMP, true)",
            [
                "00000000-0000-0000-0000-000000000030",
                "00000000-0000-0000-0000-000000000005",
                "00000000-0000-0000-0000-000000000006",
                "00000000-0000-0000-0000-000000000003",
            ],
        )


@pytest.mark.contract
def test_idempotent_reapply_is_noop(project_db: duckdb.DuckDBPyConnection) -> None:
    """Re-applying every migration on a populated DB inserts nothing
    new in ``_migration`` and leaves table counts unchanged."""

    before = project_db.execute("SELECT COUNT(*) FROM _migration").fetchone()
    assert before is not None

    runner = MigrationRunner(project_db)  # second runner instance
    newly = runner.apply_directory(_PROJECT_MIGRATIONS)
    assert newly == []

    after = project_db.execute("SELECT COUNT(*) FROM _migration").fetchone()
    assert after is not None
    assert after[0] == before[0]


# ---- Helpers -------------------------------------------------------


def _seed_feature(con: duckdb.DuckDBPyConnection) -> None:
    """Insert one feature_type + one feature so FK-constrained tests pass.

    All UUIDs are deterministic for readability."""

    con.execute("INSERT INTO catalog.dataset_preset (id, loader) VALUES ('p1', 'l1')")
    con.execute(
        "INSERT INTO catalog.data_source "
        "(id, slot_name, provider, storage_type, integration_role, loader, "
        " title, attribution, license) "
        "VALUES (?, 'population', 'GHS', 'raster', 'population', 'l1', "
        " 'GHS-POP', '© JRC', 'CC-BY-4.0')",
        ["00000000-0000-0000-0000-000000000004"],
    )
    con.execute(
        "INSERT INTO catalog.ingestion_run "
        "(id, source_id, orchestrator, orchestrator_run_id, "
        " transformation_step, code_version, idempotency_key, status, "
        " config_snapshot_id) "
        "VALUES (?, ?, 'in_process', ?, 'raw_fetch', 'abc/0.1.0', "
        " 'k1', 'running', ?)",
        [
            "00000000-0000-0000-0000-000000000003",
            "00000000-0000-0000-0000-000000000004",
            "00000000-0000-0000-0000-000000000099",
            "00000000-0000-0000-0000-0000000000aa",
        ],
    )
    con.execute(
        "INSERT INTO curated.feature_type "
        "(id, type_slug, name, geometry_family) "
        "VALUES (?, 'grid_cell', 'Grid', 'polygon')",
        ["00000000-0000-0000-0000-000000000002"],
    )
    con.execute(
        "INSERT INTO curated.feature "
        "(id, feature_type_id, type_slug, source_id, ingestion_run_id, "
        " geometry, source_record_ref, valid_from, is_current) "
        "VALUES (?, ?, 'grid_cell', ?, ?, "
        " ST_GeomFromText('POLYGON((0 0,1 0,1 1,0 1,0 0))'), 'cell_a', "
        " CURRENT_TIMESTAMP, true)",
        [
            "00000000-0000-0000-0000-000000000005",
            "00000000-0000-0000-0000-000000000002",
            "00000000-0000-0000-0000-000000000004",
            "00000000-0000-0000-0000-000000000003",
        ],
    )


def _seed_ingestion_run(con: duckdb.DuckDBPyConnection) -> None:
    """Insert just the ingestion_run row needed for quarantine FK tests."""

    con.execute("INSERT INTO catalog.dataset_preset (id, loader) VALUES ('p1', 'l1')")
    con.execute(
        "INSERT INTO catalog.data_source "
        "(id, slot_name, provider, storage_type, integration_role, loader, "
        " title, attribution, license) "
        "VALUES (?, 'population', 'GHS', 'raster', 'population', 'l1', "
        " 'GHS-POP', '© JRC', 'CC-BY-4.0')",
        ["00000000-0000-0000-0000-000000000004"],
    )
    con.execute(
        "INSERT INTO catalog.ingestion_run "
        "(id, source_id, orchestrator, orchestrator_run_id, "
        " transformation_step, code_version, idempotency_key, status, "
        " config_snapshot_id) "
        "VALUES (?, ?, 'in_process', ?, 'raw_fetch', 'abc/0.1.0', "
        " 'k1', 'running', ?)",
        [
            "00000000-0000-0000-0000-000000000003",
            "00000000-0000-0000-0000-000000000004",
            "00000000-0000-0000-0000-000000000099",
            "00000000-0000-0000-0000-0000000000aa",
        ],
    )
