"""Tier-3 contract for ``IndicatorResultRepository.aggregate_by_parent``.

Runs against the DuckDB backend — the single v1 persistence
implementation. The method is the Slice-2 SQL-pushdown that replaces the
worker's row-materialisation grouping path for Family 4 / Family 2-gc
indicators.

Profile evidence (see ``reports/profiles/local_nh_population_density.md``):
the materialisation path costs ~960ms on Las-Palmas-scale data —
80%+ on UUID + Pydantic + JSON for every row, even though the
kernel math is < 2%. This contract pins the math correctness of the
SQL-pushdown that lets us benchmark before/after via ``make test-perf``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.observation import ValueType  # noqa: F401
from tests._support.backends import open_backend, open_project

_NOW = datetime.now(UTC)
# WKB(1 1) — a simple POINT(0 0); good enough for relationship contracts.
_POINT_WKB = "010100000000000000000000000000000000000000"
# WKB POLYGON((0 0, 1 0, 1 1, 0 1, 0 0)) — for parents
_BOX_WKB = (
    "01030000000100000005000000"
    "00000000000000000000000000000000"
    "000000000000F03F0000000000000000"
    "000000000000F03F000000000000F03F"
    "0000000000000000000000000000F03F"
    "00000000000000000000000000000000"
)


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _sync_upstream_indicator(pb: Any) -> None:
    """DuckDB enforces FK on result_set.indicator_slug → indicator
    definition; seed the catalog with the synthetic slug used by the
    tests so open_result_set doesn't trip the FK."""
    from ghsci.storage.interfaces.indicator_catalog import (
        CatalogManifest,
        IndicatorDefinitionRow,
    )

    pb.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug="upstream_for_agg",
                    name="Upstream for agg-by-parent contract",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="tests.contract.fake:upstream_for_agg",
                    result_grain="sample_point",
                    value_type="numeric",
                    synced_at=_NOW,
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash="agg_bp_contract",
        )
    )


def _seed_containment(
    pb: Any,
    child_attributes: list[dict[str, Any]] | None = None,
    *,
    children_per_parent: int = 2,
    reverse: bool = False,
) -> tuple[Any, list[Any], list[Any]]:
    """Build (result_set, [grid_cells], [sample_points]): two grid cells, each
    over ``children_per_parent`` consecutive sample points.

    Child ids ascend; ``reverse`` writes the children and their edges in
    descending id order instead — the same data, stored the other way round.
    ``child_attributes`` seeds each child's ``attributes_json`` — that is where a
    coverage multiplier such as ``analysis_region_overlap_fraction`` lives."""
    _sync_upstream_indicator(pb)
    parent_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    child_ft = pb.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
        parent_type_slug="grid_cell",
    )
    src = pb.source_catalog.register_or_get_source(
        slot_name="bench",
        provider="synthetic",
        storage_type="vector",
        integration_role="custom",
        loader="bench",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "synth",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    run = pb.ingestion_run.start_ingestion_run(
        source_id=src.id,
        orchestrator="bench",
        phase_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"agg_bp_{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    parents = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=parent_ft.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref=f"g_{i}",
                valid_from=_NOW,
            )
            for i in range(2)
        ]
    )
    n_children = 2 * children_per_parent
    child_ids = sorted(FeatureId(uuid4()) for _ in range(n_children))
    order = range(n_children)[::-1] if reverse else range(n_children)
    pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                id=child_ids[i],
                feature_type_id=child_ft.id,
                type_slug="sample_point",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_POINT_WKB,
                source_record_ref=f"sp_{i}",
                attributes_json=(
                    {} if child_attributes is None else child_attributes[i]
                ),
                valid_from=_NOW,
            )
            for i in order
        ]
    )
    # The first children_per_parent children → parent 0, the rest → parent 1
    pb.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=parents[i // children_per_parent].id,
                child_feature_id=child_ids[i],
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run.id,
                valid_from=_NOW,
            )
            for i in order
        ]
    )
    rs = pb.indicator_result.open_result_set(
        indicator_slug="upstream_for_agg",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="v1",
    )
    return rs, parents, child_ids


def _result_rows(
    rs_id: Any, feature_ids: list[Any], values: list[float | None]
) -> list[IndicatorResultRow]:
    return [
        IndicatorResultRow(
            result_set_id=rs_id,
            feature_id=fid,
            value_type="numeric",
            value_numeric=v,
            quality_flag="ok" if v is not None else "null",
            computed_at=_NOW,
        )
        for fid, v in zip(feature_ids, values, strict=True)
    ]


def _seed_weight_observations(
    pb: Any, child_ids: list[Any], weights: list[float | None]
) -> None:
    from ghsci.storage.interfaces.observation import ObservationWrite

    obs_src = pb.source_catalog.register_or_get_source(
        slot_name=f"weights_{uuid4()}",
        provider="synthetic",
        storage_type="vector",
        integration_role="custom",
        loader="weights",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "w",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    obs_run = pb.ingestion_run.start_ingestion_run(
        source_id=obs_src.id,
        orchestrator="bench",
        phase_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"weights_{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    pb.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=fid,
                source_id=obs_src.id,
                ingestion_run_id=obs_run.id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=w,
                unit="people",
                quality_flag="ok" if w is not None else "null",
                valid_from=_NOW,
            )
            for fid, w in zip(child_ids, weights, strict=True)
        ]
    )


@pytest.mark.contract
def test_aggregate_by_parent_mean(project_backend: Any) -> None:
    """Per-parent arithmetic mean across child rows. p0 = mean(0.2, 0.4),
    p1 = mean(0.6, 0.8)."""
    pb = project_backend
    rs, parents, child_ids = _seed_containment(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )

    result = pb.indicator_result.aggregate_by_parent(
        rs.id, parent_type_slug="grid_cell", agg="mean"
    )
    assert {
        str(p.id): pytest.approx(v) for p, v in zip(parents, [0.3, 0.7], strict=False)
    } == {str(k): pytest.approx(v) for k, v in result.items()}


@pytest.mark.contract
def test_aggregate_by_parent_skips_null_values(project_backend: Any) -> None:
    """Null/NaN children are skipped; mean computed over the remainder."""
    pb = project_backend
    rs, parents, child_ids = _seed_containment(pb)
    # parent 0: one None one value; parent 1: both values
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [None, 0.5, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )

    result = pb.indicator_result.aggregate_by_parent(
        rs.id, parent_type_slug="grid_cell", agg="mean"
    )
    assert result[parents[0].id] == pytest.approx(0.5)
    assert result[parents[1].id] == pytest.approx(0.7)


@pytest.mark.contract
def test_aggregate_by_parent_skips_nonfinite_values(project_backend: Any) -> None:
    """SQL pushdown must mirror grouped_mean: NaN/Inf values are skipped."""
    pb = project_backend
    rs, parents, child_ids = _seed_containment(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [float("nan"), 0.5, float("inf"), 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )

    result = pb.indicator_result.aggregate_by_parent(
        rs.id, parent_type_slug="grid_cell", agg="mean"
    )
    assert result[parents[0].id] == pytest.approx(0.5)
    assert result[parents[1].id] == pytest.approx(0.8)


@pytest.mark.contract
def test_rollups_do_not_depend_on_storage_order(
    backend_kind: str, tmp_path: Path
) -> None:
    """Two runs on identical inputs give bitwise-identical rollups.

    Both projects hold the same data — child ids in the same relative order, the
    same values — but the second stores every row the other way round, as a run
    with different write timing does. A sum taken in storage order differs in its
    last bit between them: (0.1 + 0.2) + 0.3 is not (0.3 + 0.2) + 0.1."""
    values = [0.1, 0.2, 0.3, 0.3, 0.2, 0.1]
    runs = []
    with open_backend(backend_kind, tmp_path) as backend:
        for reverse in (False, True):
            pb = open_project(backend).backend
            rs, parents, children = _seed_containment(
                pb, children_per_parent=3, reverse=reverse
            )
            rows = _result_rows(rs.id, children, values)
            pb.indicator_result.write_indicator_results(
                rs.id, rows[::-1] if reverse else rows
            )
            pb.indicator_result.complete_result_set(
                rs.id, status="succeeded", completed_at=_NOW
            )
            _seed_weight_observations(
                pb, children[::-1] if reverse else children, [1.0] * len(children)
            )
            mean = pb.indicator_result.aggregate_by_parent(
                rs.id, parent_type_slug="grid_cell"
            )
            weighted = pb.indicator_result.aggregate_weighted_by_parent(
                rs.id,
                parent_type_slug="grid_cell",
                weight_attribute_key="population_total",
                weight_feature_type_slug="sample_point",
            )
            runs.append([(mean[p.id].hex(), weighted[p.id].hex()) for p in parents])
    assert runs[0] == runs[1]


@pytest.mark.contract
def test_aggregate_by_parent_unknown_result_set(project_backend: Any) -> None:
    pb = project_backend
    with pytest.raises(NotFoundError):
        pb.indicator_result.aggregate_by_parent(uuid4(), parent_type_slug="grid_cell")


@pytest.mark.contract
def test_aggregate_by_parent_rejects_unimplemented_agg(project_backend: Any) -> None:
    pb = project_backend
    rs, _, _ = _seed_containment(pb)
    with pytest.raises(PreconditionFailedError, match="mean"):
        pb.indicator_result.aggregate_by_parent(
            rs.id,
            parent_type_slug="grid_cell",
            agg="sum",  # type: ignore[arg-type]
        )


@pytest.mark.contract
def test_aggregate_by_parent_rejects_scenario(project_backend: Any) -> None:
    """v1 scope: scenario_id != None falls back to the row-materialisation
    path in the worker; the pushdown is baseline-only."""
    pb = project_backend
    rs, _, _ = _seed_containment(pb)
    with pytest.raises(PreconditionFailedError, match="scenario"):
        pb.indicator_result.aggregate_by_parent(
            rs.id,
            parent_type_slug="grid_cell",
            scenario_id=uuid4(),  # type: ignore[arg-type]
        )


@pytest.mark.contract
def test_aggregate_weighted_by_parent_mean(project_backend: Any) -> None:
    """Pattern F: per-parent population-weighted mean —
    p0 = (0.2*100 + 0.4*300) / 400 = 0.35,
    p1 = (0.6*100 + 0.8*100) / 200 = 0.7."""
    pb = project_backend
    rs, parents, child_ids = _seed_containment(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )

    _seed_weight_observations(pb, child_ids, [100.0, 300.0, 100.0, 100.0])
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        result = pb.indicator_result.aggregate_weighted_by_parent(
            rs.id,
            parent_type_slug="grid_cell",
            weight_attribute_key="population_total",
            weight_feature_type_slug="sample_point",
        )
    # One existence guard plus one fused validate-and-aggregate statement — on
    # Postgres preceded by the two SET LOCAL planner pins its sibling
    # aggregate_by_parent makes. Any other count means the city-scale
    # participating join was duplicated.
    is_postgres = "storage_postgres" in type(project_backend).__module__
    expected_statements = 4 if is_postgres else 2
    assert recorder.snapshot().db_statement_count == expected_statements
    assert result[parents[0].id] == pytest.approx((0.2 * 100 + 0.4 * 300) / 400)
    assert result[parents[1].id] == pytest.approx((0.6 * 100 + 0.8 * 100) / 200)


@pytest.mark.contract
def test_aggregate_weighted_by_parent_mean_of_100s_is_stored_as_100(
    project_backend: Any,
) -> None:
    """ADR 0021 decision 6: the SQL rollup returns a raw float (it knows no bound);
    the result writer is the single place that snaps it onto ``valid_max`` and
    stores it ``ok``. Every cell is 100, so the mean is 100 up to rounding."""
    from ghsci.indicators._result_writer import to_persisted_rows
    from ghsci.indicators.decorator import IndicatorSpec
    from ghsci.indicators.idl import FeatureInput
    from ghsci.indicators.idl import IndicatorResultRow as KernelRow

    pb = project_backend
    rs, parents, child_ids = _seed_containment(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [100.0, 100.0, 100.0, 100.0])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [0.1, 0.7, 0.3, 0.3])
    result = pb.indicator_result.aggregate_weighted_by_parent(
        rs.id,
        parent_type_slug="grid_cell",
        weight_attribute_key="population_total",
        weight_feature_type_slug="sample_point",
    )
    spec = IndicatorSpec(
        slug="test_pct",
        name="test",
        computation_kind="direct",
        implementation_ref="tests:test",
        result_grain="grid_cell",
        value_type="numeric",
        valid_min=0.0,
        valid_max=100.0,
        inputs={"features": FeatureInput(feature_type_slug="grid_cell")},
    )
    rows = to_persisted_rows(
        spec,
        rs.id,
        [KernelRow(feature_id=fid, value=v) for fid, v in result.items()],
    )
    assert len(rows) == 2
    assert [r.value_numeric for r in rows] == [100.0, 100.0]
    assert [r.quality_flag for r in rows] == ["ok", "ok"]


@pytest.mark.contract
def test_aggregate_weighted_by_parent_rejects_invalid_weights(
    project_backend: Any,
) -> None:
    pb = project_backend
    rs, _, child_ids = _seed_containment(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [100.0, -1.0, 100.0, 100.0])

    with pytest.raises(PreconditionFailedError, match="negative population weight"):
        pb.indicator_result.aggregate_weighted_by_parent(
            rs.id,
            parent_type_slug="grid_cell",
            weight_attribute_key="population_total",
            weight_feature_type_slug="sample_point",
        )


@pytest.mark.contract
def test_aggregate_weighted_by_parent_rejects_nonfinite_weights(
    project_backend: Any,
) -> None:
    pb = project_backend
    rs, _, child_ids = _seed_containment(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [100.0, float("inf"), 100.0, 100.0])

    with pytest.raises(PreconditionFailedError, match="non-finite population weight"):
        pb.indicator_result.aggregate_weighted_by_parent(
            rs.id,
            parent_type_slug="grid_cell",
            weight_attribute_key="population_total",
            weight_feature_type_slug="sample_point",
        )


@pytest.mark.contract
def test_aggregate_weighted_by_parent_omits_zero_weight_groups(
    project_backend: Any,
) -> None:
    pb = project_backend
    rs, parents, child_ids = _seed_containment(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [0.0, 0.0, 100.0, 100.0])

    result = pb.indicator_result.aggregate_weighted_by_parent(
        rs.id,
        parent_type_slug="grid_cell",
        weight_attribute_key="population_total",
        weight_feature_type_slug="sample_point",
    )
    assert parents[0].id not in result
    assert result[parents[1].id] == pytest.approx(0.7)


# ---- coverage multiplier: boundary weighting in the pushdown ---------

_OVERLAP = "analysis_region_overlap_fraction"


@pytest.mark.contract
def test_aggregate_weighted_by_parent_applies_coverage_multiplier(
    project_backend: Any,
) -> None:
    """SUM(v·w·m) / SUM(w·m) — a boundary child brings only its share of the weight.

    Parent 0's children both carry 100 people, but child 1 is only 25 % inside the
    analysis region. Effective weights are 100 and 25, so the mean leans on child 0:
    (0.2·100 + 0.4·25) / 125 = 0.24. Without the multiplier it would be the flat 0.3.
    """
    pb = project_backend
    rs, parents, child_ids = _seed_containment(
        pb,
        child_attributes=[
            {_OVERLAP: 1.0},
            {_OVERLAP: 0.25},
            {_OVERLAP: 1.0},
            {_OVERLAP: 1.0},
        ],
    )
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [100.0, 100.0, 100.0, 100.0])

    out = pb.indicator_result.aggregate_weighted_by_parent(
        rs.id,
        parent_type_slug="grid_cell",
        weight_attribute_key="population_total",
        weight_feature_type_slug="sample_point",
        weight_multiplier_feature_attribute=_OVERLAP,
    )
    assert out[parents[0].id] == pytest.approx((0.2 * 100 + 0.4 * 25) / 125)
    assert out[parents[0].id] == pytest.approx(0.24)
    # Parent 1's children are both fully inside → unchanged plain weighted mean.
    assert out[parents[1].id] == pytest.approx(0.7)


@pytest.mark.contract
def test_aggregate_weighted_by_parent_raises_on_missing_population(
    project_backend: Any,
) -> None:
    """A participating child with NO population observation must raise.

    The old INNER JOIN could not even see this case — it silently dropped the child,
    taking its indicator value out of the numerator and its people out of the
    denominator, and quietly shrinking the city. Detecting an absent row at all is why
    the query needs an outer join.
    """
    pb = project_backend
    rs, _, child_ids = _seed_containment(pb, child_attributes=[{_OVERLAP: 1.0}] * 4)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    # Only three of the four children get a population observation.
    _seed_weight_observations(pb, child_ids[:3], [100.0, 100.0, 100.0])

    with pytest.raises(PreconditionFailedError, match="no population observation"):
        pb.indicator_result.aggregate_weighted_by_parent(
            rs.id,
            parent_type_slug="grid_cell",
            weight_attribute_key="population_total",
            weight_feature_type_slug="sample_point",
            weight_multiplier_feature_attribute=_OVERLAP,
        )


@pytest.mark.contract
def test_aggregate_weighted_by_parent_raises_on_missing_multiplier(
    project_backend: Any,
) -> None:
    """A declared multiplier that is absent on a participating child raises — it is
    not an implicit 1.0. Guessing full coverage would over-count exactly the boundary
    cells the multiplier exists to apportion."""
    pb = project_backend
    rs, _, child_ids = _seed_containment(
        pb,
        child_attributes=[{_OVERLAP: 1.0}, {}, {_OVERLAP: 1.0}, {_OVERLAP: 1.0}],
    )
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [100.0, 100.0, 100.0, 100.0])

    with pytest.raises(PreconditionFailedError, match="no usable"):
        pb.indicator_result.aggregate_weighted_by_parent(
            rs.id,
            parent_type_slug="grid_cell",
            weight_attribute_key="population_total",
            weight_feature_type_slug="sample_point",
            weight_multiplier_feature_attribute=_OVERLAP,
        )


@pytest.mark.contract
def test_child_with_null_value_is_excluded_from_numerator_and_denominator(
    project_backend: Any,
) -> None:
    """A child with population but no indicator value is not evidence of anything: it
    must neither pull the mean nor pad its denominator.

    Child 1 has 900 people and a NULL value. If it leaked into the denominator the
    mean would collapse toward zero; the correct answer ignores it entirely."""
    pb = project_backend
    rs, parents, child_ids = _seed_containment(
        pb, child_attributes=[{_OVERLAP: 1.0}] * 4
    )
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, None, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [100.0, 900.0, 100.0, 100.0])

    out = pb.indicator_result.aggregate_weighted_by_parent(
        rs.id,
        parent_type_slug="grid_cell",
        weight_attribute_key="population_total",
        weight_feature_type_slug="sample_point",
        weight_multiplier_feature_attribute=_OVERLAP,
    )
    # Only child 0 counts for parent 0: 0.2·100 / 100 = 0.2 (NOT 0.2·100/1000 = 0.02).
    assert out[parents[0].id] == pytest.approx(0.2)


@pytest.mark.contract
def test_baseline_sql_and_scenario_python_agree_exactly(project_backend: Any) -> None:
    """The DuckDB pushdown and the Python scenario path must be the same arithmetic.

    They are two implementations of one definition (``ghsci.indicators._weights``), and
    a silent disagreement between a baseline city number and its scenario counterpart
    would be extremely expensive to notice. So: same data, same answer."""
    from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean

    pb = project_backend
    overlaps = [1.0, 0.25, 0.6, 1.0]
    values = [0.2, 0.4, 0.6, 0.8]
    weights = [100.0, 100.0, 250.0, 50.0]
    rs, parents, child_ids = _seed_containment(
        pb, child_attributes=[{_OVERLAP: m} for m in overlaps]
    )
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, values)
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, weights)

    sql_out = pb.indicator_result.aggregate_weighted_by_parent(
        rs.id,
        parent_type_slug="grid_cell",
        weight_attribute_key="population_total",
        weight_feature_type_slug="sample_point",
        weight_multiplier_feature_attribute=_OVERLAP,
    )

    class _Row:
        def __init__(self, fid: Any, v: float | None) -> None:
            self.feature_id = fid
            self.value_numeric = v

    grouped_values = {
        parents[0].id: [_Row(child_ids[i], values[i]) for i in (0, 1)],
        parents[1].id: [_Row(child_ids[i], values[i]) for i in (2, 3)],
    }
    grouped_weights = {
        parents[0].id: [_Row(child_ids[i], weights[i]) for i in (0, 1)],
        parents[1].id: [_Row(child_ids[i], weights[i]) for i in (2, 3)],
    }
    multipliers: dict[Any, float | None] = {child_ids[i]: overlaps[i] for i in range(4)}
    python_out = {
        row.feature_id: row.value
        for row in grouped_population_weighted_mean(
            grouped_values, grouped_weights, multipliers
        )
    }

    assert set(sql_out) == set(python_out)
    for parent_id, sql_value in sql_out.items():
        assert sql_value == pytest.approx(python_out[parent_id], rel=1e-12)


# ---------------------------------------------------------------------------
# keep_null_weights: legacy GHSCI's denominator
# ---------------------------------------------------------------------------


def _seed_valued_and_valueless(
    pb: Any, values: list[float | None], weights: list[float | None]
) -> tuple[Any, list[Any], list[Any]]:
    rs, parents, child_ids = _seed_containment(
        pb, child_attributes=[{_OVERLAP: 1.0}] * 4
    )
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, values)
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, weights)
    return rs, parents, child_ids


def _weighted(pb: Any, rs: Any, **kwargs: Any) -> dict[Any, float]:
    return pb.indicator_result.aggregate_weighted_by_parent(
        rs.id,
        parent_type_slug="grid_cell",
        weight_attribute_key="population_total",
        weight_feature_type_slug="sample_point",
        **kwargs,
    )


@pytest.mark.contract
def test_a_valueless_child_counts_in_the_denominator_only_when_asked(
    project_backend: Any,
) -> None:
    """Legacy: ``(pop_est * value).sum() / pop_est.sum()``. Child 1 has 900 people and no
    value: left out (the default) the mean is 0.2·100/100 = 0.2; kept in the denominator,
    0.2·100/(100 + 900) = 0.02. The other parent has no valueless child and is the same."""
    pb = project_backend
    rs, parents, _ = _seed_valued_and_valueless(
        pb, [0.2, None, 0.6, 0.8], [100.0, 900.0, 100.0, 100.0]
    )
    left_out = _weighted(pb, rs)
    kept = _weighted(pb, rs, keep_null_weights=True)
    assert left_out[parents[0].id] == pytest.approx(0.2)
    assert kept[parents[0].id] == pytest.approx(0.02)
    assert left_out[parents[1].id] == kept[parents[1].id] == pytest.approx(0.7)


@pytest.mark.contract
def test_a_parent_whose_children_all_lack_a_value_has_no_row_either_way(
    project_backend: Any,
) -> None:
    """Legacy: an all-NaN column gives NaN, not zero."""
    pb = project_backend
    rs, parents, _ = _seed_valued_and_valueless(
        pb, [None, None, 0.6, 0.8], [100.0, 900.0, 100.0, 100.0]
    )
    for keep in (False, True):
        out = _weighted(pb, rs, keep_null_weights=keep)
        assert parents[0].id not in out
        assert out[parents[1].id] == pytest.approx(0.7)


@pytest.mark.contract
def test_a_valueless_child_with_no_population_raises_only_when_it_counts(
    project_backend: Any,
) -> None:
    """Kept in the denominator, a child is a participant like any other: its missing
    population is an error, not a zero."""
    pb = project_backend
    rs, _, child_ids = _seed_containment(pb, child_attributes=[{_OVERLAP: 1.0}] * 4)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, None, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(
        pb, [child_ids[0], child_ids[2], child_ids[3]], [100.0, 100.0, 100.0]
    )
    assert _weighted(pb, rs)  # the valueless child is nobody's business
    with pytest.raises(PreconditionFailedError, match="no population observation"):
        _weighted(pb, rs, keep_null_weights=True)


@pytest.mark.contract
def test_whole_weights_are_the_plain_sum_with_no_multiplier(
    project_backend: Any,
) -> None:
    """Legacy weighs a cell by all its people: no multiplier, whatever the cell's share."""
    pb = project_backend
    rs, parents, child_ids = _seed_containment(
        pb, child_attributes=[{_OVERLAP: m} for m in (1.0, 0.25, 0.6, 1.0)]
    )
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [100.0, 300.0, 250.0, 50.0])
    whole = _weighted(pb, rs)
    shared = _weighted(pb, rs, weight_multiplier_feature_attribute=_OVERLAP)
    assert whole[parents[0].id] == pytest.approx((0.2 * 100 + 0.4 * 300) / 400)
    assert shared[parents[0].id] == pytest.approx((0.2 * 100 + 0.4 * 75) / 175)


@pytest.mark.contract
def test_baseline_sql_and_scenario_python_agree_exactly_with_valueless_children(
    project_backend: Any,
) -> None:
    from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean

    pb = project_backend
    values: list[float | None] = [0.2, None, 0.6, float("nan")]
    weights = [100.0, 900.0, 250.0, 50.0]
    rs, parents, child_ids = _seed_valued_and_valueless(pb, values, weights)
    sql_out = _weighted(pb, rs, keep_null_weights=True)

    class _Row:
        def __init__(self, fid: Any, v: float | None) -> None:
            self.feature_id = fid
            self.value_numeric = v

    grouped_values = {
        parents[0].id: [_Row(child_ids[i], values[i]) for i in (0, 1)],
        parents[1].id: [_Row(child_ids[i], values[i]) for i in (2, 3)],
    }
    grouped_weights = {
        parents[0].id: [_Row(child_ids[i], weights[i]) for i in (0, 1)],
        parents[1].id: [_Row(child_ids[i], weights[i]) for i in (2, 3)],
    }
    python_out = {
        row.feature_id: row.value
        for row in grouped_population_weighted_mean(
            grouped_values, grouped_weights, None, keep_null_weights=True
        )
    }
    assert set(sql_out) == set(python_out) == {parents[0].id, parents[1].id}
    for parent_id, sql_value in sql_out.items():
        assert sql_value == pytest.approx(python_out[parent_id], rel=1e-12)
    assert sql_out[parents[0].id] == pytest.approx(0.02)
    assert sql_out[parents[1].id] == pytest.approx(0.6 * 250 / 300)
