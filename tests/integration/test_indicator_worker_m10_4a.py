"""M10.4a — worker extensions for IndicatorResultInput + grouped_by.

Covers:
1. ``IndicatorResultInput`` resolution — composite indicator reads
   the upstream's most recent succeeded result_set.
2. ``grouped_by`` direct — Family-4-style aggregation: sample-point
   observations grouped to grid_cell parents via
   ``feature_relationship`` (single batch read,
   ``list_relationships_by_kind``).
3. Fingerprint includes upstream ``result_set_id`` so recomputing
   an upstream invalidates downstream cache.
4. Fingerprint includes relationship lineage so a scenario overlay
   that mutates ONLY containment forces a downstream recompute
   (critical for scenario correctness — was missing pre-M10.4a).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci import _code_identity
from ghsci.indicators import IndicatorWorker, _input_fingerprint, indicator_registry
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.duckdb_backend import duckdb_backend

# A simple square polygon (2 m x 2 m) for grid_cell test fixtures.
_SQUARE_WKB = "010300000001000000050000000000000000000000000000000000000000000000000000000000000000000040000000000000004000000000000000400000000000000040000000000000000000000000000000000000000000000000"


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    """Snapshot/restore the global indicator registry so this file's
    `_register_test_indicators()` calls don't leak into other test
    modules' fixtures (notably the population_per_sqkm builtin).
    """
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


@pytest.fixture
def project_backend(
    tmp_path: Path,
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId]]:
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    with duckdb_backend(tmp_path) as backend:
        yield (
            backend.open_project_backend(project_id),
            project_id,
            snapshot_id,
        )


# ---- helpers -----------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _seed_minimal_project(
    backend: Any,
) -> tuple[Any, Any, list[Any], list[Any], DataSourceId, IngestionRunId]:
    """Create grid_cell + sample_point feature_types + 2 grid_cells +
    4 sample_points (2 per cell) + spatial_containment relationships."""
    grid_type = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    sp_type = backend.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
        parent_type_slug="grid_cell",
    )
    src = backend.source_catalog.register_or_get_source(
        slot_name="seed",
        provider="x",
        storage_type="raster",
        integration_role="population",
        loader="x",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    run = IngestionRunId(uuid4())
    grids = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid_type.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_SQUARE_WKB,
                source_record_ref=f"cell-{i}",
                valid_from=_now(),
            )
            for i in (1, 2)
        ]
    )
    sps = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=sp_type.id,
                type_slug="sample_point",
                source_id=src.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_SQUARE_WKB,
                source_record_ref=f"sp-{i}",
                valid_from=_now(),
            )
            for i in range(1, 5)
        ]
    )
    # sp 0,1 → grid 0; sp 2,3 → grid 1
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=grids[0].id,
                child_feature_id=sps[0].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=_now(),
            ),
            RelationshipWrite(
                parent_feature_id=grids[0].id,
                child_feature_id=sps[1].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=_now(),
            ),
            RelationshipWrite(
                parent_feature_id=grids[1].id,
                child_feature_id=sps[2].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=_now(),
            ),
            RelationshipWrite(
                parent_feature_id=grids[1].id,
                child_feature_id=sps[3].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=_now(),
            ),
        ]
    )
    return grid_type, sp_type, grids, sps, src.id, run


# ---- 1. find_current_succeeded_result_set ------------------------------


def test_find_current_succeeded_result_set_returns_none_when_empty(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, _ = project_backend
    rs = backend.indicator_result.find_current_succeeded_result_set(
        indicator_slug="anything", scenario_id=None
    )
    assert rs is None


def test_find_latest_succeeded_result_set_returns_most_recent(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, _, snap_id = project_backend
    from ghsci.storage.ids import TaskId

    # Register an indicator definition so the FK on
    # indicator_result_set.indicator_slug is satisfied.
    _register_test_indicators()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())

    older = backend.indicator_result.open_result_set(
        indicator_slug="m10test_upstream",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=snap_id,
        parameters_hash="h1",
        parameters_json={},
        input_fingerprint="fp1",
        code_version="v1",
    )
    backend.indicator_result.complete_result_set(
        older.id, status="succeeded", completed_at=_now()
    )
    newer = backend.indicator_result.open_result_set(
        indicator_slug="m10test_upstream",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=snap_id,
        parameters_hash="h2",
        parameters_json={},
        input_fingerprint="fp2",
        code_version="v1",
    )
    backend.indicator_result.complete_result_set(
        newer.id, status="succeeded", completed_at=_now()
    )
    found = backend.indicator_result.find_latest_succeeded_result_set(
        indicator_slug="m10test_upstream", scenario_id=None
    )
    assert found is not None
    assert found.id == newer.id


# ---- 2. IndicatorResultInput resolution + 3. fingerprint includes upstream rs


def _register_test_indicators() -> tuple[Any, Any]:
    """Define an upstream "direct" indicator and a downstream
    "composite" that reads it via IndicatorResultInput."""
    indicator_registry.clear()

    @indicator(
        slug="m10test_upstream",
        name="upstream",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
            ),
        },
    )
    def upstream(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id,
                value=float(obs.value_numeric or 0.0) * 2.0,
            )

    @indicator(
        slug="m10test_composite",
        name="composite",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "up": IndicatorResultInput(
                dependency_indicator_slug="m10test_upstream",
            ),
        },
    )
    def composite(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for r in inputs["up"]:
            yield IndicatorResultRow(
                feature_id=r.feature_id,
                value=float(r.value_numeric) + 1.0,
            )

    return upstream, composite


def test_composite_reads_upstream_and_fingerprint_changes_on_recompute(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, project_id, snap_id = project_backend
    grid_type, _, grids, _, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=10.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            ),
            ObservationWrite(
                feature_id=grids[1].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=20.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            ),
        ]
    )

    _register_test_indicators()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    up_rs1 = worker.run_indicator("m10test_upstream")
    assert up_rs1.status == "succeeded"

    comp_rs1 = worker.run_indicator("m10test_composite")
    rows = backend.indicator_result.list_results(comp_rs1.id)
    values = sorted(r.value_numeric for r in rows)
    # composite = upstream * 2 + 1 → {10*2+1, 20*2+1} = {21, 41}
    assert values == [21.0, 41.0]

    # Recompute upstream with NEW observations (different values).
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=100.0,
                source_id=src_id,
                ingestion_run_id=IngestionRunId(uuid4()),
                valid_from=_now(),
            ),
        ]
    )
    up_rs2 = worker.run_indicator("m10test_upstream")
    assert up_rs2.id != up_rs1.id, (
        "upstream should produce a new result_set after observations changed"
    )

    # Composite re-run should produce a NEW result_set because its
    # fingerprint payload includes upstream.id; even before that the
    # row data has changed too, but this test specifically verifies
    # the upstream-result_set lineage signal.
    comp_rs2 = worker.run_indicator("m10test_composite")
    assert comp_rs2.id != comp_rs1.id


def test_composite_raises_when_upstream_missing(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, project_id, snap_id = project_backend
    _register_test_indicators()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )
    from ghsci.indicators.worker import IndicatorWorkerError

    with pytest.raises(IndicatorWorkerError, match="no succeeded result_set"):
        worker.run_indicator("m10test_composite")


def test_worker_recomputes_stale_running_duplicate_result_set(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """A stale running result_set from an orphaned worker must not be returned as
    task success; downstream indicators only consume succeeded upstreams."""
    backend, project_id, snap_id = project_backend
    _, _, grids, _, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=10.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
        ]
    )

    _register_test_indicators()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    first = worker.run_indicator("m10test_upstream")
    backend.indicator_result.complete_result_set(
        first.id, status="failed", completed_at=_now()
    )
    stale = backend.indicator_result.open_result_set(
        indicator_slug="m10test_upstream",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode=None,
        config_snapshot_id=snap_id,
        parameters_hash=first.parameters_hash,
        parameters_json=first.parameters_json,
        input_fingerprint=first.input_fingerprint,
        code_version=first.code_version,
    )

    recovered = worker.run_indicator("m10test_upstream", task_id=TaskId(uuid4()))

    assert recovered.status == "succeeded"
    assert recovered.id != stale.id
    assert backend.indicator_result.get_result_set(stale.id).status == "failed"


def test_worker_context_uses_persisted_task_id(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, project_id, snap_id = project_backend
    _, _, grids, _, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=10.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
        ]
    )

    indicator_registry.clear()
    captured: dict[str, TaskId] = {}

    @indicator(
        slug="m10test_task_identity",
        name="task identity",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        inputs={
            "obs": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
            ),
        },
    )
    def task_identity(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        captured["task_id"] = ctx.task_id
        for obs in inputs["obs"]:
            yield IndicatorResultRow(feature_id=obs.feature_id, value=1.0)

    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    task_id = TaskId(uuid4())
    rs = worker.run_indicator("m10test_task_identity", task_id=task_id)

    assert rs.task_run_id == task_id
    assert captured["task_id"] == task_id


def test_worker_failure_records_structured_lineage(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, project_id, snap_id = project_backend
    _, _, grids, _, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=10.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
        ]
    )

    indicator_registry.clear()

    @indicator(
        slug="m10test_failing",
        name="failing",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        inputs={
            "obs": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
            ),
        },
    )
    def failing(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        raise RuntimeError("kernel exploded")

    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    task_id = TaskId(uuid4())
    with pytest.raises(RuntimeError, match="kernel exploded"):
        worker.run_indicator("m10test_failing", task_id=task_id)

    row = backend._con.execute(  # noqa: SLF001
        "SELECT id FROM curated.indicator_result_set WHERE task_run_id = ?",
        [str(task_id)],
    ).fetchone()
    assert row is not None
    failed = backend.indicator_result.get_result_set(row[0])
    assert failed.status == "failed"
    assert failed.task_run_id == task_id
    assert failed.lineage_json["error"] == {
        "type": "RuntimeError",
        "message": "kernel exploded",
        "indicator_slug": "m10test_failing",
        "task_id": str(task_id),
        "phase": "kernel",
    }


def test_worker_flags_out_of_range_values_instead_of_failing_the_run(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """A value outside the declared range is persisted as ``suspect``, not raised.

    This asserted a raise until ``_result_writer`` made the declared-range gate
    flag-don't-fail: a whole-city run must not die because one cell lands just
    outside a bound, and ``suspect`` is what the closed quality vocabulary carries
    the value for. The violation stays durable, queryable and countable, which a
    refusal to persist would not."""
    backend, project_id, snap_id = project_backend
    _, _, grids, _, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=10.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
        ]
    )

    indicator_registry.clear()

    @indicator(
        slug="m10test_invalid_output",
        name="invalid output",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        valid_min=0.0,
        valid_max=1.0,
        inputs={
            "obs": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
            ),
        },
    )
    def invalid_output(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(feature_id=obs.feature_id, value=2.0)

    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    task_id = TaskId(uuid4())
    rs = worker.run_indicator("m10test_invalid_output", task_id=task_id)

    # The run succeeds and the row is kept — flagged, so the violation is
    # queryable rather than lost with the rest of the indicator's output.
    assert rs.status == "succeeded"
    rows = backend.indicator_result.list_results(rs.id)
    assert [r.value_numeric for r in rows] == [2.0]
    assert [r.quality_flag for r in rows] == ["suspect"]


# ---- 4. grouped_by direct + 5. relationship lineage in fingerprint ------


def _register_grouped_indicator() -> Any:
    """Register an upstream sample-point indicator + a grouped
    aggregator that mirrors Family 4's pattern: composite indicator
    reads upstream IndicatorResults at sample_point grain via
    IndicatorResultInput(grouped_by="grid_cell")."""
    indicator_registry.clear()

    @indicator(
        slug="m10test_sp_metric",
        name="sample point metric",
        computation_kind="direct",
        result_grain="sample_point",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="metric",
                feature_type_slug="sample_point",
            ),
        },
    )
    def sp_metric(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id,
                value=float(obs.value_numeric or 0.0),
            )

    @indicator(
        slug="m10test_grouped_mean",
        name="grouped mean",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="mean",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "vals": IndicatorResultInput(
                dependency_indicator_slug="m10test_sp_metric",
                grouped_by="grid_cell",
            ),
        },
    )
    def grouped_mean(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        grouped = inputs["vals"]
        # Worker hands us dict[grid_cell_id, list[IndicatorResultRow]]
        for parent_id, rows in grouped.items():
            values = [
                float(r.value_numeric) for r in rows if r.value_numeric is not None
            ]
            if values:
                yield IndicatorResultRow(
                    feature_id=parent_id,
                    value=sum(values) / len(values),
                )

    return sp_metric, grouped_mean


def _register_grouped_aggregate_indicator() -> Any:
    """Register the optimized Family-4 shape:
    IndicatorResultInput(grouped_by=..., aggregation="mean")."""
    indicator_registry.clear()

    @indicator(
        slug="m10test_sp_metric_fast",
        name="sample point metric fast",
        computation_kind="direct",
        result_grain="sample_point",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="metric",
                feature_type_slug="sample_point",
            ),
        },
    )
    def sp_metric(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id,
                value=float(obs.value_numeric or 0.0),
            )

    @indicator(
        slug="m10test_grouped_mean_fast",
        name="grouped mean fast",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="mean",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "vals": IndicatorResultInput(
                dependency_indicator_slug="m10test_sp_metric_fast",
                grouped_by="grid_cell",
                aggregation="mean",
            ),
        },
    )
    def grouped_mean_fast(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for parent_id, value in inputs["vals"].items():
            yield IndicatorResultRow(feature_id=parent_id, value=float(value))

    return sp_metric, grouped_mean_fast


def test_grouped_by_direct_aggregates_sample_points_to_grid_cells(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, project_id, snap_id = project_backend
    _, _, grids, sps, src_id, run_id = _seed_minimal_project(backend)
    # sps[0,1] in grids[0], sps[2,3] in grids[1].
    # observations: 4, 6 in grid 0 → mean 5; 10, 20 in grid 1 → mean 15.
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[0].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=4.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            ),
            ObservationWrite(
                feature_id=sps[1].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=6.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            ),
            ObservationWrite(
                feature_id=sps[2].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=10.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            ),
            ObservationWrite(
                feature_id=sps[3].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=20.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            ),
        ]
    )

    _register_grouped_indicator()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )
    # Run upstream first so the composite has something to read.
    worker.run_indicator("m10test_sp_metric")
    rs = worker.run_indicator("m10test_grouped_mean")
    rows = {
        r.feature_id: r.value_numeric
        for r in backend.indicator_result.list_results(rs.id)
    }
    assert rows[grids[0].id] == 5.0
    assert rows[grids[1].id] == 15.0


def test_grouped_by_fingerprint_changes_when_relationships_change(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """Critical scenario-correctness check: same observation values,
    different containment topology → fingerprint must differ, so
    the duplicate-run guard does not return a stale cached result."""
    backend, project_id, snap_id = project_backend
    _, _, grids, sps, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=float(i + 1),
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i in range(4)
        ]
    )
    _register_grouped_indicator()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    worker.run_indicator("m10test_sp_metric")
    rs1 = worker.run_indicator("m10test_grouped_mean")
    fp1 = rs1.input_fingerprint

    # Re-run: same data + same relationships → same fingerprint, cache hit.
    rs1_again = worker.run_indicator("m10test_grouped_mean")
    assert rs1_again.id == rs1.id

    # Now move sp[1] from grid_0 to grid_1 by inserting a new
    # relationship row (the bulk_upsert retires the old current row
    # and inserts a new one in the same transaction).
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=grids[1].id,
                child_feature_id=sps[1].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=IngestionRunId(uuid4()),
                valid_from=_now(),
            ),
        ]
    )

    rs2 = worker.run_indicator("m10test_grouped_mean")
    assert rs2.id != rs1.id, (
        "containment topology change must invalidate the fingerprint"
    )
    assert rs2.input_fingerprint != fp1


def test_grouped_aggregate_fast_path_fingerprint_changes_when_relationships_change(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """Regression for the SQL-pushdown path: it must fingerprint the effective
    containment lineage, not just the upstream result_set identity."""
    backend, project_id, snap_id = project_backend
    _, _, grids, sps, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=float(i + 1),
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i in range(4)
        ]
    )
    _register_grouped_aggregate_indicator()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    worker.run_indicator("m10test_sp_metric_fast")
    rs1 = worker.run_indicator("m10test_grouped_mean_fast")
    rs1_again = worker.run_indicator("m10test_grouped_mean_fast")
    assert rs1_again.id == rs1.id

    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=grids[1].id,
                child_feature_id=sps[1].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=IngestionRunId(uuid4()),
                valid_from=_now(),
            ),
        ]
    )

    rs2 = worker.run_indicator("m10test_grouped_mean_fast")
    assert rs2.id != rs1.id
    assert rs2.input_fingerprint != rs1.input_fingerprint


def test_grouped_by_filters_relationships_to_requested_parent_type(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """Regression: codex round-1 finding. The grouping must filter
    by the **declared** parent_type_slug. A child with only a
    wrong-grain containment row (e.g., directly attached to a region
    instead of its declared grid_cell parent) must NOT have its
    indicator results keyed to that wrong-grain parent.
    """
    backend, project_id, snap_id = project_backend
    _, sp_type, grids, sps, src_id, run_id = _seed_minimal_project(backend)

    # Add a wrong-grain feature_type + an extra "decoy" sample point
    # whose ONLY current containment edge points to a region. The
    # grouping pass must skip this child (no grid_cell parent), and
    # region.id must NOT appear as a group key in the result rows.
    region_type = backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )
    # The decoy region + sample_point are added as an incremental batch on
    # the seed's source but under the SAME ingestion run (``run_id``). Orphan
    # retirement keys on the ingestion run, so this pure ADD does not retire
    # the legit ``sp-1..sp-4`` (a fresh run would have marked them prior-apply
    # orphans). region.id must still never appear as a grid group key.
    region = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_type.id,
                type_slug="region",
                source_id=src_id,
                ingestion_run_id=run_id,
                geometry_wkb_hex=_SQUARE_WKB,
                source_record_ref="region-1",
                valid_from=_now(),
            )
        ]
    )[0]
    decoy_sp = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=sp_type.id,
                type_slug="sample_point",
                source_id=src_id,
                ingestion_run_id=run_id,
                geometry_wkb_hex=_SQUARE_WKB,
                source_record_ref="sp-decoy",
                valid_from=_now(),
            )
        ]
    )[0]
    # Cross-grain containment: a sample_point points directly at a
    # region (skipping the grid_cell layer). The grouped_by="grid_cell"
    # lookup must ignore this row, dropping decoy_sp from grouping.
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=region.id,
                child_feature_id=decoy_sp.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run_id,
                valid_from=_now(),
            ),
        ]
    )

    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=float(i + 1),
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i in range(4)
        ]
        + [
            ObservationWrite(
                feature_id=decoy_sp.id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=99.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            ),
        ]
    )

    _register_grouped_indicator()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )
    worker.run_indicator("m10test_sp_metric")
    rs = worker.run_indicator("m10test_grouped_mean")
    rows = {
        r.feature_id: r.value_numeric
        for r in backend.indicator_result.list_results(rs.id)
    }

    # region.id must NOT appear (the decoy's wrong-grain row was
    # filtered out). The legitimate groupings still hold:
    #   sps[0,1]→grids[0]: mean(1, 2) = 1.5
    #   sps[2,3]→grids[1]: mean(3, 4) = 3.5
    # The decoy_sp's value (99.0) must NOT pollute either group.
    assert region.id not in rows
    assert rows[grids[0].id] == 1.5
    assert rows[grids[1].id] == 3.5


def test_grouped_by_rejects_transitive_request(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """The current worker only supports direct parent grouping; if
    a kernel author asks for transitive (e.g. sample_point grouped
    by region instead of grid_cell), the worker must fail loudly,
    not silently fall back to no-op or wrong-grain grouping.
    """
    backend, project_id, snap_id = project_backend
    _, _, _, _, _, _ = _seed_minimal_project(backend)
    backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )

    indicator_registry.clear()

    @indicator(
        slug="m10test_sp_metric",
        name="sp metric",
        computation_kind="direct",
        result_grain="sample_point",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="metric",
                feature_type_slug="sample_point",
            ),
        },
    )
    def sp_metric(ctx: Any, inputs: dict, params: Any) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(feature_id=obs.feature_id, value=0.0)

    @indicator(
        slug="m10test_bad_transitive",
        name="bad transitive",
        computation_kind="composite",
        result_grain="region",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={
            "vals": IndicatorResultInput(
                dependency_indicator_slug="m10test_sp_metric",
                grouped_by="region",  # sample_point's parent is grid_cell, not region
            ),
        },
    )
    def bad_transitive(
        ctx: Any, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for parent_id, _rows in inputs["vals"].items():
            yield IndicatorResultRow(feature_id=parent_id, value=0.0)

    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )
    worker.run_indicator("m10test_sp_metric")

    from ghsci.indicators.worker import IndicatorWorkerError

    with pytest.raises(IndicatorWorkerError, match="not the direct parent"):
        worker.run_indicator("m10test_bad_transitive")


# ---- F9: scenario-path aggregation (Family 4/5 must not crash) -----------


def _register_scenario_aggregators() -> tuple[Any, Any, Any]:
    """Family-4 (mean) + Family-5 (weighted_mean) style aggregators whose
    kernels expect the worker to deliver ``dict[parent, scalar]`` — the
    modern catalog shape (see grid_aggregations / city_aggregations). Before
    the scenario-path fix the worker delivered ``dict[parent, list[row]]``
    under a scenario (the SQL pushdown was gated on ``scenario_id is None``)
    and these ``float(val)`` calls raised ``TypeError`` for every scenario
    apply."""
    indicator_registry.clear()

    @indicator(
        slug="m10test_sp_metric",
        name="sample point metric",
        computation_kind="direct",
        result_grain="sample_point",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="metric",
                feature_type_slug="sample_point",
            ),
        },
    )
    def sp_metric(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id,
                value=float(obs.value_numeric or 0.0),
            )

    @indicator(
        slug="m10test_grid_mean",
        name="grid mean (scalar kernel)",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="mean",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "vals": IndicatorResultInput(
                dependency_indicator_slug="m10test_sp_metric",
                grouped_by="grid_cell",
                aggregation="mean",
            ),
        },
    )
    def grid_mean(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        # Mirrors aggregated_mean_passthrough: REQUIRES dict[parent, scalar].
        for parent_id, val in inputs["vals"].items():
            yield IndicatorResultRow(feature_id=parent_id, value=float(val))

    @indicator(
        slug="m10test_grid_wmean",
        name="grid population-weighted mean (scalar kernel)",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="mean",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="weighted_mean",
        inputs={
            "vals": IndicatorResultInput(
                dependency_indicator_slug="m10test_sp_metric",
                grouped_by="grid_cell",
                aggregation="weighted_mean",
                weight_input="w",
            ),
            "w": ObservationInput(
                attribute_key="weight",
                feature_type_slug="sample_point",
            ),
        },
    )
    def grid_wmean(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        # Mirrors _city_weighted_mean_kernel: REQUIRES dict[parent, scalar].
        for parent_id, val in inputs["vals"].items():
            yield IndicatorResultRow(feature_id=parent_id, value=float(val))

    return sp_metric, grid_mean, grid_wmean


def test_family4_5_aggregation_runs_under_scenario(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, project_id, snap_id = project_backend
    _, _, grids, sps, src_id, run_id = _seed_minimal_project(backend)
    # metric: grid0 sps[0,1]=4,6 (mean 5); grid1 sps[2,3]=10,20 (mean 15).
    # weight: grid0 sps[0,1]=1,3; grid1 sps[2,3]=2,2.
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=v,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i, v in enumerate([4.0, 6.0, 10.0, 20.0])
        ]
        + [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="weight",
                value_type="numeric",
                value_numeric=w,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i, w in enumerate([1.0, 3.0, 2.0, 2.0])
        ]
    )

    _register_scenario_aggregators()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    scenario_id = backend.scenario.create_scenario(
        project_id=project_id,
        name="baseline-overlay-empty",
        config_snapshot_id=snap_id,
    )
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )
    # Everything under the (empty-overlay) scenario: exercises the
    # scenario_id is not None aggregation path.
    worker.run_indicator("m10test_sp_metric", scenario_id=scenario_id)

    rs_mean = worker.run_indicator("m10test_grid_mean", scenario_id=scenario_id)
    mean_rows = {
        r.feature_id: r.value_numeric
        for r in backend.indicator_result.list_results(rs_mean.id)
    }
    assert mean_rows[grids[0].id] == 5.0
    assert mean_rows[grids[1].id] == 15.0

    rs_w = worker.run_indicator("m10test_grid_wmean", scenario_id=scenario_id)
    w_rows = {
        r.feature_id: r.value_numeric
        for r in backend.indicator_result.list_results(rs_w.id)
    }
    # grid0: (4*1 + 6*3) / (1+3) = 5.5 ; grid1: (10*2 + 20*2) / (2+2) = 15.0
    assert w_rows[grids[0].id] == 5.5
    assert w_rows[grids[1].id] == 15.0


# ---- 5. cache invalidation: code identity (P0a) + weight lineage (P0b) ----


def test_indicator_code_version_is_stable_and_hex() -> None:
    """P0a: the per-slug code-identity term is a stable 64-char hex digest.

    Both levels are cached, so within one process it is constant — which is
    what preserves the "same code + same inputs ⇒ same fingerprint ⇒ reuse"
    contract during a normal run (only a code edit changes it)."""
    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.indicators import indicator_registry as _reg

    spec = _reg.get_spec("population_per_sqkm")
    v1 = _input_fingerprint.indicator_code_version(spec)
    v2 = _input_fingerprint.indicator_code_version(spec)
    assert v1 == v2
    assert len(v1) == 64
    assert all(c in "0123456789abcdef" for c in v1)


def test_code_version_is_per_defining_module() -> None:
    """Two-level granularity: slugs defined in the SAME family module share a
    code version; slugs defined in DIFFERENT family modules differ — so editing
    ``city_profile.py`` cannot bust the accessibility producers' cache (T2)."""
    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.indicators import indicator_registry as _reg

    dist_a = _reg.get_spec("sp_distance_fresh_food_market_m")
    dist_b = _reg.get_spec("sp_distance_convenience_m")
    pop = _reg.get_spec("population_per_sqkm")
    assert (
        dist_a.implementation_ref.split(":")[0]
        == (dist_b.implementation_ref.split(":")[0])
    )
    assert _input_fingerprint.indicator_code_version(
        dist_a
    ) == _input_fingerprint.indicator_code_version(dist_b)
    assert _input_fingerprint.indicator_code_version(
        dist_a
    ) != _input_fingerprint.indicator_code_version(pop)


def test_shared_core_covers_engine_helpers_and_spatial() -> None:
    """The shared level of the code hash covers the engine modules, the
    underscore builtin helpers (formula library / factory / rollup table), and
    the whole ``ghsci.spatial`` package (graph I/O + reprojection the
    accessibility kernels import) — editing any of those busts every slug."""
    shared = _input_fingerprint._shared_core_files()  # noqa: SLF001
    names = {p.name for p in shared}
    # Engine
    assert {"worker.py", "_input_resolver.py", "_input_fingerprint.py"} <= names
    # Shared builtin helpers (underscore convention)
    assert {"_kernels.py", "_factory.py", "_rollups.py"} <= names
    # Spatial core
    assert {"network_io.py", "geo.py"} <= names
    # Family modules are per-slug, NOT shared — the T2 granularity win.
    # (By path: ``ghsci/settings/accessibility.py`` is shared, and is not it.)
    builtins = Path(_input_fingerprint.__file__).resolve().parent / "builtins"
    assert builtins / "city_profile.py" not in shared
    assert builtins / "accessibility.py" not in shared


def test_shared_core_covers_what_the_kernels_import_from_outside() -> None:
    """An edit to a module the indicator code imports from outside its own
    package (geodesic areas, network profiles) or to the storage adapters it
    reads its inputs through must re-key every slug, or a re-run reuses a
    result the new code would compute differently. Modules the kernels never
    reach (API routes, the control plane) must not."""
    src = Path(_input_fingerprint.__file__).resolve().parents[2]
    shared = {
        p.relative_to(src).as_posix()
        for p in _input_fingerprint._shared_core_files()  # noqa: SLF001
    }
    assert {
        "ghsci/roi/_geometry.py",
        "ghsci/loaders/builtins/network_profiles.py",
        "ghsci/storage/duckdb/feature_relationship.py",
        "ghsci_server/storage_postgres/observation.py",
    } <= shared
    assert not any(
        p.startswith(("ghsci/api/", "ghsci/storage/sqlite/")) for p in shared
    )


def test_library_versions_move_code_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """A numeric or geometry library upgrade can move results in the last
    bits, so it must not reuse results computed before it."""
    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.indicators import indicator_registry as _reg

    spec = _reg.get_spec("population_per_sqkm")
    before = _input_fingerprint.indicator_code_version(spec)
    _input_fingerprint._shared_core_hash.cache_clear()  # noqa: SLF001
    monkeypatch.setattr(_code_identity, "library_versions", lambda: "numpy=999")
    try:
        assert _input_fingerprint.indicator_code_version(spec) != before
    finally:
        _input_fingerprint._shared_core_hash.cache_clear()  # noqa: SLF001


def test_kernel_error_not_masked_by_failed_completion(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the kernel raises AND marking the result_set failed also raises,
    the kernel's exception must propagate (the task row records the root
    cause) — not the cleanup failure."""
    backend, project_id, snap_id = project_backend
    indicator_registry.clear()

    @indicator(
        slug="m10test_boom",
        name="kernel that raises",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="population_total", feature_type_slug="grid_cell"
            )
        },
    )
    def _boom(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        raise RuntimeError("kernel boom")

    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    def _cleanup_raises(*args: Any, **kwargs: Any) -> Any:
        raise OSError("db exploded during cleanup")

    monkeypatch.setattr(
        backend.indicator_result, "complete_result_set", _cleanup_raises
    )
    with pytest.raises(RuntimeError, match="kernel boom"):
        worker.run_indicator("m10test_boom")


# ---- unavailable_upstreams (run-scoped consistency invariant) -----------


def test_unavailable_optional_upstream_resolves_to_empty_fallback(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """An OPTIONAL dependency named in ``unavailable_upstreams`` (disabled, or
    failed earlier in the run) resolves to the same empty fallback container as
    a never-ran one — its frozen prior result_set is never served — and the
    fingerprint differs from the healthy run so the cache flips correctly on
    disable/re-enable."""
    backend, project_id, snap_id = project_backend
    _, _, grids, _, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[i].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=float(10 * (i + 1)),
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i in range(2)
        ]
    )

    _register_test_indicators()

    @indicator(
        slug="m10test_opt_consumer",
        name="consumer with an optional upstream",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "up": IndicatorResultInput(
                dependency_indicator_slug="m10test_upstream",
                required=False,
            ),
        },
    )
    def _opt_consumer(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for r in inputs["up"]:
            yield IndicatorResultRow(
                feature_id=r.feature_id, value=float(r.value_numeric)
            )

    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    up_rs = worker.run_indicator("m10test_upstream")
    assert up_rs.status == "succeeded"

    # Healthy control: the prior upstream result_set IS consumed.
    healthy = worker.run_indicator("m10test_opt_consumer")
    assert healthy.status == "succeeded"
    assert len(backend.indicator_result.list_results(healthy.id)) == 2

    # Unavailable upstream → empty fallback, never the frozen result_set;
    # distinct fingerprint → a NEW result_set, not a cache hit on ``healthy``.
    degraded = worker.run_indicator(
        "m10test_opt_consumer",
        unavailable_upstreams={"m10test_upstream"},
    )
    assert degraded.status == "succeeded"
    assert degraded.id != healthy.id
    assert degraded.input_fingerprint != healthy.input_fingerprint
    assert backend.indicator_result.list_results(degraded.id) == []


def test_unavailable_required_upstream_raises_instead_of_serving_stale(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """A REQUIRED dependency named in ``unavailable_upstreams`` raises loud —
    even when a prior succeeded result_set exists — instead of silently mixing
    a live consumer with dead upstream data (the planner/skip-cascade should
    have prevented scheduling; direct calls must not bypass the guard)."""
    backend, project_id, snap_id = project_backend
    _, _, grids, _, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=10.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
        ]
    )
    _register_test_indicators()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )
    up_rs = worker.run_indicator("m10test_upstream")
    assert up_rs.status == "succeeded"

    from ghsci.indicators.worker import IndicatorWorkerError

    with pytest.raises(IndicatorWorkerError, match="unavailable this run"):
        worker.run_indicator(
            "m10test_composite",
            unavailable_upstreams={"m10test_upstream"},
        )


def test_worker_recomputes_when_indicator_code_version_changes(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0a regression: a change to indicator code (a kernel or shared-helper
    edit) must bust the cache even when the inputs and the manual ``version``
    label are unchanged.

    Before the fix the fingerprint had no code term, so an edited kernel re-run
    on the same ingested data silently reused the prior (now stale) result_set.
    """
    backend, project_id, snap_id = project_backend
    _, _, _, sps, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=float(i + 1),
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i in range(4)
        ]
    )
    _register_grouped_aggregate_indicator()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    rs1 = worker.run_indicator("m10test_sp_metric_fast")
    # Same code + same inputs → reuse (memoization still works; not over-busted).
    rs1_again = worker.run_indicator("m10test_sp_metric_fast")
    assert rs1_again.id == rs1.id

    # Simulate an indicator-code edit: the code-identity term changes.
    monkeypatch.setattr(
        _input_fingerprint,
        "indicator_code_version",
        lambda spec: "deadbeef" * 8,
    )
    rs2 = worker.run_indicator("m10test_sp_metric_fast")
    assert rs2.id != rs1.id
    assert rs2.input_fingerprint != rs1.input_fingerprint


def test_weighted_mean_fingerprint_changes_when_weights_change(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """P0b regression (HIGH): the weighted-mean SQL pushdown reads the *current*
    weight observations at compute time, so their lineage must be folded into the
    fingerprint.

    Before the fix, re-ingesting the weights (population) while the upstream
    result_set and the containment relationships stayed unchanged silently reused
    the old weighted result — corrupting the Family-5 population-weighted city
    KPIs (``pop_walkability``, ``pop_daily_living``, ``pop_pct_access_*``). The
    symmetric twin of ``..._fingerprint_changes_when_relationships_change``.
    """
    backend, project_id, snap_id = project_backend
    _, _, grids, sps, src_id, run_id = _seed_minimal_project(backend)
    # metric: grid0 sps[0,1]=4,6 ; grid1 sps[2,3]=10,20
    # weight (v1): grid0 sps[0,1]=1,3 ; grid1 sps[2,3]=2,2
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=v,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i, v in enumerate([4.0, 6.0, 10.0, 20.0])
        ]
        + [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="weight",
                value_type="numeric",
                value_numeric=w,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i, w in enumerate([1.0, 3.0, 2.0, 2.0])
        ]
    )
    _register_scenario_aggregators()
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    worker.run_indicator("m10test_sp_metric")
    rs1 = worker.run_indicator("m10test_grid_wmean")
    # Unchanged weights → reuse (memoization control).
    rs1_again = worker.run_indicator("m10test_grid_wmean")
    assert rs1_again.id == rs1.id
    v1 = {
        r.feature_id: r.value_numeric
        for r in backend.indicator_result.list_results(rs1.id)
    }
    assert v1[grids[0].id] == 5.5  # (4*1 + 6*3) / (1+3)

    # Re-ingest ONLY the weights (new values, new ingestion run); leave the
    # upstream m10test_sp_metric result_set + containment untouched.
    new_run = IngestionRunId(uuid4())
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="weight",
                value_type="numeric",
                value_numeric=w,
                source_id=src_id,
                ingestion_run_id=new_run,
                valid_from=_now(),
            )
            for i, w in enumerate([3.0, 1.0, 2.0, 2.0])
        ]
    )

    rs2 = worker.run_indicator("m10test_grid_wmean")
    assert rs2.id != rs1.id
    assert rs2.input_fingerprint != rs1.input_fingerprint
    v2 = {
        r.feature_id: r.value_numeric
        for r in backend.indicator_result.list_results(rs2.id)
    }
    # Recomputed with the new weights: (4*3 + 6*1) / (3+1) = 4.5 (was 5.5).
    assert v2[grids[0].id] == 4.5


def test_methodology_stamps_only_non_default_versions(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """legacy_v0 result sets stay byte-identical to the pre-versioning era
    (no key, unchanged fingerprints, reuse intact); v1 mints NEW result sets
    with the version in parameters_json; kernels see the resolved policy."""
    backend, project_id, snap_id = project_backend
    _, _, grids, _, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grids[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=10.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            ),
        ]
    )
    _register_test_indicators()
    seen_policies: list[Any] = []

    @indicator(
        slug="m10test_policy_probe",
        name="probe",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="population_total", feature_type_slug="grid_cell"
            ),
        },
    )
    def probe(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        seen_policies.append(ctx.methodology)
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id, value=float(obs.value_numeric or 0.0)
            )

    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    rs_v0 = worker.run_indicator("m10test_policy_probe")
    assert "methodology" not in (rs_v0.parameters_json or {})
    assert seen_policies[-1].version == "legacy_v0"

    # Same default run: reused, no new result set.
    assert worker.run_indicator("m10test_policy_probe").id == rs_v0.id

    rs_v1 = worker.run_indicator("m10test_policy_probe", methodology="v1")
    assert rs_v1.id != rs_v0.id
    assert (rs_v1.parameters_json or {})["methodology"] == "v1"
    assert rs_v1.input_fingerprint != rs_v0.input_fingerprint
    assert seen_policies[-1].version == "v1"
    assert seen_policies[-1].connector_charging is True

    # v0 rerun after v1 still lands on the original v0 result set.
    assert worker.run_indicator("m10test_policy_probe").id == rs_v0.id
