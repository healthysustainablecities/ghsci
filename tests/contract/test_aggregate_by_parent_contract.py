"""Tier-3 contract for ``IndicatorResultRepository.aggregate_by_parent``.

Parameterised over MemoryBackend + DuckdbBackend so the SQL-pushdown
in DuckDB and the in-Python equivalent in Memory produce identical
results. The method is the Slice-2 SQL-pushdown that replaces the
worker's row-materialisation grouping path for Family 4 / Family 2-gc
indicators.

Profile evidence (see ``reports/profiles/local_nh_population_density.md``):
the materialisation path costs ~960ms on Las-Palmas-scale data —
80%+ on UUID + Pydantic + JSON for every row, even though the
kernel math is < 2%. This contract pins both the math correctness and
the both-backends parity that lets us benchmark before/after via
``make test-perf``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    ProjectId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.observation import ValueType  # noqa: F401

_NOW = datetime.now(UTC)
# WKB(1 1) — a simple POINT(0 0); good enough for relationship contracts.
_POINT_WKB = "01010000000000000000000000000000000000000000"
# WKB POLYGON((0 0, 1 0, 1 1, 0 1, 0 0)) — for parents
_BOX_WKB = (
    "01030000000100000005000000"
    "00000000000000000000000000000000"
    "000000000000F03F0000000000000000"
    "000000000000F03F000000000000F03F"
    "0000000000000000000000000000F03F"
    "00000000000000000000000000000000"
)


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(ProjectId(uuid4()))
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(ProjectId(uuid4()))
        finally:
            backend.close()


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


def _seed_two_parents_four_children(pb: Any) -> tuple[Any, list[Any], list[Any]]:
    """Build (result_set, [grid_cells], [sample_points]) with the
    standard 2-parents × 2-children-each layout used by the tests."""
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
        orchestrator_run_id=RunId(uuid4()),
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
    child_ids = [FeatureId(uuid4()) for _ in range(4)]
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
                valid_from=_NOW,
            )
            for i in range(4)
        ]
    )
    # Children 0,1 → parent 0; children 2,3 → parent 1
    pb.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=parents[0].id,
                child_feature_id=child_ids[0],
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run.id,
                valid_from=_NOW,
            ),
            RelationshipWrite(
                parent_feature_id=parents[0].id,
                child_feature_id=child_ids[1],
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run.id,
                valid_from=_NOW,
            ),
            RelationshipWrite(
                parent_feature_id=parents[1].id,
                child_feature_id=child_ids[2],
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run.id,
                valid_from=_NOW,
            ),
            RelationshipWrite(
                parent_feature_id=parents[1].id,
                child_feature_id=child_ids[3],
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run.id,
                valid_from=_NOW,
            ),
        ]
    )
    rs = pb.indicator_result.open_result_set(
        indicator_slug="upstream_for_agg",
        task_id=TaskId(uuid4()),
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
        orchestrator_run_id=RunId(uuid4()),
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
    rs, parents, child_ids = _seed_two_parents_four_children(pb)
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
    rs, parents, child_ids = _seed_two_parents_four_children(pb)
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
    rs, parents, child_ids = _seed_two_parents_four_children(pb)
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
def test_aggregate_by_parent_unknown_result_set(project_backend: Any) -> None:
    pb = project_backend
    with pytest.raises(NotFoundError):
        pb.indicator_result.aggregate_by_parent(uuid4(), parent_type_slug="grid_cell")


@pytest.mark.contract
def test_aggregate_by_parent_rejects_unimplemented_agg(project_backend: Any) -> None:
    pb = project_backend
    rs, _, _ = _seed_two_parents_four_children(pb)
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
    rs, _, _ = _seed_two_parents_four_children(pb)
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
    rs, parents, child_ids = _seed_two_parents_four_children(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )

    _seed_weight_observations(pb, child_ids, [100.0, 300.0, 100.0, 100.0])
    result = pb.indicator_result.aggregate_weighted_by_parent(
        rs.id,
        parent_type_slug="grid_cell",
        weight_attribute_key="population_total",
        weight_feature_type_slug="sample_point",
    )
    assert result[parents[0].id] == pytest.approx((0.2 * 100 + 0.4 * 300) / 400)
    assert result[parents[1].id] == pytest.approx((0.6 * 100 + 0.8 * 100) / 200)


@pytest.mark.contract
def test_aggregate_weighted_by_parent_rejects_invalid_weights(
    project_backend: Any,
) -> None:
    pb = project_backend
    rs, _, child_ids = _seed_two_parents_four_children(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [100.0, -1.0, 100.0, 100.0])

    with pytest.raises(PreconditionFailedError, match="finite and non-negative"):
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
    rs, _, child_ids = _seed_two_parents_four_children(pb)
    pb.indicator_result.write_indicator_results(
        rs.id, _result_rows(rs.id, child_ids, [0.2, 0.4, 0.6, 0.8])
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    _seed_weight_observations(pb, child_ids, [100.0, float("inf"), 100.0, 100.0])

    with pytest.raises(PreconditionFailedError, match="finite and non-negative"):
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
    rs, parents, child_ids = _seed_two_parents_four_children(pb)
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
