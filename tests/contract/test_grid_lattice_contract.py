"""Every grid records the lattice its cells' ``row`` and ``col`` index into.

A stored grid cell carries its ``row`` and ``col``; the value tiles (ADR 0027) need
the CRS and geotransform those index, without reading a cell. The grid loader records
them with its output, for every strategy, and a cell's square in that lattice is the
stored cell.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyproj
import pytest
import rasterio
import shapely

from ghsci.loaders import LoaderRunner
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.spatial.lattice import cell_square, grid_lattice
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from tests._support.backends import open_backend, open_project
from tests._support.real_chain import seed_real_chain_backend, write_population_raster

pytestmark = pytest.mark.contract

_GHS_POP = (
    Path(__file__).resolve().parents[2]
    / "src/ghsci/loaders/data/las_palmas_ghs_pop_e2020_r2022a.tif"
)
_WORLDPOP_LIKE = {"shape": (20, 20), "origin": (0.0, 1.0), "pixel": 0.05}


def _canonical_bbox() -> tuple[float, float, float, float]:
    """A 2 km block inside the shipped GHS-POP tile, in EPSG:4326."""
    with rasterio.open(_GHS_POP) as src:
        left, top = src.bounds.left + 940_000.0, src.bounds.top - 752_000.0
        bounds = pyproj.Transformer.from_crs(
            src.crs, "EPSG:4326", always_xy=True
        ).transform_bounds(left, top - 2000.0, left + 2000.0, top)
    return (bounds[0], bounds[1], bounds[2], bounds[3])


def _strategies(tmp_path: Path) -> dict[str, tuple[tuple[float, ...], dict[str, Any]]]:
    raster = str(write_population_raster(tmp_path / "pop.tif", **_WORLDPOP_LIKE))
    count = {"value_semantics": "count", "nodata_policy": "zero"}
    bbox = (0.1, 0.1, 0.3, 0.3)  # inside the raster, so no fishnet cell outruns it
    return {
        "canonical": (
            _canonical_bbox(),
            {
                "source_path": str(_GHS_POP),
                "grid_method": "canonical",
                "active_grid_name": "g1_mollweide_100m",
                "dataset_id": "ghs_pop_2023a",
                **count,
            },
        ),
        "metric_regular": (
            bbox,
            {
                "source_path": raster,
                "grid_method": "metric_regular",
                "grid_size_m": 1000.0,
                **count,
            },
        ),
        "resampled": (
            bbox,
            {
                "source_path": raster,
                "grid_method": "raster_pixels",
                "resample_m": 1000.0,
                **count,
            },
        ),
        "raster_pixels": (
            bbox,
            {"source_path": raster, "grid_method": "raster_pixels", **count},
        ),
    }


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path / "db") as b:
        yield open_project(b, ProjectId(uuid4())).backend


@pytest.mark.parametrize(
    "strategy", ["canonical", "metric_regular", "resampled", "raster_pixels"]
)
def test_every_grid_strategy_records_a_lattice_matching_its_cells(
    project_backend: Any, tmp_path: Path, strategy: str
) -> None:
    bbox, grid_params = _strategies(tmp_path)[strategy]
    seeded = seed_real_chain_backend(project_backend)
    LoaderRunner(
        project_backend=project_backend,
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
    ).run(
        [RegionLoader, RasterGridLoader],
        sources={
            "region": seeded["region_src"],
            "raster_grid": seeded["raster_grid_src"],
        },
        params_by_role={
            "region": {
                "bounds": {"bbox": bbox},
                "feature_type_id": str(seeded["region_ftype"]),
                "buffer_m": 0.0,
            },
            "raster_grid": {
                "feature_type_id": str(seeded["grid_ftype"]),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
                **grid_params,
            },
        },
    )

    lattice = grid_lattice(project_backend)
    assert lattice is not None
    cells = project_backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(cells) > 3
    to_4326 = pyproj.Transformer.from_crs(lattice.crs, "EPSG:4326", always_xy=True)
    for cell in random.Random(0).sample(cells, min(50, len(cells))):
        attrs = cell.attributes_json
        square = to_4326.transform_bounds(
            *cell_square(lattice, attrs["row"], attrs["col"]), densify_pts=21
        )
        stored = shapely.from_wkb(bytes.fromhex(cell.geometry_wkb_hex)).bounds
        assert square == pytest.approx(stored, abs=1e-7)
