"""Tier 3 — schema invariants for the v1 DuckDB migrations.

Applies ``migrations/v1/global`` and ``migrations/v1/project`` to a
fresh in-memory DuckDB and asserts every expected table, column, view,
index, and CHECK-constraint is in place — the structural shape that
M4's storage adapter and M5's loaders depend on.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

import duckdb
import pytest

from ghsci.storage.duckdb.migrations import MigrationRunner

_PACKAGE_ROOT = resources.files("ghsci")
_GLOBAL_MIGRATIONS = Path(str(_PACKAGE_ROOT / "migrations" / "v1" / "global"))
_PROJECT_MIGRATIONS = Path(str(_PACKAGE_ROOT / "migrations" / "v1" / "project"))


# ---- Expected inventory --------------------------------------------

_GLOBAL_TABLES = {
    "_migration",
    "projects",
    "project_config_snapshot",
    "runs",
    "tasks",
    "project_layers_manifest",
    "incidents",
}

_PROJECT_TABLES = {
    "_migration",
    "catalog.data_source",
    "catalog.ingestion_run",
    "catalog.ingestion_quarantine",
    "catalog.file_asset",
    "catalog.scenario",
    "catalog.phase_output_marker",
    "catalog.loader_output_manifest",
    "catalog.input_generation",
    "curated.feature_type",
    "curated.feature",
    "curated.observation_lineage",
    "curated.observation",
    "curated.feature_relationship",
    "curated.scenario_delta",
    "curated.indicator_definition",
    "curated.indicator_input",
    "curated.indicator_dependency",
    "curated.indicator_result_set",
    "curated.indicator_result",
    "curated.grid_cell_block",
    "curated.grid_block",
    "curated.indicator_result_generation",
    "curated.indicator_result_generation_member",
    "curated.indicator_result_publication",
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

_MUTABLE_CURATED_TABLES_WITHOUT_SQL_PRIMARY_KEY = {
    "feature",
    "observation",
    "feature_relationship",
    "indicator_result",
}


# Per-table column-completeness contract (per docs/architecture/
# 06_CANONICAL_DATA_MODEL.md and 12_ORCHESTRATION.md). A column drop
# or rename must fail the suite — drift in either direction is caught.
_EXPECTED_COLUMNS: dict[tuple[str, str], set[str]] = {
    ("main", "projects"): {
        "id",
        "codename",
        "name",
        "created_at",
        "owner_id",
        # Work-in-progress draft config: partial and permissive, distinct from
        # the immutable project_config_snapshot.
        "draft_config_json",
        # Template provenance (21_MULTI_USER.md §6.4). The hash is of the
        # template BEFORE personalization — the instantiated config differs by
        # name and codename.
        "origin_template_id",
        "origin_template_version",
        "origin_template_hash",
        # Instantiation idempotency: the key finds the project a replay already
        # created, the fingerprint distinguishes a replay from a DIFFERENT
        # request reusing the same key.
        "creation_idempotency_key",
        "creation_request_fingerprint",
    },
    ("main", "project_config_snapshot"): {
        "id",
        "project_id",
        "config_version",
        "config_hash",
        "config_json",
        "resolved_sources_json",
        "source",
        "code_version",
        "created_by",
        "created_at",
    },
    ("main", "project_layers_manifest"): {
        "project_id",
        "version",
        "manifest_json",
        "built_at",
    },
    ("main", "incidents"): {
        "id",
        "project_id",
        "run_id",
        "task_id",
        "occurred_at",
        "severity",
        "error_code",
        "error_subtype",
        "component",
        "operation",
        "user_message",
        "technical_summary",
        "retryable",
        "database_invalidated",
        "code_version",
        "runtime_versions_json",
        "diagnostic_context_json",
        "log_artifact_uri",
        "created_at",
    },
    ("main", "runs"): {
        "id",
        "project_id",
        "config_snapshot_id",
        "kind",
        "intent_json",
        "scenario_id",
        "status",
        "started_at",
        "completed_at",
        "error",
        "created_by",
        "code_version",
        "trace_context",
        "created_at",
    },
    ("main", "tasks"): {
        "id",
        "run_id",
        "kind",
        "node_ref",
        "depends_on_task_ids",
        "status",
        "ingestion_run_id",
        "indicator_result_set_id",
        "report_run_id",
        "started_at",
        "completed_at",
        "error",
        "attempt",
        "created_at",
    },
    ("catalog", "data_source"): {
        "id",
        "slot_name",
        "provider",
        "storage_type",
        "integration_role",
        "loader",
        "preset_id",
        "title",
        "short_name",
        "citations_json",
        "attribution",
        "license",
        "methodology_url",
        "coverage_temporal_from",
        "coverage_temporal_to",
        "coverage_spatial",
        "upstream_version",
        "last_known_upstream_version",
        "retrieved_at",
        "source_url",
        "storage_uri",
        "expected_update_frequency",
        "notes_json",
        "created_at",
    },
    ("catalog", "ingestion_run"): {
        "id",
        "source_id",
        "orchestrator",
        "phase_run_id",
        "transformation_step",
        "code_version",
        "idempotency_key",
        "source_content_sha256",
        "status",
        "started_at",
        "completed_at",
        "parameters_json",
        "details_json",
        "error",
        "config_snapshot_id",
    },
    ("catalog", "file_asset"): {
        "id",
        "source_id",
        "ingestion_run_id",
        "zone",
        "storage_uri",
        "format",
        "crs",
        "resolution",
        "bounds_json",
        "sha256",
        "size_bytes",
        "metadata_json",
        "created_at",
    },
    ("catalog", "ingestion_quarantine"): {
        "id",
        "ingestion_run_id",
        "record_kind",
        "target_feature_type_slug",
        "target_attribute_key",
        "payload_json",
        "error_code",
        "error_detail",
        "expectation_id",
        "created_at",
    },
    ("catalog", "scenario"): {
        "id",
        "project_id",
        "name",
        "description",
        "parent_scenario_id",
        "config_snapshot_id",
        "created_by",
        "created_at",
    },
    ("catalog", "phase_output_marker"): {
        "phase_output_id",
        "workflow_run_id",
        "phase_run_id",
        "phase_key",
        "scenario_id",
        "scenario_key",
        "generation",
        "input_fingerprint",
        "semantic_fingerprint",
        "upstream_output_ids_json",
        "artifact_manifest_json",
        "validation_result_json",
        "invalidates_json",
        "committed_at",
    },
    ("catalog", "input_generation"): {
        "domain",
        "scope_key",
        "generation",
        "changed_at",
    },
    ("curated", "feature_type"): {
        "id",
        "type_slug",
        "name",
        "geometry_family",
        "description",
        "parent_type_slug",
        "metadata_json",
    },
    ("curated", "grid_cell_block"): {
        "pyramid_key",
        "feature_id",
        "kx",
        "ky",
        "population",
        "in_scope",
    },
    ("curated", "grid_block"): {
        "pyramid_key",
        "z",
        "kx",
        "ky",
        "id",
        "name",
        "population_total",
        "geometry",
    },
    ("curated", "feature"): {
        "id",
        "feature_type_id",
        "type_slug",
        "source_id",
        "ingestion_run_id",
        "geometry",
        "name",
        "source_record_ref",
        "attributes_json",
        "valid_from",
        "valid_to",
        "is_current",
        "created_at",
    },
    ("curated", "observation"): {
        "id",
        "feature_id",
        "source_id",
        "ingestion_run_id",
        "attribute_key",
        "value_type",
        "value_numeric",
        "value_text",
        "value_json",
        "unit",
        "quality_flag",
        "confidence",
        "valid_from",
        "valid_to",
        "is_current",
        "created_at",
    },
    # Provenance moved out of the observation row in 0015 — it was 64% of it,
    # and the value paths never read it.
    ("curated", "observation_lineage"): {
        "observation_id",
        "lineage_json",
    },
    ("curated", "feature_relationship"): {
        "id",
        "parent_feature_id",
        "child_feature_id",
        "relationship_kind",
        "relationship_metric",
        "distance_m",
        "derived_from_ingestion_run_id",
        "scenario_id",
        "is_removal",
        "metadata_json",
        "valid_from",
        "valid_to",
        "is_current",
        "created_at",
    },
    ("curated", "scenario_delta"): {
        "id",
        "scenario_id",
        "delta_kind",
        "target_feature_type_slug",
        "target_feature_id",
        "target_attribute_key",
        "payload_json",
        "derived_from_ingestion_run_id",
        "created_at",
    },
    ("curated", "indicator_definition"): {
        "slug",
        "name",
        "description",
        "category",
        "version",
        "status",
        "computation_kind",
        "implementation_ref",
        "result_grain",
        "applies_to",
        "value_type",
        "unit",
        "valid_min",
        "valid_max",
        "aggregation_method",
        "parameters_json",
        "materializations_json",
        "metadata_json",
        "synced_at",
    },
    ("curated", "indicator_input"): {
        "indicator_slug",
        "input_alias",
        "input_kind",
        "required",
        "feature_type_slug",
        "observation_attribute_key",
        # A 'feature_attribute' input names a key in curated.feature.attributes_json
        # (e.g. analysis_region_overlap_fraction). Its own column, not a second tenant
        # of observation_attribute_key — the two name keys in different tables.
        "feature_attribute_key",
        "dependency_indicator_slug",
        "asset_role",
        "cardinality",
        "filters_json",
        "metadata_json",
    },
    ("curated", "indicator_dependency"): {
        "indicator_slug",
        "depends_on_slug",
        "dependency_role",
        "weight",
        "metadata_json",
    },
    ("curated", "indicator_result_set"): {
        "id",
        "indicator_slug",
        "task_run_id",
        "scenario_id",
        "network_mode",
        "source_ingestion_run_id",
        "config_snapshot_id",
        "parameters_hash",
        "parameters_json",
        "input_fingerprint",
        "code_version",
        "status",
        "lineage_json",
        "created_at",
        "completed_at",
    },
    ("curated", "indicator_result_generation"): {
        "id",
        "scenario_id",
        "network_mode",
        "config_snapshot_id",
        "published_at",
    },
    ("curated", "indicator_result_generation_member"): {
        "generation_id",
        "indicator_slug",
        "result_set_id",
    },
    ("curated", "indicator_result_publication"): {
        "scenario_id",
        "network_mode",
        "generation_id",
        "published_at",
    },
    ("curated", "indicator_result"): {
        "id",
        "result_set_id",
        "feature_id",
        "value_type",
        "value_numeric",
        "value_text",
        "value_json",
        "unit",
        "quality_flag",
        "confidence",
        "status",
        "lineage_json",
        "computed_at",
    },
    ("curated", "report_definition"): {
        "slug",
        "name",
        "category",
        "output_kind",
        "languages_supported",
        "inputs_json",
        "parameters_json",
        "metadata_json",
        "synced_at",
    },
    ("curated", "report_run"): {
        "id",
        "report_slug",
        "task_run_id",
        "config_snapshot_id",
        "language",
        "parameters_json",
        "sources_json",
        "indicator_result_set_ids",
        "output_asset_id",
        "status",
        "error",
        "started_at",
        "completed_at",
    },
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
    assert actual == _GLOBAL_TABLES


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
def test_update_projects_allowed_with_snapshot_and_run(
    global_db: duckdb.DuckDBPyConnection,
) -> None:
    """Regression: the web draft autosave issues ``UPDATE projects SET
    codename, name, draft_config_json``. DuckDB v1.x blocks UPDATE/DELETE on a
    FK-referenced parent, so ``project_config_snapshot.project_id`` and
    ``runs.project_id`` are application-level references, NOT DB-enforced FKs
    (0001_orchestration.sql). With a snapshot + run present (i.e. an applied
    project), UPDATE projects must still succeed — previously raised
    ``duckdb.ConstraintException`` ("still referenced by a foreign key")."""

    pid = "00000000-0000-0000-0000-0000000000aa"
    sid = "00000000-0000-0000-0000-0000000000bb"
    rid = "00000000-0000-0000-0000-0000000000cc"
    global_db.execute(
        "INSERT INTO projects (id, codename, name) VALUES (?, 'p1', 'P1')", [pid]
    )
    global_db.execute(
        "INSERT INTO project_config_snapshot "
        "(id, project_id, config_version, config_hash, config_json, "
        " resolved_sources_json, source, code_version) "
        "VALUES (?, ?, 1, 'h', '{}', '{}', 'api', 'abc/0.1.0')",
        [sid, pid],
    )
    global_db.execute(
        "INSERT INTO runs "
        "(id, project_id, config_snapshot_id, kind, intent_json, "
        " status, created_by, code_version) "
        "VALUES (?, ?, ?, 'data_preparation', '{}', 'pending', 'system', 'abc/0.1.0')",
        [rid, pid, sid],
    )

    global_db.execute("UPDATE projects SET name = 'P1 renamed' WHERE id = ?", [pid])

    row = global_db.execute("SELECT name FROM projects WHERE id = ?", [pid]).fetchone()
    assert row is not None and row[0] == "P1 renamed"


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
            "VALUES (?, ?, ?, 'data_preparation', '{}', 'ghosted', 'system', 'abc/0.1.0')",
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
    assert actual_tables == _PROJECT_TABLES

    actual_views = _qualified_views(project_db)
    assert actual_views == _SERVING_VIEWS


@pytest.mark.contract
def test_high_churn_curated_tables_do_not_have_sql_primary_keys(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    """DuckDB 1.5.x can escalate mutated-table ART primary-key index
    failures into fatal process aborts on large re-apply workloads. These
    retire-then-append tables keep application-level id uniqueness and
    ``NOT NULL`` ids, but intentionally do not own SQL primary-key indexes."""

    primary_key_tables = {
        row[0]
        for row in project_db.execute(
            "SELECT table_name FROM duckdb_constraints() "
            "WHERE schema_name = 'curated' "
            "AND constraint_type = 'PRIMARY KEY'"
        ).fetchall()
    }
    unexpected = _MUTABLE_CURATED_TABLES_WITHOUT_SQL_PRIMARY_KEY & primary_key_tables
    assert not unexpected, (
        "high-churn curated tables must not have DuckDB primary-key indexes: "
        f"{sorted(unexpected)}"
    )

    not_null_id_tables = {
        row[0]
        for row in project_db.execute(
            "SELECT table_name FROM duckdb_constraints() "
            "WHERE schema_name = 'curated' "
            "AND constraint_type = 'NOT NULL' "
            "AND constraint_column_names = ['id']"
        ).fetchall()
    }
    missing_not_null = (
        _MUTABLE_CURATED_TABLES_WITHOUT_SQL_PRIMARY_KEY - not_null_id_tables
    )
    assert not missing_not_null, (
        "high-churn curated id columns must remain NOT NULL: "
        f"{sorted(missing_not_null)}"
    )


@pytest.mark.contract
def test_mutable_curated_tables_have_no_art_secondary_indexes(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    """DuckDB 1.5.2 ART index maintenance can fatal-abort the process on the
    retire-then-reinsert churn of a re-apply (rebuild), so high-churn curated
    tables avoid ART secondary indexes. ``feature`` keeps only the spatial RTREE
    needed for map bbox reads; the rest are index-free and read via filtered
    columnar scans (fast at single-city scale). Reintroducing an ART index here
    reintroduces the rebuild crash — see migrations 0002/0003/0006/0010."""

    # Seed every high-churn table to "no indexes" from the shared constant (so the
    # two tests can't drift), then allow feature its one spatial RTREE.
    expected: dict[str, set[str]] = {
        t: set() for t in _MUTABLE_CURATED_TABLES_WITHOUT_SQL_PRIMARY_KEY
    }
    expected["feature"] = {"rt_feature_geometry"}
    for table, allowed in expected.items():
        indexes = {
            row[0]
            for row in project_db.execute(
                "SELECT index_name FROM duckdb_indexes() "
                "WHERE schema_name = 'curated' AND table_name = ?",
                [table],
            ).fetchall()
        }
        assert indexes == allowed, f"{table} indexes: {sorted(indexes)}"

    # indicator_result_set: the worker mutates status rows; no ART secondary
    # indexes (0010 also drops the network_mode dup-guard index).
    result_set_secondary = {
        row[0]
        for row in project_db.execute(
            "SELECT index_name FROM duckdb_indexes() "
            "WHERE schema_name = 'curated' "
            "AND table_name = 'indicator_result_set'"
        ).fetchall()
    }
    assert not result_set_secondary, (
        f"indicator_result_set indexes: {sorted(result_set_secondary)}"
    )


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


# ---- Column-level completeness ------------------------------------


@pytest.mark.contract
@pytest.mark.parametrize(
    "schema,table",
    [k for k in _EXPECTED_COLUMNS if k[0] == "main"],
    ids=lambda v: ".".join(v) if isinstance(v, tuple) else v,
)
def test_global_table_columns_complete(
    global_db: duckdb.DuckDBPyConnection, schema: str, table: str
) -> None:
    """Global-tier table column inventory must match the architecture doc."""
    expected = _EXPECTED_COLUMNS[(schema, table)]
    actual = {row[0] for row in global_db.execute(f"DESCRIBE {table}").fetchall()}
    missing = expected - actual
    extra = actual - expected
    assert not missing, f"{schema}.{table} missing columns: {missing}"
    assert not extra, f"{schema}.{table} unexpected columns: {extra}"


@pytest.mark.contract
@pytest.mark.parametrize(
    "schema,table",
    [k for k in _EXPECTED_COLUMNS if k[0] in ("catalog", "curated")],
    ids=lambda v: ".".join(v) if isinstance(v, tuple) else v,
)
def test_project_table_columns_complete(
    project_db: duckdb.DuckDBPyConnection, schema: str, table: str
) -> None:
    """Per-project table column inventory must match the architecture doc."""
    expected = _EXPECTED_COLUMNS[(schema, table)]
    actual = {
        row[0] for row in project_db.execute(f"DESCRIBE {schema}.{table}").fetchall()
    }
    missing = expected - actual
    extra = actual - expected
    assert not missing, f"{schema}.{table} missing columns: {missing}"
    assert not extra, f"{schema}.{table} unexpected columns: {extra}"


# ---- Schema baseline (snapshot diff per the M3 acceptance check) --


_SCHEMA_BASELINE = (
    Path(__file__).resolve().parents[2] / "fixtures" / "schema_baseline.txt"
)


def _render_schema_snapshot(con: duckdb.DuckDBPyConnection) -> str:
    """Stable, diff-friendly snapshot of every schema/table/view + columns."""

    schemas = sorted(
        {
            row[0]
            for row in con.execute(
                "SELECT schema_name FROM duckdb_tables() "
                "WHERE schema_name IN ('main','catalog','curated','serving') "
                "UNION SELECT schema_name FROM duckdb_views() "
                "WHERE schema_name = 'serving'"
            ).fetchall()
        }
    )
    lines: list[str] = []
    for schema in schemas:
        for table in sorted(
            row[0]
            for row in con.execute(
                f"SELECT table_name FROM duckdb_tables() WHERE schema_name = '{schema}'"
            ).fetchall()
        ):
            lines.append(f"# TABLE {schema}.{table}")
            for col in sorted(con.execute(f"DESCRIBE {schema}.{table}").fetchall()):
                name, dtype, null = col[0], col[1], col[2]
                null_s = "NULL" if null == "YES" else "NOT NULL"
                lines.append(f"  {name}\t{dtype}\t{null_s}")
            lines.append("")
        for view in sorted(
            row[0]
            for row in con.execute(
                f"SELECT view_name FROM duckdb_views() WHERE schema_name = '{schema}'"
            ).fetchall()
        ):
            lines.append(f"# VIEW {schema}.{view}")
            for col in sorted(con.execute(f"DESCRIBE {schema}.{view}").fetchall()):
                name, dtype, null = col[0], col[1], col[2]
                null_s = "NULL" if null == "YES" else "NOT NULL"
                lines.append(f"  {name}\t{dtype}\t{null_s}")
            lines.append("")
    return "\n".join(lines)


@pytest.mark.contract
def test_schema_baseline_diff() -> None:
    """The committed ``tests/fixtures/schema_baseline.txt`` must match
    a fresh apply of all v1 migrations.

    Drift requires an explicit baseline regeneration, so the break
    is visible at PR review time:

        python -c '
        import duckdb; from pathlib import Path
        from ghsci.storage.duckdb.migrations import MigrationRunner
        from tests.contract.duckdb.test_schema_invariants import (
            _render_schema_snapshot,
        )
        con = duckdb.connect(":memory:")
        MigrationRunner(con).apply_directory(Path("migrations/v1/global"))
        MigrationRunner(con).apply_directory(Path("migrations/v1/project"))
        Path("tests/fixtures/schema_baseline.txt").write_text(
            _render_schema_snapshot(con)
        )
        '
    """

    con = duckdb.connect(":memory:")
    MigrationRunner(con).apply_directory(_GLOBAL_MIGRATIONS)
    MigrationRunner(con).apply_directory(_PROJECT_MIGRATIONS)

    live = _render_schema_snapshot(con)
    baseline = _SCHEMA_BASELINE.read_text()
    assert live == baseline, (
        "Schema diverged from the committed baseline. Inspect the diff "
        "and regenerate tests/fixtures/schema_baseline.txt if intentional."
    )


@pytest.mark.contract
def test_indicator_serving_view_uses_publication_pointer_not_history_rank(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    """Serving cost scales with the published manifest, not result history."""
    [definition] = project_db.execute(
        "SELECT sql FROM duckdb_views() "
        "WHERE schema_name = 'serving' AND view_name = 'indicator_result_set_v'"
    ).fetchone()
    normalized = definition.lower()
    assert "indicator_result_publication" in normalized
    assert "indicator_result_generation_member" in normalized
    assert "row_number" not in normalized
    assert "rank(" not in normalized


# ---- Closed-enum CHECK constraints (parametrized) -----------------


@pytest.mark.contract
def test_data_source_storage_type_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO catalog.data_source "
            "(id, slot_name, provider, storage_type, integration_role, loader, "
            " title, attribution, license) "
            "VALUES (?, 'x', 'p', 'cloud', 'population', 'l', 't', 'a', 'CC-BY-4.0')",
            ["00000000-0000-0000-0000-000000000040"],
        )


@pytest.mark.contract
def test_data_source_integration_role_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO catalog.data_source "
            "(id, slot_name, provider, storage_type, integration_role, loader, "
            " title, attribution, license) "
            "VALUES (?, 'x', 'p', 'raster', 'astrology', 'l', 't', 'a', 'CC-BY-4.0')",
            ["00000000-0000-0000-0000-000000000041"],
        )


@pytest.mark.contract
def test_file_asset_zone_check(project_db: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO catalog.file_asset (id, zone, storage_uri, format) "
            "VALUES (?, 'penumbra', 'file:///x', 'cog')",
            ["00000000-0000-0000-0000-000000000050"],
        )


@pytest.mark.contract
def test_feature_type_geometry_family_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.feature_type "
            "(id, type_slug, name, geometry_family) "
            "VALUES (?, 'blob', 'Blob', 'cloud')",
            ["00000000-0000-0000-0000-000000000060"],
        )


@pytest.mark.contract
def test_indicator_definition_status_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.indicator_definition "
            "(slug, name, version, status, computation_kind, implementation_ref, "
            " result_grain, value_type) "
            "VALUES ('x', 'X', '0.1', 'haunted', 'direct', 'ref', 'grid_cell', 'numeric')"
        )


@pytest.mark.contract
def test_indicator_definition_computation_kind_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.indicator_definition "
            "(slug, name, version, status, computation_kind, implementation_ref, "
            " result_grain, value_type) "
            "VALUES ('x', 'X', '0.1', 'active', 'transmuted', 'ref', 'grid_cell', 'numeric')"
        )


@pytest.mark.contract
def test_indicator_definition_value_type_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.indicator_definition "
            "(slug, name, version, status, computation_kind, implementation_ref, "
            " result_grain, value_type) "
            "VALUES ('x', 'X', '0.1', 'active', 'direct', 'ref', 'grid_cell', 'rune')"
        )


@pytest.mark.contract
def test_indicator_input_kind_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    project_db.execute(
        "INSERT INTO curated.indicator_definition "
        "(slug, name, version, status, computation_kind, implementation_ref, "
        " result_grain, value_type) "
        "VALUES ('i', 'I', '0.1', 'active', 'direct', 'ref', 'grid_cell', 'numeric')"
    )
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.indicator_input "
            "(indicator_slug, input_alias, input_kind) "
            "VALUES ('i', 'a', 'crystal_ball')"
        )


@pytest.mark.contract
def test_indicator_dependency_weight_range_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    project_db.execute(
        "INSERT INTO curated.indicator_definition "
        "(slug, name, version, status, computation_kind, implementation_ref, "
        " result_grain, value_type) "
        "VALUES ('parent', 'P', '0.1', 'active', 'direct', 'ref', 'grid_cell', 'numeric'),"
        "('child', 'C', '0.1', 'active', 'direct', 'ref', 'grid_cell', 'numeric')"
    )
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.indicator_dependency "
            "(indicator_slug, depends_on_slug, weight) VALUES ('child', 'parent', 1.5)"
        )


@pytest.mark.contract
def test_indicator_result_set_status_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    project_db.execute(
        "INSERT INTO curated.indicator_definition "
        "(slug, name, version, status, computation_kind, implementation_ref, "
        " result_grain, value_type) "
        "VALUES ('i', 'I', '0.1', 'active', 'direct', 'ref', 'grid_cell', 'numeric')"
    )
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.indicator_result_set "
            "(id, indicator_slug, task_run_id, config_snapshot_id, parameters_hash, "
            " input_fingerprint, code_version, status) "
            "VALUES (?, 'i', ?, ?, 'h', 'fp', 'abc/0.1.0', 'crystallized')",
            [
                "00000000-0000-0000-0000-000000000070",
                "00000000-0000-0000-0000-0000000000ee",
                "00000000-0000-0000-0000-0000000000ff",
            ],
        )


@pytest.mark.contract
def test_report_definition_output_kind_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.report_definition "
            "(slug, name, output_kind) VALUES ('r', 'R', 'epub')"
        )


@pytest.mark.contract
def test_scenario_delta_kind_check(
    project_db: duckdb.DuckDBPyConnection,
) -> None:
    project_db.execute(
        "INSERT INTO catalog.scenario "
        "(id, project_id, name, config_snapshot_id) VALUES (?, ?, 'baseline', ?)",
        [
            "00000000-0000-0000-0000-000000000080",
            "00000000-0000-0000-0000-0000000000aa",
            "00000000-0000-0000-0000-0000000000bb",
        ],
    )
    with pytest.raises(duckdb.ConstraintException):
        project_db.execute(
            "INSERT INTO curated.scenario_delta (id, scenario_id, delta_kind) "
            "VALUES (?, ?, 'feature_haunt')",
            [
                "00000000-0000-0000-0000-000000000081",
                "00000000-0000-0000-0000-000000000080",
            ],
        )


# ---- Idempotency --------------------------------------------------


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
        "(id, source_id, orchestrator, phase_run_id, "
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
        "(id, source_id, orchestrator, phase_run_id, "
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
