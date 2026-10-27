"""A succeeded grid-cell result set in a project database, for the routes
that read one.

Straight at the repositories rather than through a run: what is under test is
how the values are served, and computing an indicator is a slow and unrelated
way to obtain a row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.ids import ConfigSnapshotId, RunId, TaskId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.observation import ObservationWrite

_NOW = datetime.now(UTC)
# WKB POLYGON((0 0,1 0,1 1,0 1,0 0)).
_BOX_WKB = (
    "01030000000100000005000000"
    "00000000000000000000000000000000"
    "000000000000F03F0000000000000000"
    "000000000000F03F000000000000F03F"
    "0000000000000000000000000000F03F"
    "00000000000000000000000000000000"
)
SLUG = "population_per_sqkm"


def seed_grid_result_set(
    pb: Any, values: list[float | None], population: list[float] | None = None
) -> tuple[Any, list[Any]]:
    """One grid cell per value and a succeeded ``population_per_sqkm`` result
    set over them, in the project backend ``pb``; with ``population``, each
    cell's ``population_total`` too. Returns ``(result_set_id, [feature_ids])``,
    the ids in the order of ``values``."""
    # DuckDB enforces result_set.indicator_slug → indicator definition FK.
    pb.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug=SLUG,
                    name="Population per sqkm",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="tests:fake",
                    result_grain="grid_cell",
                    value_type="numeric",
                    synced_at=_NOW,
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash="results_api_contract",
        )
    )
    grid_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    src = pb.source_catalog.register_or_get_source(
        slot_name="population",
        provider="synthetic",
        storage_type="vector",
        integration_role="population",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "T",
            "attribution": "T",
            "license": "CC0-1.0",
            "citations": ["T"],
        },
    )
    run = pb.ingestion_run.start_ingestion_run(
        source_id=src.id,
        orchestrator="test",
        phase_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"seed_{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    feats = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid_ft.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref=f"cell_{i}",
                valid_from=_NOW,
            )
            for i in range(len(values))
        ]
    )
    fids = [f.id for f in feats]
    if population is not None:
        pb.observation.bulk_upsert_current_observations(
            [
                ObservationWrite(
                    feature_id=fid,
                    attribute_key="population_total",
                    value_type="numeric",
                    value_numeric=people,
                    source_id=src.id,
                    ingestion_run_id=run.id,
                    valid_from=_NOW,
                )
                for fid, people in zip(fids, population, strict=True)
            ]
        )
    rs = pb.indicator_result.open_result_set(
        indicator_slug=SLUG,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="v1",
    )
    pb.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=fid,
                value_type="numeric",
                value_numeric=v,
                quality_flag="ok" if v is not None else "null",
                computed_at=_NOW,
            )
            for fid, v in zip(fids, values, strict=True)
        ],
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    return rs.id, fids
