"""Tier 4 — validation gate (ExpectationSet evaluator).

Per ``05_DATA_PIPELINE.md`` "Validation gate": the runner evaluates
each loader's declared ``ExpectationSet`` against the produced
``CuratedWriteBatch`` after the loader's ``derive`` / ``to_curated``
step returns. Suite-level violations (row counts below declared
minimums) raise ``ExpectationSuiteFailed`` and abort the run before
any curated rows are written.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.storage.errors import ExpectationSuiteFailed
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from tests._support.duckdb_backend import duckdb_backend


@pytest.fixture
def project_backend(tmp_path: Path) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as backend:
        yield backend.open_project_backend(project_id), project_id


def _seed(backend: Any) -> dict[str, Any]:
    region_ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    region_src = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        integration_role="region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    raster_grid_src = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "© JRC",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    return {
        "region_ftype": region_ftype,
        "grid_ftype": grid_ftype,
        "region_src": region_src,
        "raster_grid_src": raster_grid_src,
    }


def _write_populated_raster(tmp_path: Path) -> Path:
    """Tiny 10x10 raster of 0.1° pixels, every one populated."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    path = tmp_path / "populated.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(0.0, 1.0, 0.1, 0.1),
    ) as dst:
        dst.write(np.full((10, 10), 25.0, dtype="float32"), 1)
    return path


def _write_nodata_only_raster(tmp_path: Path) -> Path:
    """Tiny raster where every pixel is the configured NoData value
    (-200). Used to force RasterGridExpectations.expected_min_observations
    to trip — the loader emits zero observations because every pixel
    is nodata."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    path = tmp_path / "all_nodata.tif"
    transform = from_origin(0.0, 1.0, 0.1, 0.1)
    profile = {
        "driver": "GTiff",
        "height": 10,
        "width": 10,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": transform,
        "nodata": -200.0,
    }
    pixels = np.full((10, 10), -200.0, dtype="float32")
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(pixels, 1)
    return path


def _runner(backend: Any, project_id: ProjectId, tmp_path: Path) -> LoaderRunner:
    return LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )


@pytest.mark.integration
def test_raster_grid_loader_aborts_when_all_pixels_nodata(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A raster with no data over the analysis region fails ingestion outright.

    It used to fall through to the expectations floor (zero observations →
    ``ExpectationSuiteFailed``). Now ``nodata_policy`` catches it first and says what
    is actually wrong: the operator has not told us what their product's NoData
    *means*, so we will not guess on their behalf. Either answer is a failed run; this
    one is a failure the operator can act on."""
    backend, project_id = project_backend
    seeded = _seed(backend)
    raster = _write_nodata_only_raster(tmp_path)

    with pytest.raises(ValueError, match="nodata_policy"):
        _runner(backend, project_id, tmp_path).run(
            [RegionLoader, RasterGridLoader],
            sources={
                "region": seeded["region_src"].id,
                "raster_grid": seeded["raster_grid_src"].id,
            },
            params_by_role={
                "region": {
                    "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                    "feature_type_id": str(seeded["region_ftype"].id),
                    # buffer off → a single (analysis) region, so the count
                    # assertion below stays exact; this test is about the
                    # RasterGridLoader nodata gate, not the buffered region.
                    "buffer_m": 0.0,
                },
                "raster_grid": {
                    "feature_type_id": str(seeded["grid_ftype"].id),
                    "source_path": str(raster),
                    "attribute_key": "population_total",
                    "unit": "people",
                    "validate_as_cog": False,
                },
            },
        )

    # Region landed (it passed its own gate); grid_cell features
    # did NOT (gate trip aborted before curated write).
    assert len(backend.feature.list_current_features(feature_type_slug="region")) == 1
    assert (
        len(backend.feature.list_current_features(feature_type_slug="grid_cell")) == 0
    )


@pytest.mark.integration
def test_grid_loader_aborts_on_empty_tessellation(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """If the grid produces no cell intersecting the region, the
    grid-cell expectations floor of 1 cell trips."""
    backend, project_id = project_backend
    _seed(backend)

    # RasterGridLoader always emits at least one cell for any region
    # overlapping a populated pixel; the suite-level abort is exercised
    # by test_raster_grid_loader_aborts_when_all_pixels_nodata, which
    # forces RasterGridExpectations.expected_min_observations to
    # trip via an all-nodata raster.
    pytest.skip(
        "RasterGridLoader emits at least one cell for any region over "
        "a populated pixel; ExpectationSuiteFailed wiring is "
        "exercised by test_raster_grid_loader_aborts_when_all_pixels_nodata."
    )


@pytest.mark.integration
def test_ingestion_run_marked_failed_on_expectation_failure(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The runner's ``except: complete_ingestion_run(failed)`` path
    catches ExpectationSuiteFailed and marks the run failed before
    re-raising — verified by querying ingestion_run.list_by_source.

    The empty batch comes from a **build-phase** drop, not from NoData and not from the
    Filter phase (which has its own "removed ALL features" guard and would raise before
    the gate). The region here is smaller than a single 0.1° pixel, so no pixel is
    fully covered, and ``min_intersection_pct=1.0`` discards every one of them at build
    time. Zero features, expectations floor trips.

    An all-NoData raster no longer reaches this gate at all — ``nodata_policy`` catches
    it first with a message the operator can act on, which is the point of the test
    above."""
    backend, project_id = project_backend
    seeded = _seed(backend)
    raster = _write_populated_raster(tmp_path)

    with pytest.raises(ExpectationSuiteFailed):
        _runner(backend, project_id, tmp_path).run(
            [RegionLoader, RasterGridLoader],
            sources={
                "region": seeded["region_src"].id,
                "raster_grid": seeded["raster_grid_src"].id,
            },
            params_by_role={
                "region": {
                    # Well inside a single pixel (which spans 0.0–0.1 in x, 0.9–1.0
                    # in y), so nothing is fully covered.
                    "bounds": {"bbox": (0.02, 0.92, 0.08, 0.98)},
                    "feature_type_id": str(seeded["region_ftype"].id),
                    "buffer_m": 0.0,
                },
                "raster_grid": {
                    "feature_type_id": str(seeded["grid_ftype"].id),
                    "source_path": str(raster),
                    "min_intersection_pct": 1.0,
                    "attribute_key": "population_total",
                    "unit": "people",
                    "validate_as_cog": False,
                },
            },
        )

    rg_runs = backend.ingestion_run.list_by_source(seeded["raster_grid_src"].id)
    assert len(rg_runs) == 1
    assert rg_runs[0].status == "failed"
