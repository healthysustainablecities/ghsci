"""What the three live tests of the legacy heat replica share: the seven reference
cities, the parity study's folder, and how each input is gathered for a city.

The study's runs are kept outside the repository: ``GHSCI_PARITY_DIR`` is the folder
that holds its ``open-arm/`` and ``open-inputs/``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

from ghsci.imagery import landsat, legacy_grid, legacy_heat, read, sentinel2
from ghsci.imagery import legacy_reference as lr
from ghsci.imagery.ee_emulation import Points
from tests._support import sentinel2 as s2

PARITY = os.environ.get("GHSCI_PARITY_DIR", "")
FIXTURES = lr.reference_dir()
STAC = "https://earth-search.aws.element84.com/v1"
#: Legacy's project CRS in each reference city.
CITIES = {code: city.crs for code, city in lr.reference_cities().items()}
#: Legacy's buffer around the study region.
BUFFER_M = 1600.0
AGE_YEAR = 2025


def gates(reads: str) -> list[Any]:
    """The marks of a test that ``reads`` from the network and needs the study."""
    return [
        pytest.mark.network,
        pytest.mark.skipif(
            not os.environ.get("GHSCI_NET_TESTS"),
            reason=f"reads {reads}; set GHSCI_NET_TESTS=1 to run",
        ),
        pytest.mark.skipif(
            not PARITY,
            reason="needs the parity study's outputs and inputs: set GHSCI_PARITY_DIR "
            "to the folder that holds open-arm/ and open-inputs/",
        ),
    ]


def root() -> Path:
    return Path(PARITY).expanduser()


def study(
    city: str, arms: tuple[str, ...]
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    """The first of ``arms`` the study ran for the city: its cells and its log."""
    for arm in arms:
        folder = root() / "open-arm" / city / arm
        if (folder / "cells.csv").is_file():
            log = json.loads((folder / "guhvi_log.json").read_text())
            return pd.read_csv(folder / "cells.csv"), log | {"arm": arm}
    return None


def at(cells: Points, frame: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """The row and column on ``cells`` of each of the study's cells, by its centre."""
    cols = np.rint((frame["cx"].to_numpy() - cells.x.min()) / cells.res).astype(int)
    rows = np.rint((cells.y.max() - frame["cy"].to_numpy()) / cells.res).astype(int)
    return rows, cols


def city_setup(city: str) -> dict[str, Any]:
    """The region, legacy's buffer and two grids, and legacy's own season for 2025."""
    crs = CITIES[city]
    frame = gpd.read_file(FIXTURES / f"{city}_inputs.gpkg", layer="region")
    region = frame.to_crs(crs).geometry.union_all()
    buffer = region.buffer(BUFFER_M)
    reference = gpd.read_file(FIXTURES / f"{city}_R-A.gpkg", layer="guhvi_lst")
    in_degrees = gpd.GeoSeries([buffer], crs=crs).to_crs(4326)
    return {
        "city": city,
        "crs": crs,
        "region": region,
        "buffer": buffer,
        "buffer_deg": in_degrees.iloc[0],
        "buffer_bbox": tuple(float(v) for v in in_degrees.total_bounds),
        "lon": float(frame.to_crs(4326).geometry.union_all().centroid.x),
        "bbox": tuple(float(v) for v in frame.to_crs(4326).total_bounds),
        "grids": legacy_grid.grids(region, buffer, crs),
        "season": tuple(
            str(reference[column].iloc[0])[:10]
            for column in ("hottest_start_date", "hottest_end_date")
        ),
    }


def satellite(
    found: dict[str, Any], folder: Path, session: Any = None
) -> dict[str, Any]:
    """The replica's four satellite layers for legacy's season, from an empty store
    under ``folder``: the layers, which scenes, and the seconds it took. With a USGS
    ``session``, as a deployment with a USGS account reads them."""
    from ghsci.imagery import usgs

    start, end = found["season"]
    began = time.perf_counter()
    thermal = landsat.search(found["buffer_bbox"], start, end)
    optical = sentinel2.search(
        STAC, "sentinel-2-c1-l2a", found["buffer_bbox"], start, end, 90.0
    )
    from_usgs: list[dict[str, Any]] = []
    toa_items = None
    if session is not None:
        listed = landsat.listed_by_usgs(found["buffer_bbox"], start, end)
        missing = landsat.missing_from_planetary(
            found["buffer_bbox"], start, end, thermal, listed=listed
        )
        from_usgs, toa_items = usgs.season_scenes(
            session, listed, found["buffer_bbox"], start, end, missing=missing
        )
    context = s2.context(folder / "run", cache_dir=folder / "cache")
    with read.block_store(context) as blocks:
        layers, details = legacy_heat.imagery(
            thermal + from_usgs,
            optical,
            found["grids"],
            blocks=blocks,
            toa_items=toa_items,
            resolve=None if session is None else session.resolve,
        )
    return {
        "layers": layers,
        "details": details,
        "landsat_items": thermal,
        "sentinel2": len(optical),
        "seconds": time.perf_counter() - began,
    }


def project_cells(
    folder: Path, preset: str, bbox: tuple[float, float, float, float]
) -> tuple[list[Any], np.ndarray]:
    """The app's own cells over ``bbox`` and their ``population_total``, from the
    population layer ``preset``: the region and raster-grid loaders, as an apply runs
    them."""
    from uuid import uuid4

    from ghsci.indicators import indicator_registry
    from ghsci.loaders import LoaderRunner, loader_registry
    from ghsci.loaders.builtins._upstreams import decode_wkb_hex
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import RegionLoader
    from ghsci.orchestration import resolve_apply_args
    from ghsci.settings import RegionFromBounds, SourceSelection
    from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
    from ghsci.testing import make_osm_source, make_project_config
    from tests._support.duckdb_backend import duckdb_backend

    pid = ProjectId(uuid4())
    with duckdb_backend(folder) as backend:
        pb = backend.open_project_backend(pid)
        pb.indicator_catalog.sync(indicator_registry.to_manifest())
        cfg = make_project_config(
            name="gap",
            codename="gap",
            region=RegionFromBounds(bbox=bbox),
            population=SourceSelection(
                loader="raster_grid_loader", preset=preset, params={}
            ),
            osm=make_osm_source(),
            metric_crs=None,
        )
        args = resolve_apply_args(cfg, pb, population_cache_dir=folder / "popcache")
        LoaderRunner(
            project_backend=pb,
            project_id=pid,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            phase_run_id=RunId(uuid4()),
            scratch_dir=folder / "scratch",
            registry=loader_registry,
        ).run(
            [RegionLoader, RasterGridLoader],
            sources=args.sources,
            params_by_role=args.params_by_role,
        )
        cells = pb.feature.list_current_features(feature_type_slug="grid_cell")
        people = {
            o.feature_id: float(o.value_numeric)
            for o in pb.observation.list_current_observations(
                attribute_key="population_total", feature_type_slug="grid_cell"
            )
            if o.value_numeric is not None
        }
        return (
            [decode_wkb_hex(cell.geometry_wkb_hex) for cell in cells],
            np.array([people.get(cell.id, 0.0) for cell in cells]),
        )


def grdi_files() -> dict[str, Path]:
    """The study's copy of the two deprivation components."""
    folder = root() / "open-inputs" / "grdi"
    return {
        "shdi": folder / "povmap-grdi-v1_SHDI.tif",
        "imr": folder / "povmap-grdi-v1_IMR.tif",
    }


def water_path() -> str:
    """The study's copy of the water polygons, as GDAL reads it."""
    return (
        f"/vsizip/{root()}/open-inputs/osmwater/water-polygons-split-4326.zip/"
        "water-polygons-split-4326/water_polygons.shp"
    )
