"""Tier 4 — a region's population-weighted mean through the indicator worker, by methodology.

Three cells under one region: A (100 people, wholly inside, value 10), B (200 people, half
inside, value 20) and C (300 people, wholly inside, no value). ghsci's own mean weighs a
cell by the share of its people inside the region and leaves a cell without a value out of
both sums: (10·100 + 20·200·0.5) / (100 + 200·0.5) = 15. Legacy GHSCI weighs a cell by all
its people and keeps C's in the denominator: (10·100 + 20·200) / (100 + 200 + 300) = 8.33.
The baseline (SQL) path and the scenario (Python) path must say the same.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    FeatureInput,
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.storage.ids import ConfigSnapshotId, IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.integration

_SQUARE_WKB = "010300000001000000050000000000000000000000000000000000000000000000000000000000000000000040000000000000004000000000000000400000000000000040000000000000000000000000000000000000000000000000"

#: name -> (people, share inside the region, value)
CELLS: dict[str, tuple[float, float, float | None]] = {
    "A": (100.0, 1.0, 10.0),
    "B": (200.0, 0.5, 20.0),
    "C": (300.0, 1.0, None),
}


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


def _register() -> None:
    indicator_registry.clear()

    @indicator(
        slug="m41_grid",
        name="grid",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1000.0,
        aggregation_method="weighted_mean",
        inputs={
            "cells": FeatureInput(feature_type_slug="grid_cell", projection="spatial")
        },
    )
    def grid(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for cell in inputs["cells"]:
            value = cell.attributes_json["value"]
            if value is None:
                yield IndicatorResultRow(
                    feature_id=cell.id, value=None, quality_flag="null"
                )
            else:
                yield IndicatorResultRow(feature_id=cell.id, value=value)

    @indicator(
        slug="m41_region",
        name="region",
        computation_kind="composite",
        result_grain="region",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1000.0,
        aggregation_method="weighted_mean",
        inputs={
            "cell_value": IndicatorResultInput(
                dependency_indicator_slug="m41_grid",
                grouped_by="region",
                aggregation="weighted_mean",
                weight_input="cell_population",
                weight_multiplier_input="cell_overlap",
            ),
            "cell_population": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
                grouped_by="region",
            ),
            "cell_overlap": FeatureAttributeInput(
                feature_type_slug="grid_cell",
                attribute_key="analysis_region_overlap_fraction",
            ),
        },
    )
    def region(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for region_id, mean in inputs["cell_value"].items():
            yield IndicatorResultRow(feature_id=region_id, value=float(mean))


def _seed(backend: Any) -> Any:
    region_type = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_type = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        parent_type_slug="region",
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
    (region,) = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_type.id,
                type_slug="region",
                source_id=src.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_SQUARE_WKB,
                source_record_ref="project_region",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    cells = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid_type.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_SQUARE_WKB,
                source_record_ref=name,
                attributes_json={
                    "analysis_region_overlap_fraction": share,
                    "analysis_region_planar_fraction": share,
                    "value": CELLS[name][2],
                },
                valid_from=datetime.now(UTC),
            )
            for name, (_, share, _) in CELLS.items()
        ]
    )
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=region.id,
                child_feature_id=cell.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            )
            for cell in cells
        ]
    )
    backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=cell.id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=CELLS[cell.source_record_ref][0],
                source_id=src.id,
                ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            )
            for cell in cells
        ]
    )
    return region


@pytest.mark.parametrize(
    "scenario", [False, True], ids=["baseline_sql", "scenario_python"]
)
@pytest.mark.parametrize(
    ("methodology", "expected"),
    [
        ("legacy_v0", (10 * 100 + 20 * 200 * 0.5) / (100 + 200 * 0.5)),
        ("v1", (10 * 100 + 20 * 200 * 0.5) / (100 + 200 * 0.5)),
        ("legacy_v4_16", (10 * 100 + 20 * 200) / (100 + 200 + 300)),
    ],
)
def test_the_regional_mean_weighs_cells_as_the_methodology_does(
    tmp_path: Path, methodology: str, expected: float, scenario: bool
) -> None:
    with duckdb_backend(tmp_path) as root:
        project_id, snapshot_id = ProjectId(uuid4()), ConfigSnapshotId(uuid4())
        backend = root.open_project_backend(project_id)
        region = _seed(backend)
        _register()
        backend.indicator_catalog.sync(indicator_registry.to_manifest())
        scenario_id = (
            backend.scenario.create_scenario(
                project_id=project_id, name="overlay", config_snapshot_id=snapshot_id
            )
            if scenario
            else None
        )
        worker = IndicatorWorker(
            project_backend=backend,
            project_id=project_id,
            config_snapshot_id=snapshot_id,
            registry=indicator_registry,
            scratch_dir=tmp_path,
        )
        worker.run_indicator(
            "m41_grid", scenario_id=scenario_id, methodology=methodology
        )
        rs = worker.run_indicator(
            "m41_region", scenario_id=scenario_id, methodology=methodology
        )
        rows = {
            r.feature_id: r.value_numeric
            for r in backend.indicator_result.list_results(rs.id)
        }
        assert list(rows) == [region.id]
        assert rows[region.id] == pytest.approx(expected, rel=1e-12)
