"""Tier 4 — the indicator worker keeps a grid cell's indicator rows only for the cells the
methodology analyses (``grid_cell_min_inside``), and everything built on them follows.

Three cells straddle a region boundary: 50 % inside, 5 % inside, and one a scenario added
that has only a geodesic share (20 %). Under ``legacy_v4_16`` the 5 % cell has no row of any
indicator, its downstream composite has none either, and ``legacy_v0`` keeps all three.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.storage.ids import ConfigSnapshotId, IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.duckdb_backend import duckdb_backend
from tests._support.grid import LATTICE, write_layer
from tests._support.indicator_results import stored_values

pytestmark = pytest.mark.integration

_SQUARE_WKB = "010300000001000000050000000000000000000000000000000000000000000000000000000000000000000040000000000000004000000000000000400000000000000040000000000000000000000000000000000000000000000000"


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
        slug="m31_upstream",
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
                projection="values",
            )
        },
    )
    def upstream(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for feature_id, value in inputs["obs"].items():
            yield IndicatorResultRow(feature_id=feature_id, value=value)

    @indicator(
        slug="m31_region",
        name="region",
        computation_kind="direct",
        result_grain="region",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1000.0,
        aggregation_method="mean",
        inputs={"regions": FeatureInput(feature_type_slug="region")},
    )
    def region(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for feature in inputs["regions"]:
            yield IndicatorResultRow(feature_id=feature.id, value=1.0)

    @indicator(
        slug="m31_composite",
        name="composite",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={"up": IndicatorResultInput(dependency_indicator_slug="m31_upstream")},
    )
    def composite(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for r in inputs["up"]:
            yield IndicatorResultRow(
                feature_id=r.feature_id, value=float(r.value_numeric) + 1.0
            )


def _seed(backend: Any) -> dict[str, Any]:
    grid_type = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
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
    region_type = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    backend.feature.bulk_insert_features(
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
    shares: dict[str, dict[str, float]] = {
        "half": {"analysis_region_planar_fraction": 0.5},
        "sliver": {
            "analysis_region_planar_fraction": 0.05,
            "analysis_region_area_fraction": 0.5,  # geodesic says otherwise; planar rules
        },
        "added": {"analysis_region_area_fraction": 0.2},
    }
    cells = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid_type.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_SQUARE_WKB,
                source_record_ref=name,
                attributes_json={**attrs, "row": 0, "col": col},
                valid_from=datetime.now(UTC),
            )
            for col, (name, attrs) in enumerate(shares.items())
        ]
    )
    by_name = {c.source_record_ref: c for c in cells}
    backend.grid_layers.record_grid(LATTICE)
    people = {c.id: 10.0 * (i + 1) for i, c in enumerate(cells)}
    write_layer(backend, "population_total", people)
    return by_name


def _stored(backend: Any, rs: Any) -> set[str]:
    return {str(fid) for fid in stored_values(backend, rs)}


@pytest.mark.parametrize(
    ("methodology", "expected"),
    [
        ("legacy_v4_16", {"half", "added"}),
        ("legacy_v0", {"half", "sliver", "added"}),
    ],
)
@pytest.mark.parametrize("cached", [False, True])
def test_the_cells_under_the_share_have_no_rows_and_nothing_built_on_them_does(
    tmp_path: Path, methodology: str, expected: set[str], cached: bool
) -> None:
    with duckdb_backend(tmp_path) as root:
        backend = root.open_project_backend(ProjectId(uuid4()))
        cells = _seed(backend)
        _register()
        backend.indicator_catalog.sync(indicator_registry.to_manifest())
        worker = IndicatorWorker(
            project_backend=backend,
            project_id=ProjectId(uuid4()),
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            registry=indicator_registry,
            scratch_dir=tmp_path,
            # A run's worker shares one cache; the analysed cells are read through it.
            input_cache=RunScopedInputCache() if cached else None,
        )
        up = worker.run_indicator("m31_upstream", methodology=methodology)
        comp = worker.run_indicator("m31_composite", methodology=methodology)
        want = {str(cells[name].id) for name in expected}
        assert _stored(backend, up) == want
        assert _stored(backend, comp) == want
        # a region-grain result is no cell's, and is kept whatever the methodology
        assert (
            len(
                _stored(
                    backend, worker.run_indicator("m31_region", methodology=methodology)
                )
            )
            == 1
        )
