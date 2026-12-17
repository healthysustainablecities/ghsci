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


_MUTABLE_CURATED_TABLES_WITHOUT_SQL_PRIMARY_KEY = {
    "feature",
    "observation",
    "feature_relationship",
    "indicator_result",
}


# Every table, view and column is pinned by ``test_schema_baseline_diff``.


# ---- Fixtures ------------------------------------------------------


@pytest.fixture
def project_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    MigrationRunner(con).apply_directory(_PROJECT_MIGRATIONS)
    return con


# ---- Project-tier invariants ---------------------------------------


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


def _source_sql(storage_type: str, integration_role: str) -> str:
    return (
        "INSERT INTO catalog.data_source "
        "(id, slot_name, provider, storage_type, integration_role, loader, "
        " title, attribution, license) "
        "VALUES ('00000000-0000-0000-0000-000000000040', 'x', 'p', "
        f"'{storage_type}', '{integration_role}', 'l', 't', 'a', 'CC-BY-4.0')"
    )


def _definition_sql(
    slug: str,
    *,
    status: str = "active",
    computation_kind: str = "direct",
    value_type: str = "numeric",
) -> str:
    return (
        "INSERT INTO curated.indicator_definition "
        "(slug, name, version, status, computation_kind, implementation_ref, "
        " result_grain, value_type) "
        f"VALUES ('{slug}', 'X', '0.1', '{status}', '{computation_kind}', 'ref', "
        f"'grid_cell', '{value_type}')"
    )


_SCENARIO_ID = "00000000-0000-0000-0000-000000000080"


@pytest.mark.contract
@pytest.mark.parametrize(
    ("setup", "bad"),
    [
        pytest.param([], _source_sql("cloud", "population"), id="storage_type"),
        pytest.param([], _source_sql("raster", "astrology"), id="integration_role"),
        pytest.param(
            [],
            "INSERT INTO catalog.file_asset (id, zone, storage_uri, format) VALUES "
            "('00000000-0000-0000-0000-000000000050', 'penumbra', 'file:///x', 'cog')",
            id="file_asset_zone",
        ),
        pytest.param(
            [],
            "INSERT INTO curated.feature_type (id, type_slug, name, geometry_family) "
            "VALUES ('00000000-0000-0000-0000-000000000060', 'blob', 'Blob', 'cloud')",
            id="geometry_family",
        ),
        pytest.param([], _definition_sql("x", status="haunted"), id="status"),
        pytest.param(
            [],
            _definition_sql("x", computation_kind="transmuted"),
            id="computation_kind",
        ),
        pytest.param([], _definition_sql("x", value_type="rune"), id="value_type"),
        pytest.param(
            [_definition_sql("i")],
            "INSERT INTO curated.indicator_input "
            "(indicator_slug, input_alias, input_kind) "
            "VALUES ('i', 'a', 'crystal_ball')",
            id="input_kind",
        ),
        pytest.param(
            [_definition_sql("parent"), _definition_sql("child")],
            "INSERT INTO curated.indicator_dependency "
            "(indicator_slug, depends_on_slug, weight) VALUES ('child', 'parent', 1.5)",
            id="dependency_weight_range",
        ),
        pytest.param(
            [_definition_sql("i")],
            "INSERT INTO curated.indicator_result_set "
            "(id, indicator_slug, task_run_id, config_snapshot_id, parameters_hash, "
            " input_fingerprint, code_version, status) "
            "VALUES ('00000000-0000-0000-0000-000000000070', 'i', "
            "'00000000-0000-0000-0000-0000000000ee', "
            "'00000000-0000-0000-0000-0000000000ff', "
            "'h', 'fp', 'abc/0.1.0', 'crystallized')",
            id="result_set_status",
        ),
        pytest.param(
            [],
            "INSERT INTO curated.report_definition "
            "(slug, name, output_kind) VALUES ('r', 'R', 'epub')",
            id="report_output_kind",
        ),
        pytest.param(
            [
                "INSERT INTO catalog.scenario "
                "(id, project_id, name, config_snapshot_id) "
                f"VALUES ('{_SCENARIO_ID}', '00000000-0000-0000-0000-0000000000aa', "
                "'baseline', '00000000-0000-0000-0000-0000000000bb')"
            ],
            "INSERT INTO curated.scenario_delta (id, scenario_id, delta_kind) "
            "VALUES ('00000000-0000-0000-0000-000000000081', "
            f"'{_SCENARIO_ID}', 'feature_haunt')",
            id="scenario_delta_kind",
        ),
    ],
)
def test_closed_enum_and_range_checks(
    project_db: duckdb.DuckDBPyConnection, setup: list[str], bad: str
) -> None:
    for statement in setup:
        project_db.execute(statement)
    with pytest.raises(duckdb.ConstraintException, match="CHECK constraint"):
        project_db.execute(bad)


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
