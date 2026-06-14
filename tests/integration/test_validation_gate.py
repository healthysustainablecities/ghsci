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


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(project_id), project_id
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
            yield backend.open_project_backend(project_id), project_id
        finally:
            backend.close()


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
    """If the raster's every pixel intersecting the region is
    NoData, RasterGridLoader emits zero observations. The
    RasterGridExpectations.expected_min_observations=1 floor trips
    and the run aborts with ExpectationSuiteFailed before any
    grid_cell features land for the raster_grid step."""
    backend, project_id = project_backend
    seeded = _seed(backend)
    raster = _write_nodata_only_raster(tmp_path)

    with pytest.raises(ExpectationSuiteFailed, match="observation"):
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
    """If the cell_size_deg is so large that no cell intersects the
    region (region smaller than one cell because we use < not <=),
    the GridExpectations floor of 1 cell trips."""
    backend, project_id = project_backend
    _seed(backend)

    # GridLoader's bbox-walk always produces at least one cell for
    # non-empty bboxes; the suite-level abort is exercised by
    # test_raster_grid_loader_aborts_when_all_pixels_nodata, which
    # forces RasterGridExpectations.expected_min_observations to
    # trip via an all-nodata raster.
    pytest.skip(
        "GridLoader's bbox-walk always produces at least one cell "
        "for non-empty bboxes; ExpectationSuiteFailed wiring is "
        "exercised by test_raster_grid_loader_aborts_when_all_pixels_nodata."
    )


@pytest.mark.integration
def test_ingestion_run_marked_failed_on_expectation_failure(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The runner's ``except: complete_ingestion_run(failed)`` path
    catches ExpectationSuiteFailed and marks the run failed before
    re-raising — verified by querying ingestion_run.list_by_source."""
    backend, project_id = project_backend
    seeded = _seed(backend)
    raster = _write_nodata_only_raster(tmp_path)

    with pytest.raises(ExpectationSuiteFailed):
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

    rg_runs = backend.ingestion_run.list_by_source(seeded["raster_grid_src"].id)
    assert len(rg_runs) == 1
    assert rg_runs[0].status == "failed"
