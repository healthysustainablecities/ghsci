"""Reproducible execution-class certification for high-cardinality indicators.

This is intentionally separate from ``test_indicator_benchmarks.py``.  The
catalog sweep is a useful, inexpensive smoke benchmark; this module certifies a
physical execution class against an immutable, production-shaped DuckDB fixture.

The controller runs every measured trial in a fresh subprocess against a clone
of the same fixture.  It samples process-tree RSS externally (``tracemalloc``
changes the workload), persists worker phase telemetry, and records a canonical
result snapshot.  A later implementation is accepted only when ``compare`` sees
the same result structure and tolerance-equivalent values and its time/memory
gates pass.

Typical workflow::

    python -m tests.perf.certify_indicator_execution prepare \
        --scale melbourne --fixture reports/certification/melbourne.duckdb
    python -m tests.perf.certify_indicator_execution run \
        --fixture reports/certification/melbourne.duckdb \
        --output reports/certification/baseline.json --trials 5
    python -m tests.perf.certify_indicator_execution run \
        --fixture reports/certification/melbourne.duckdb \
        --indicator-slug pop_walkability \
        --output reports/certification/weighted.json --trials 5
    python -m tests.perf.certify_indicator_execution compare \
        reports/certification/baseline.json \
        reports/certification/candidate.json

The fixture is deliberately minimal: it contains the canonical rows needed by
the sample-point -> grid-cell mean execution class, not a synthetic road network.
That makes 1.38 million-row certification fast to seed and keeps the measured
signal focused on resolver, lineage, aggregation, kernel, and persistence work.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import psutil

from ghsci.indicators import indicator_registry
from ghsci.indicators._input_fingerprint import indicator_code_version
from ghsci.indicators.execution_class import execution_class_for_spec
from ghsci.indicators.worker import IndicatorWorker
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb.backend import DuckdbProjectBackend
from ghsci.storage.duckdb.connection import open_connection
from ghsci.storage.duckdb.input_generation import (
    bump_generations,
    feature_term,
    relationship_term,
)
from ghsci.storage.duckdb.migrations import MigrationRunner
from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, TaskId
from tests._support.grid import LATTICE, write_layer

REPORT_SCHEMA_VERSION = 1
REFERENCE_COMMIT = "e99c30e1eefb9ab7a2fb63bc99f3e44eab033cf5"
FIXTURE_GENERATOR_VERSION = 2
Scale = Literal["small", "medium", "melbourne", "stress"]
Backend = Literal["duckdb", "postgres"]
CertifiedIndicator = Literal["local_walkability", "pop_walkability"]

_SCALES: dict[Scale, tuple[int, int]] = {
    "small": (200, 1_200),
    "medium": (5_000, 100_000),
    "melbourne": (13_000, 1_380_000),
    "stress": (50_000, 5_000_000),
}

_PROJECT_MIGRATIONS = (
    Path(__file__).resolve().parents[2] / "src/ghsci/migrations/v1/project"
)
_FIXTURE_MANIFEST_SUFFIX = ".manifest.json"


@dataclass(frozen=True)
class ComparisonThresholds:
    """Relative improvement and absolute deployment budgets for one class."""

    max_candidate_to_baseline_wall_ratio: float = 0.20
    max_candidate_to_baseline_peak_rss_ratio: float = 0.25
    max_p95_wall_seconds: float = 5.0
    max_fingerprint_seconds: float = 0.25
    max_incremental_rss_bytes: int = 1_073_741_824


_WEIGHTED_ROLLUP_THRESHOLDS = ComparisonThresholds(
    # The Phase-2 baseline is already sub-70ms and sub-53MB. Requiring the
    # Phase-1 5x/4x reductions would reward benchmark noise or architectural
    # overreach; a material 15%/10% gain plus tight absolute budgets is the
    # appropriate gate for this already-fast class.
    max_candidate_to_baseline_wall_ratio=0.85,
    max_candidate_to_baseline_peak_rss_ratio=0.90,
    max_p95_wall_seconds=0.25,
    max_fingerprint_seconds=0.01,
    max_incremental_rss_bytes=134_217_728,
)


def _thresholds_for_execution_class(execution_class: Any) -> ComparisonThresholds:
    if execution_class == "relational_rollup.weighted_mean":
        return _WEIGHTED_ROLLUP_THRESHOLDS
    return ComparisonThresholds()


#: Regression budgets. Deliberately NOT derived from the improvement thresholds
#: above: those ask "did this optimization deliver?", which is a one-off question
#: about a specific change. A gate that runs on every commit asks the opposite
#: question — "did anything rot?" — and the only sane answer for an unchanged
#: commit is "no", so the ratio must be >= 1.
REGRESSION_THRESHOLDS = ComparisonThresholds(
    max_candidate_to_baseline_wall_ratio=1.15,
    max_candidate_to_baseline_peak_rss_ratio=1.15,
    # Absolute budgets are deployment limits, not improvement targets, so they
    # carry over unchanged from the class the baseline was certified under.
    max_p95_wall_seconds=5.0,
    max_fingerprint_seconds=0.25,
    max_incremental_rss_bytes=1_073_741_824,
)

ComparisonMode = Literal["improvement", "regression"]


def catalog_execution_inventory() -> dict[str, list[str]]:
    inventory: dict[str, list[str]] = {}
    for spec in indicator_registry.all_specs():
        inventory.setdefault(execution_class_for_spec(spec), []).append(spec.slug)
    return {key: sorted(value) for key, value in sorted(inventory.items())}


def _newly_over(
    baseline_value: Any, candidate_value: Any, budget: float, mode: ComparisonMode
) -> bool:
    """Whether the candidate breaches an absolute deployment budget.

    In ``improvement`` mode the budget is unconditional: the point of certifying
    an optimization is that the result is deployable.

    In ``regression`` mode it fires only if the BASELINE was within budget. A
    baseline that already breached it is a pre-existing condition, not this
    change's doing, and a gate that stays red on every commit for a reason
    nobody's commit caused is a gate people switch off. The ratio budgets still
    catch drift; this catches crossing the line.
    """
    if float(candidate_value) <= budget:
        return False
    return mode == "improvement" or float(baseline_value) <= budget


def compare_reports(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    thresholds: ComparisonThresholds | None = None,
    mode: ComparisonMode = "improvement",
) -> list[str]:
    """Return gate failures; an empty list means the candidate is certified.

    Two questions, two modes, and conflating them is why this could not gate
    anything before:

    - ``improvement`` certifies one optimization against the commit it replaces.
      It demands the class's speedup (5x wall by default), so **re-running the
      same commit fails** — which is correct for its question and useless for CI.
    - ``regression`` asks whether an unrelated change made things worse. Same
      correctness checks, but the ratio budgets allow a margin above parity, so
      an unchanged commit passes and a real slowdown does not.

    Correctness is checked identically in both: a candidate with different rows,
    flags or structure is never certified, whatever it did to the clock.
    """
    limits = thresholds or (
        REGRESSION_THRESHOLDS
        if mode == "regression"
        else _thresholds_for_execution_class(candidate.get("execution_class"))
    )
    failures: list[str] = []
    for key in ("backend", "fixture_identity", "indicator_slug", "execution_class"):
        if baseline.get(key) != candidate.get(key):
            failures.append(
                f"{key} mismatch: baseline={baseline.get(key)!r} "
                f"candidate={candidate.get(key)!r}"
            )
    if baseline.get("canonical_structure_sha256") != candidate.get(
        "canonical_structure_sha256"
    ):
        failures.append("canonical indicator result structure differs")
    failures.extend(
        _result_snapshot_failures(
            baseline.get("canonical_results", []),
            candidate.get("canonical_results", []),
        )
    )
    if baseline.get("result_rows") != candidate.get("result_rows"):
        failures.append("result row count differs")

    b_wall = float(baseline["summary"]["median_wall_seconds"])
    c_wall = float(candidate["summary"]["median_wall_seconds"])
    if b_wall <= 0 or c_wall / b_wall > limits.max_candidate_to_baseline_wall_ratio:
        failures.append(
            f"wall-time {mode} gate failed "
            f"(ratio {c_wall / b_wall:.3f} > "
            f"{limits.max_candidate_to_baseline_wall_ratio}): "
            f"baseline={b_wall:.6f}s candidate={c_wall:.6f}s"
        )
    if _newly_over(
        baseline["summary"]["p95_wall_seconds"],
        candidate["summary"]["p95_wall_seconds"],
        limits.max_p95_wall_seconds,
        mode,
    ):
        failures.append("candidate p95 wall time exceeds absolute budget")

    b_rss = int(baseline["summary"]["median_incremental_peak_rss_bytes"])
    c_rss = int(candidate["summary"]["median_incremental_peak_rss_bytes"])
    if b_rss <= 0 or c_rss / b_rss > limits.max_candidate_to_baseline_peak_rss_ratio:
        failures.append(
            f"memory {mode} gate failed "
            f"(ratio {c_rss / b_rss:.3f} > "
            f"{limits.max_candidate_to_baseline_peak_rss_ratio}): "
            f"baseline={b_rss} candidate={c_rss} bytes"
        )
    if _newly_over(b_rss, c_rss, limits.max_incremental_rss_bytes, mode):
        failures.append("candidate incremental RSS exceeds absolute budget")

    if _newly_over(
        baseline["summary"].get("median_fingerprint_inputs_seconds", 0.0),
        candidate["summary"].get("median_fingerprint_inputs_seconds", 0.0),
        limits.max_fingerprint_seconds,
        mode,
    ):
        failures.append("candidate fingerprint phase exceeds absolute budget")
    return failures


def _deployment_for(db_path: Path) -> DeploymentConfig:
    root = db_path.parent / ".certification-runtime"
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(root),
                "global_db_path": str(root / "global.duckdb"),
                "project_db_dir": str(root / "projects"),
            },
            "executor": {"cpu_workers": max(1, min(8, os.cpu_count() or 1))},
        }
    )


def _open_project(
    db_path: Path, project_id: ProjectId, grid_dir: Path
) -> tuple[Any, Any]:
    deployment = _deployment_for(db_path)
    raw = open_connection(db_path, deployment=deployment)
    MigrationRunner(raw, load_spatial=False).apply_directory(_PROJECT_MIGRATIONS)
    con = ThreadSafeConnection(raw)
    return con, DuckdbProjectBackend(project_id, con, grid_dir=grid_dir)


def seed_population(pb: Any) -> None:
    """The people of the seeded squares, as the grid layer the weighted rollup reads."""
    pb.grid_layers.record_grid(LATTICE)
    people = {
        square.id: 50.0 + int(square.source_record_ref.rpartition("-")[2]) % 4951
        for square in pb.feature.list_current_features(feature_type_slug="grid_cell")
    }
    write_layer(pb, "population_total", people)


def _seed_fixture(db_path: Path, *, scale: Scale) -> dict[str, Any]:
    n_cells, n_points = _SCALES[scale]

    def deterministic_id(name: str) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"ghsci-certification-v{FIXTURE_GENERATOR_VERSION}:{scale}:{name}",
        )

    project_id = ProjectId(deterministic_id("project"))
    con, pb = _open_project(db_path, project_id, _grid_dir(_manifest_path(db_path)))
    try:
        pb.indicator_catalog.sync(indicator_registry.to_manifest())
        ids = {
            name: str(deterministic_id(name))
            for name in ("source", "run", "region", "upstream")
        }
        con.execute(
            "INSERT INTO curated.feature_type "
            "(id, type_slug, name, geometry_family, parent_type_slug) VALUES "
            "(md5('cert-feature-type:region')::UUID, "
            " 'region', 'Region', 'polygon', NULL), "
            "(md5('cert-feature-type:grid-cell')::UUID, "
            " 'grid_cell', 'Grid cell', 'polygon', 'region'), "
            "(md5('cert-feature-type:sample-point')::UUID, "
            " 'sample_point', 'Sample point', 'point', 'grid_cell')"
        )
        con.execute(
            "CREATE TEMP TABLE _bench_grid AS "
            "SELECT i::BIGINT AS i, md5('cert-grid:' || i)::UUID AS id "
            "FROM range(?) t(i)",
            [n_cells],
        )
        con.execute(
            "CREATE TEMP TABLE _bench_point AS "
            "SELECT i::BIGINT AS i, md5('cert-point:' || i)::UUID AS id, "
            "       floor(i * ?::DOUBLE / ?::DOUBLE)::BIGINT AS cell_i "
            "FROM range(?) t(i)",
            [n_cells, n_points, n_points],
        )
        con.execute(
            "INSERT INTO curated.feature "
            "(id, feature_type_id, type_slug, source_id, ingestion_run_id, geometry, "
            " source_record_ref, attributes_json, valid_from, is_current) "
            "SELECT ?::UUID, ft.id, 'region', ?::UUID, ?::UUID, "
            "ST_GeomFromText('POLYGON((0 0,1 0,1 1,0 1,0 0))'), "
            "'cert-region', '{}', CURRENT_TIMESTAMP, TRUE "
            "FROM curated.feature_type ft WHERE ft.type_slug = 'region'",
            [ids["region"], ids["source"], ids["run"]],
        )
        con.execute(
            "INSERT INTO curated.feature "
            "(id, feature_type_id, type_slug, source_id, ingestion_run_id, geometry, "
            " source_record_ref, attributes_json, valid_from, is_current) "
            "SELECT g.id, ft.id, 'grid_cell', ?::UUID, ?::UUID, ST_Point(0, 0), "
            "'cert-grid-' || g.i, "
            "json_object('analysis_region_overlap_fraction', 1.0, "
            "            'row', g.i // 1000, 'col', g.i % 1000), "
            "CURRENT_TIMESTAMP, TRUE FROM _bench_grid g "
            "CROSS JOIN (SELECT id FROM curated.feature_type "
            "            WHERE type_slug='grid_cell') ft",
            [ids["source"], ids["run"]],
        )
        con.execute(
            "INSERT INTO curated.feature "
            "(id, feature_type_id, type_slug, source_id, ingestion_run_id, geometry, "
            " source_record_ref, attributes_json, valid_from, is_current) "
            "SELECT p.id, ft.id, 'sample_point', ?::UUID, ?::UUID, ST_Point(0, 0), "
            "'cert-point-' || p.i, '{}', CURRENT_TIMESTAMP, TRUE "
            "FROM _bench_point p CROSS JOIN "
            "(SELECT id FROM curated.feature_type WHERE type_slug='sample_point') ft",
            [ids["source"], ids["run"]],
        )
        con.execute(
            "INSERT INTO curated.feature_relationship "
            "(id, parent_feature_id, child_feature_id, relationship_kind, "
            " derived_from_ingestion_run_id, metadata_json, valid_from, is_current) "
            "SELECT md5('cert-point-grid-rel:' || p.i)::UUID, "
            "g.id, p.id, 'spatial_containment', ?::UUID, '{}', "
            "CURRENT_TIMESTAMP, TRUE FROM _bench_point p "
            "JOIN _bench_grid g ON g.i = p.cell_i",
            [ids["run"]],
        )
        con.execute(
            "INSERT INTO curated.feature_relationship "
            "(id, parent_feature_id, child_feature_id, relationship_kind, "
            " derived_from_ingestion_run_id, metadata_json, valid_from, is_current) "
            "SELECT md5('cert-grid-region-rel:' || g.i)::UUID, "
            "?::UUID, g.id, 'spatial_containment', ?::UUID, '{}', "
            "CURRENT_TIMESTAMP, TRUE FROM _bench_grid g",
            [ids["region"], ids["run"]],
        )
        con.execute(
            "INSERT INTO curated.indicator_result_set "
            "(id, indicator_slug, task_run_id, config_snapshot_id, parameters_hash, "
            " parameters_json, input_fingerprint, code_version, status, lineage_json, "
            " completed_at) VALUES "
            "(?::UUID, 'sp_walkability_index', uuid(), uuid(), 'cert-params', '{}', "
            " 'cert-upstream', 'certification-v1', 'succeeded', '{}', CURRENT_TIMESTAMP)",
            [ids["upstream"]],
        )
        con.execute(
            "INSERT INTO curated.indicator_result "
            "(id, result_set_id, feature_id, value_type, value_numeric, unit, "
            " quality_flag, status, lineage_json) "
            "SELECT md5('cert-upstream-result:' || p.i)::UUID, "
            "?::UUID, p.id, 'numeric', "
            "       ((p.i % 2001)::DOUBLE - 1000.0) / 100.0, "
            "       'index', 'ok', 'ok', '{}' FROM _bench_point p",
            [ids["upstream"]],
        )
        # Direct SQL is appropriate for a performance fixture, but production
        # canonical writers publish these generations transactionally. Mirror
        # that publication explicitly so certification exercises the fast proof.
        bump_generations(
            con,
            [
                feature_term("region"),
                feature_term("grid_cell"),
                feature_term("sample_point"),
                relationship_term("sample_point", "spatial_containment"),
                relationship_term("grid_cell", "spatial_containment"),
            ],
        )
        seed_population(pb)
        con.execute("CHECKPOINT")
    finally:
        pb.close()

    # The seeder's SOURCE is part of the identity, not just its dimensions.
    # Hashing only {version, scale, cells, points} meant editing the seeding SQL
    # without remembering to bump FIXTURE_GENERATOR_VERSION left the identity
    # unchanged, so `compare` would happily certify a candidate against a
    # baseline built from semantically different data — exactly the invalid
    # comparison the identity exists to prevent.
    #
    # This is also what makes cross-machine comparison legitimate: baseline and
    # candidate cannot share a fixture FILE across CI runners, but the seeder is
    # deterministic (uuid5 + set-based SQL), so equal identity means equal data.
    seeder_source = "".join(
        inspect.getsource(fn)
        for fn in (_seed_fixture, seed_population, _ensure_weighted_upstream)
    )
    fixture_identity = hashlib.sha256(
        json.dumps(
            {
                "generator_version": FIXTURE_GENERATOR_VERSION,
                "scale": scale,
                "grid_cells": n_cells,
                "sample_points": n_points,
                "seeder_sha256": hashlib.sha256(seeder_source.encode()).hexdigest(),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    # Seed the weighted rollup's upstream INTO the fixture, before the file is
    # hashed, so it is paid once at prepare time rather than inside every
    # measured trial (where it corrupted the weighted class's RSS figure).
    _seed_weighted_upstream(db_path, project_id, fixture_identity)
    digest = _sha256_file(db_path)
    manifest = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "backend": "duckdb",
        "scale": scale,
        "grid_cells": n_cells,
        "sample_points": n_points,
        "project_id": str(project_id),
        "fixture_identity": fixture_identity,
        "fixture_file_sha256": digest,
        "reference_commit": REFERENCE_COMMIT,
        "execution_inventory": catalog_execution_inventory(),
    }
    _manifest_path(db_path).write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return manifest


def _seed_postgres_fixture(fixture: Path, *, scale: Scale) -> dict[str, Any]:
    """The server edition's `prepare`. The fixture is a SCHEMA in the cluster
    named by GHSCI_TEST_POSTGRES_DSN; the --fixture path anchors only the
    manifest file."""
    from tests.perf import _certify_postgres as pg

    n_cells, n_points = _SCALES[scale]
    seeded = pg.seed_fixture(
        scale=scale,
        n_cells=n_cells,
        n_points=n_points,
        generator_version=FIXTURE_GENERATOR_VERSION,
        grid_dir=_grid_dir(_manifest_path(fixture)),
    )
    manifest = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "scale": scale,
        "grid_cells": n_cells,
        "sample_points": n_points,
        "reference_commit": REFERENCE_COMMIT,
        "execution_inventory": catalog_execution_inventory(),
        **seeded,
    }
    _manifest_path(fixture).write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return manifest


def _canonical_result_snapshot(
    con: Any, result_set_id: UUID
) -> tuple[str, list[list[Any]]]:
    rows = con.execute(
        "SELECT feature_id::VARCHAR, value_type, value_numeric, value_text, "
        "       value_json::VARCHAR, unit, quality_flag, confidence, status "
        "FROM curated.indicator_result WHERE result_set_id = ? "
        "ORDER BY feature_id",
        [str(result_set_id)],
    ).fetchall()
    return _snapshot_from_rows(rows)


def _snapshot_from_rows(rows: list[Any]) -> tuple[str, list[list[Any]]]:
    """Structure digest + canonical snapshot from already-ordered raw rows —
    shared by both backends so the two editions hash identically."""
    structure_hasher = hashlib.sha256()
    snapshot: list[list[Any]] = []
    for row in rows:
        (
            feature_id,
            value_type,
            numeric,
            text_value,
            json_value,
            unit,
            quality,
            confidence,
            status,
        ) = row
        canonical = [
            feature_id,
            value_type,
            float(numeric) if numeric is not None else None,
            text_value,
            json_value,
            unit,
            quality,
            float(confidence) if confidence is not None else None,
            status,
        ]
        snapshot.append(canonical)
        structure = [
            feature_id,
            value_type,
            numeric is not None,
            text_value,
            json_value,
            unit,
            quality,
            confidence is not None,
            status,
        ]
        structure_hasher.update(json.dumps(structure, separators=(",", ":")).encode())
        structure_hasher.update(b"\n")
    return structure_hasher.hexdigest(), snapshot


def _result_snapshot_failures(
    expected: list[list[Any]], actual: list[list[Any]]
) -> list[str]:
    """Exact structural parity plus the declared numeric tolerance."""
    if len(expected) != len(actual):
        return [
            f"canonical result length differs: expected={len(expected)} "
            f"actual={len(actual)}"
        ]
    for index, (left, right) in enumerate(zip(expected, actual, strict=True)):
        for field in (0, 1, 3, 4, 5, 6, 8):
            if left[field] != right[field]:
                return [f"canonical result differs at row {index}, field {field}"]
        for field in (2, 7):
            lhs, rhs = left[field], right[field]
            if lhs is None or rhs is None:
                if lhs is not rhs:
                    return [f"canonical numeric null differs at row {index}"]
            elif not math.isclose(float(lhs), float(rhs), rel_tol=1e-12, abs_tol=1e-12):
                return [
                    f"canonical numeric value differs at row {index}: "
                    f"expected={lhs!r} actual={rhs!r}"
                ]
    return []


def _assert_mean_parity(con: Any, result_set_id: UUID) -> None:
    # The oracle below re-derives the grid mean from the upstream's persisted
    # sample-point rows. Those are a compute intermediate now (see
    # indicators/_ephemeral.py) and a fixture regenerated under the default
    # settings has none — every grid cell would then read as a mismatch, which
    # says nothing about the aggregation this function exists to check. Seed
    # certification fixtures with GHSCI_PERSIST_SAMPLE_GRAIN=1 so the
    # independent check keeps its independent input.
    upstream_rows = con.execute(
        "SELECT count(*) FROM curated.indicator_result ir "
        "JOIN curated.indicator_result_set rs ON rs.id = ir.result_set_id "
        "WHERE rs.indicator_slug='sp_walkability_index' AND rs.status='succeeded'"
    ).fetchone()[0]
    if not upstream_rows:
        raise AssertionError(
            "mean parity cannot be checked: sp_walkability_index kept no rows in "
            "this fixture. Re-seed it with GHSCI_PERSIST_SAMPLE_GRAIN=1 so the "
            "grid mean has an independent oracle to be compared against."
        )
    mismatch = con.execute(
        "WITH expected AS ("
        " SELECT fr.parent_feature_id AS feature_id, AVG(ir.value_numeric) AS value "
        " FROM curated.indicator_result ir "
        " JOIN curated.indicator_result_set rs ON rs.id=ir.result_set_id "
        " JOIN curated.feature_relationship fr ON fr.child_feature_id=ir.feature_id "
        " WHERE rs.indicator_slug='sp_walkability_index' AND rs.status='succeeded' "
        "   AND fr.is_current AND fr.scenario_id IS NULL "
        "   AND fr.relationship_kind='spatial_containment' "
        " GROUP BY fr.parent_feature_id"
        "), actual AS ("
        " SELECT feature_id, value_numeric AS value FROM curated.indicator_result "
        " WHERE result_set_id=?"
        ") SELECT count(*) FROM expected e FULL JOIN actual a USING(feature_id) "
        "WHERE e.feature_id IS NULL OR a.feature_id IS NULL "
        "   OR abs(e.value - a.value) > 1e-12 + 1e-12 * abs(e.value)",
        [str(result_set_id)],
    ).fetchone()[0]
    if mismatch:
        raise AssertionError(f"mean parity failed for {mismatch} grid-cell results")


def _seed_weighted_upstream(
    db_path: Path, project_id: ProjectId, fixture_identity: str
) -> None:
    """Open the freshly seeded fixture and add the weighted rollup's upstream."""
    con, pb = _open_project(db_path, project_id, _grid_dir(_manifest_path(db_path)))
    try:
        _ensure_weighted_upstream(con, fixture_identity)
        con.execute("CHECKPOINT")
    finally:
        pb.close()


def _ensure_weighted_upstream(con: Any, fixture_identity: str) -> None:
    """Build the deterministic grid-level input the weighted rollup consumes.

    Called from ``prepare``, so it lands in the immutable fixture and is paid
    ONCE. It used to run inside the measured child, where it made the weighted
    class's memory figure meaningless: the parent samples peak RSS across the
    child's whole lifetime while ``rss_before`` is captured after this 1.38M-row
    join, so the build's footprint was attributed to the indicator.

    The trial clears result sets for the slug under test (see ``_worker``), so
    seeding this here does not let the mean class reuse a pre-existing result
    instead of computing one.
    """
    existing = con.execute(
        "SELECT 1 FROM curated.indicator_result_set "
        "WHERE indicator_slug = 'local_walkability' AND status = 'succeeded'"
    ).fetchone()
    if existing is not None:
        return
    result_set_id = str(
        uuid5(
            NAMESPACE_URL,
            f"{fixture_identity}:weighted-upstream-result-set",
        )
    )
    con.execute(
        "INSERT INTO curated.indicator_result_set "
        "(id, indicator_slug, task_run_id, config_snapshot_id, parameters_hash, "
        " parameters_json, input_fingerprint, code_version, status, lineage_json, "
        " completed_at) VALUES "
        "(?::UUID, 'local_walkability', uuid(), uuid(), 'cert-weighted-params', "
        " '{}', 'cert-weighted-upstream', 'certification-v1', 'succeeded', '{}', "
        " CURRENT_TIMESTAMP)",
        [result_set_id],
    )
    con.execute(
        "INSERT INTO curated.indicator_result "
        "(id, result_set_id, feature_id, value_type, value_numeric, unit, "
        " quality_flag, status, lineage_json) "
        "SELECT md5('cert-grid-upstream-result:' || fr.parent_feature_id)::UUID, "
        "       ?::UUID, fr.parent_feature_id, 'numeric', AVG(ir.value_numeric), "
        "       'index', 'ok', 'ok', '{}' "
        "FROM curated.indicator_result ir "
        "JOIN curated.indicator_result_set rs ON rs.id = ir.result_set_id "
        "JOIN curated.feature_relationship fr ON fr.child_feature_id = ir.feature_id "
        "WHERE rs.indicator_slug = 'sp_walkability_index' "
        "  AND rs.status = 'succeeded' "
        "  AND fr.is_current = TRUE AND fr.scenario_id IS NULL "
        "  AND fr.relationship_kind = 'spatial_containment' "
        "GROUP BY fr.parent_feature_id",
        [result_set_id],
    )


def _assert_weighted_parity(con: Any, result_set_id: UUID) -> None:
    # The people ``seed_population`` gives each square, from its number.
    people = "(50.0 + split_part(child.source_record_ref, '-', 3)::BIGINT % 4951)"
    mismatch = con.execute(
        "WITH expected AS ("
        " SELECT fr.parent_feature_id AS feature_id, "
        f"        SUM(ir.value_numeric * {people} * "
        "            TRY_CAST(child.attributes_json ->> "
        "              '$.analysis_region_overlap_fraction' AS DOUBLE)) / "
        f"        NULLIF(SUM({people} * "
        "            TRY_CAST(child.attributes_json ->> "
        "              '$.analysis_region_overlap_fraction' AS DOUBLE)), 0) AS value "
        " FROM curated.indicator_result ir "
        " JOIN curated.indicator_result_set rs ON rs.id = ir.result_set_id "
        " JOIN curated.feature child ON child.id = ir.feature_id "
        " JOIN curated.feature_relationship fr ON fr.child_feature_id=ir.feature_id "
        " JOIN curated.feature parent ON parent.id = fr.parent_feature_id "
        " WHERE rs.indicator_slug='local_walkability' AND rs.status='succeeded' "
        "   AND ir.value_numeric IS NOT NULL AND isfinite(ir.value_numeric) "
        "   AND child.is_current AND child.type_slug='grid_cell' "
        "   AND fr.is_current AND fr.scenario_id IS NULL "
        "   AND fr.relationship_kind='spatial_containment' "
        "   AND parent.is_current AND parent.type_slug='region' "
        " GROUP BY fr.parent_feature_id"
        "), actual AS ("
        " SELECT feature_id, value_numeric AS value FROM curated.indicator_result "
        " WHERE result_set_id=?"
        ") SELECT count(*) FROM expected e FULL JOIN actual a USING(feature_id) "
        "WHERE e.feature_id IS NULL OR a.feature_id IS NULL "
        "   OR abs(e.value - a.value) > 1e-12 + 1e-12 * abs(e.value)",
        [str(result_set_id)],
    ).fetchone()[0]
    if mismatch:
        raise AssertionError(
            f"weighted-mean parity failed for {mismatch} regional results"
        )


def _worker(
    db_path: Path,
    manifest_path: Path,
    output: Path,
    indicator_slug: CertifiedIndicator,
) -> int:
    manifest = json.loads(manifest_path.read_text())
    project_id = ProjectId(UUID(manifest["project_id"]))
    # The code identity is computed once per process and cached, and a worker
    # process runs every indicator of a run under it. A trial is one indicator
    # in a fresh process, so compute it here, outside the timed window like the
    # imports; inside, a per-process cost was certified as a per-indicator one.
    indicator_code_version(indicator_registry.get_spec(indicator_slug))
    if manifest.get("backend", "duckdb") == "postgres":
        return _worker_postgres(
            db_path, manifest, _grid_dir(manifest_path), output, indicator_slug
        )
    con, pb = _open_project(db_path, project_id, _grid_dir(manifest_path))
    # Clear any result set for the slug under test: the fixture ships a seeded
    # upstream, and the duplicate guard would otherwise hand back a stored
    # result instead of running the kernel, certifying nothing.
    con.execute(
        "DELETE FROM curated.indicator_result WHERE result_set_id IN "
        "(SELECT id FROM curated.indicator_result_set WHERE indicator_slug = ?)",
        [indicator_slug],
    )
    con.execute(
        "DELETE FROM curated.indicator_result_set WHERE indicator_slug = ?",
        [indicator_slug],
    )
    recorder = TaskPerformanceRecorder()
    process = psutil.Process()
    rss_before = int(process.memory_info().rss)
    started = time.perf_counter()
    try:
        worker = IndicatorWorker(
            project_backend=pb,
            project_id=project_id,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            registry=indicator_registry,
            scratch_dir=db_path.parent / "scratch",
        )
        with bind_task_performance(recorder):
            result_set = worker.run_indicator(indicator_slug, task_id=TaskId(uuid4()))
        elapsed = time.perf_counter() - started
        if indicator_slug == "local_walkability":
            _assert_mean_parity(con, result_set.id)
        else:
            _assert_weighted_parity(con, result_set.id)
        structure_digest, results = _canonical_result_snapshot(con, result_set.id)
        metrics = recorder.snapshot().model_dump(mode="json")
        payload = {
            "wall_seconds": elapsed,
            "rss_before_compute_bytes": rss_before,
            "rss_after_compute_bytes": int(process.memory_info().rss),
            "canonical_structure_sha256": structure_digest,
            "canonical_results": results,
            "result_rows": len(results),
            "performance": metrics,
        }
        output.write_text(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    finally:
        pb.close()


def _worker_postgres(
    db_path: Path,
    manifest: dict[str, Any],
    grid_dir: Path,
    output: Path,
    indicator_slug: CertifiedIndicator,
) -> int:
    """The measured body, server edition. Same shape as the DuckDB worker:
    clear the certified slug, run the production IndicatorWorker, assert
    parity against an independent SQL aggregate, snapshot canonically."""
    from tests.perf import _certify_postgres as pg

    project_id = ProjectId(UUID(manifest["project_id"]))
    backend = pg.open_backend(manifest["schema"])
    try:
        pb = pg.open_project(backend, project_id, grid_dir)
        pg.clear_slug_results(backend, project_id, indicator_slug)
        recorder = TaskPerformanceRecorder()
        process = psutil.Process()
        rss_before = int(process.memory_info().rss)
        started = time.perf_counter()
        worker = IndicatorWorker(
            project_backend=pb,
            project_id=project_id,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            registry=indicator_registry,
            scratch_dir=db_path.parent / "scratch",
        )
        with bind_task_performance(recorder):
            result_set = worker.run_indicator(indicator_slug, task_id=TaskId(uuid4()))
        elapsed = time.perf_counter() - started
        if indicator_slug == "local_walkability":
            pg.assert_mean_parity(backend, project_id, result_set.id)
        else:
            pg.assert_weighted_parity(backend, project_id, result_set.id)
        rows = pg.canonical_result_snapshot(backend, project_id, result_set.id)
        structure_digest, results = _snapshot_from_rows(rows)
        metrics = recorder.snapshot().model_dump(mode="json")
        payload = {
            "wall_seconds": elapsed,
            "rss_before_compute_bytes": rss_before,
            "rss_after_compute_bytes": int(process.memory_info().rss),
            "canonical_structure_sha256": structure_digest,
            "canonical_results": results,
            "result_rows": len(results),
            "performance": metrics,
        }
        output.write_text(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    finally:
        backend.close()


def _process_tree_rss(root: psutil.Process) -> int:
    processes = [root]
    try:
        processes.extend(root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied, PermissionError):
        pass
    total = 0
    for process in processes:
        try:
            total += int(process.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied, PermissionError):
            continue
    return total


def _run_trial(
    fixture: Path,
    manifest_path: Path,
    indicator_slug: CertifiedIndicator,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ghsci-cert-") as tmp:
        root = Path(tmp)
        worker_output = root / "worker.json"
        manifest = json.loads(manifest_path.read_text())
        if manifest.get("backend", "duckdb") == "postgres":
            # No file to clone: the trial reuses the fixture schema, and the
            # worker's slug-scoped delete restores the same logical start
            # state. The token path only anchors the worker's scratch dir.
            trial_db = root / "pg-trial"
        else:
            trial_db = root / "trial.duckdb"
            shutil.copy2(fixture, trial_db)
        command = [
            sys.executable,
            "-m",
            "tests.perf.certify_indicator_execution",
            "_worker",
            "--fixture",
            str(trial_db),
            "--manifest",
            str(manifest_path),
            "--output",
            str(worker_output),
            "--indicator-slug",
            indicator_slug,
        ]
        child = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2])
        process = psutil.Process(child.pid)
        peak_rss = 0
        samples = 0
        while child.poll() is None:
            peak_rss = max(peak_rss, _process_tree_rss(process))
            samples += 1
            # 5 ms, not 50: the weighted class runs in ~49 ms, so the old
            # interval landed roughly one sample inside the region of interest
            # and the "peak" was whatever that single sample happened to catch.
            time.sleep(0.005)
        peak_rss = max(peak_rss, _process_tree_rss(process))
        samples += 1
        if child.returncode != 0:
            raise RuntimeError(f"certification worker exited {child.returncode}")
        trial: dict[str, Any] = json.loads(worker_output.read_text())
        trial["peak_process_tree_rss_bytes"] = peak_rss
        # Published so a thin sample count is visible rather than silently
        # producing a confident-looking number from two observations.
        trial["rss_samples"] = samples
        trial["incremental_peak_rss_bytes"] = max(
            0, peak_rss - int(trial["rss_before_compute_bytes"])
        )
        return trial


def _percentile(values: list[float], percentile: float) -> float:
    """Linear-interpolated percentile.

    With the default 3-5 trials this is effectively the maximum: there are not
    enough samples for a p95 to mean what the name suggests. The trial count is
    reported alongside it so a reader can tell which they are looking at.
    """
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    fraction = position - low
    return ordered[low] * (1 - fraction) + ordered[high] * fraction


def _summarize_trials(trials: list[dict[str, Any]]) -> dict[str, Any]:
    walls = [float(t["wall_seconds"]) for t in trials]
    rss = [int(t["incremental_peak_rss_bytes"]) for t in trials]
    fingerprint = [
        float(t["performance"]["phases"].get("fingerprint_inputs", 0.0)) for t in trials
    ]
    return {
        "median_wall_seconds": statistics.median(walls),
        "p95_wall_seconds": _percentile(walls, 0.95),
        "worst_wall_seconds": max(walls),
        "median_incremental_peak_rss_bytes": int(statistics.median(rss)),
        "worst_incremental_peak_rss_bytes": max(rss),
        "median_fingerprint_inputs_seconds": statistics.median(fingerprint),
        # Published so nobody reads "p95" from 5 trials as a real p95, and so a
        # run whose RSS sampler barely fired is visibly untrustworthy rather
        # than confidently wrong.
        "trials": len(trials),
        "min_rss_samples": min(int(t.get("rss_samples", 0)) for t in trials),
    }


def _run_certification(
    fixture: Path,
    output: Path,
    *,
    trials: int,
    warmups: int,
    indicator_slug: CertifiedIndicator,
) -> dict[str, Any]:
    manifest_path = _manifest_path(fixture)
    manifest = json.loads(manifest_path.read_text())
    backend = manifest.get("backend", "duckdb")
    if backend == "postgres":
        from tests.perf import _certify_postgres as pg

        handle = pg.open_backend(manifest["schema"])
        try:
            actual_fixture_digest = pg.fixture_digest(
                handle, UUID(manifest["project_id"])
            )
        finally:
            handle.close()
        if actual_fixture_digest != manifest["fixture_content_digest"]:
            raise ValueError(
                "fixture schema changed after preparation; refusing invalid comparison"
            )
    else:
        actual_fixture_digest = _sha256_file(fixture)
        if actual_fixture_digest != manifest["fixture_file_sha256"]:
            raise ValueError(
                "fixture changed after preparation; refusing invalid comparison"
            )
    for _ in range(warmups):
        _run_trial(fixture, manifest_path, indicator_slug)
    measured = [
        _run_trial(fixture, manifest_path, indicator_slug) for _ in range(trials)
    ]
    structure_digests = {trial["canonical_structure_sha256"] for trial in measured}
    row_counts = {trial["result_rows"] for trial in measured}
    canonical_results = measured[0].pop("canonical_results")
    snapshot_failures: list[str] = []
    for trial in measured[1:]:
        snapshot_failures.extend(
            _result_snapshot_failures(canonical_results, trial.pop("canonical_results"))
        )
    if len(structure_digests) != 1 or len(row_counts) != 1 or snapshot_failures:
        raise AssertionError("trials produced non-deterministic results")
    report = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "backend": backend,
        "reference_commit": REFERENCE_COMMIT,
        "git_commit": _git_commit(),
        "fixture_identity": manifest["fixture_identity"],
        "fixture_file_sha256": actual_fixture_digest,
        "fixture": manifest,
        "indicator_slug": indicator_slug,
        "execution_class": execution_class_for_spec(
            indicator_registry.get(indicator_slug).__indicator_spec__
        ),
        "canonical_structure_sha256": next(iter(structure_digests)),
        "canonical_results": canonical_results,
        "result_rows": next(iter(row_counts)),
        "trials": measured,
        "summary": _summarize_trials(measured),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True))
    return report


def _git_commit() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=Path(__file__).resolve().parents[2],
        text=True,
        capture_output=True,
        check=False,
    )
    return completed.stdout.strip() or "unknown"


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _grid_dir(manifest_path: Path) -> Path:
    """Beside the manifest; its files are never changed, so the trials share them."""
    return manifest_path.with_suffix(".grid")


def _manifest_path(fixture: Path) -> Path:
    return fixture.with_suffix(fixture.suffix + _FIXTURE_MANIFEST_SUFFIX)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--scale", choices=tuple(_SCALES), default="melbourne")
    prepare.add_argument("--fixture", type=Path, required=True)
    prepare.add_argument(
        "--backend",
        choices=("duckdb", "postgres"),
        default="duckdb",
        help=(
            "duckdb: seed a fixture file. postgres: seed a fixture SCHEMA in "
            "the cluster named by GHSCI_TEST_POSTGRES_DSN; --fixture then only "
            "anchors the manifest file. run/compare read the backend from the "
            "manifest/report, so only prepare takes the flag."
        ),
    )
    run = sub.add_parser("run")
    run.add_argument("--fixture", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--trials", type=int, default=5)
    run.add_argument("--warmups", type=int, default=1)
    run.add_argument(
        "--indicator-slug",
        choices=("local_walkability", "pop_walkability"),
        default="local_walkability",
    )
    compare = sub.add_parser("compare")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    compare.add_argument(
        "--mode",
        choices=("improvement", "regression"),
        default="improvement",
        help=(
            "improvement (default): certify one optimization, demanding the "
            "class speedup — re-running the same commit FAILS, by design. "
            "regression: gate an unrelated change, allowing a margin above "
            "parity so an unchanged commit passes. CI wants regression."
        ),
    )
    worker = sub.add_parser("_worker")
    worker.add_argument("--fixture", type=Path, required=True)
    worker.add_argument("--manifest", type=Path, required=True)
    worker.add_argument("--output", type=Path, required=True)
    worker.add_argument(
        "--indicator-slug",
        choices=("local_walkability", "pop_walkability"),
        required=True,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "prepare":
        args.fixture.parent.mkdir(parents=True, exist_ok=True)
        if args.backend == "postgres":
            if _manifest_path(args.fixture).exists():
                raise FileExistsError(
                    f"fixture manifest already exists: {_manifest_path(args.fixture)}"
                )
            manifest = _seed_postgres_fixture(args.fixture, scale=args.scale)
        else:
            if args.fixture.exists():
                raise FileExistsError(f"fixture already exists: {args.fixture}")
            manifest = _seed_fixture(args.fixture, scale=args.scale)
        print(json.dumps(manifest, indent=2, sort_keys=True))
        return 0
    if args.command == "run":
        if args.trials < 1 or args.warmups < 0:
            raise ValueError("trials must be >=1 and warmups must be >=0")
        report = _run_certification(
            args.fixture,
            args.output,
            trials=args.trials,
            warmups=args.warmups,
            indicator_slug=args.indicator_slug,
        )
        print(json.dumps(report["summary"], indent=2, sort_keys=True))
        return 0
    if args.command == "compare":
        baseline = json.loads(args.baseline.read_text())
        candidate = json.loads(args.candidate.read_text())
        failures = compare_reports(baseline, candidate, mode=args.mode)
        if failures:
            print("Certification failed:", file=sys.stderr)
            for failure in failures:
                print(f"- {failure}", file=sys.stderr)
            return 1
        print("Certification passed: results match and all performance gates passed.")
        return 0
    return _worker(args.fixture, args.manifest, args.output, args.indicator_slug)


if __name__ == "__main__":
    raise SystemExit(main())
