"""Tier 2 — a grid cell's area (``cell_area``).

Legacy GHSCI's cell area is planar, in the CRS the grid is built in (``_04``: ``ST_Area(geom) / 10^6``),
and for its 100 m lattice that is exactly 0.01 km² in every cell. ghsci's own is the area of the cell's footprint
on the WGS84 ellipsoid: a few parts in a billion off in an equal-area CRS (EPSG:5635), 0.1 % off in a UTM zone.
Both divide into the densities. The grid loader stamps the planar one from the lattice itself (never from the
footprint reprojected, which would be off by the projection's round trip) when the methodology asks.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators.builtins import city_profile
from ghsci.indicators.builtins.city_profile import compute_grid_area_sqkm
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins._raster_grid_membership import lattice_cell_area_km2
from ghsci.loaders.builtins.raster_grid import RasterGridLoader, RasterGridLoaderParams
from tests.unit.test_raster_grid_loader import (
    _make_ctx,
    _make_region_upstream,
    _make_region_upstream_with_refs,
    _make_synthetic_raster,
    _mollweide_counts,
    _mollweide_regions,
    _projected_raster_and_region,
    _resample_params,
)

pytestmark = pytest.mark.unit


def test_a_lattice_cell_of_a_hundred_metres_is_exactly_a_hundredth_of_a_square_kilometre() -> (
    None
):
    assert lattice_cell_area_km2((100.0, 100.0)) == 0.01
    assert lattice_cell_area_km2((30.0, 50.0)) == 0.0015
    assert (
        lattice_cell_area_km2((100.0, -100.0)) == 0.01
    )  # a raster's row step is negative


def _areas(batch: Any) -> list[float]:
    if hasattr(batch, "materialize"):
        return [a["area_km2"] for a in batch.features.attributes_json]
    return [f.attributes_json["area_km2"] for f in batch.features]


def _both(
    params: RasterGridLoaderParams, upstreams: dict[str, Any], tmp_path: Path
) -> list[list[float]]:
    ctx = _make_ctx(params.model_dump(), tmp_path)
    return [
        _areas(RasterGridLoader().derive(ctx, upstreams)),
        _areas(RasterGridLoader().derive_columnar(ctx, upstreams)),
    ]


def test_the_resampled_lattice_has_the_cells_area_exactly_whatever_the_projection(
    tmp_path: Path,
) -> None:
    src_tif = tmp_path / "pop_54009.tif"
    _mollweide_counts(src_tif)
    buffered, analysis = _mollweide_regions()
    upstream, _ = _make_region_upstream_with_refs(
        {"project_region_buffered": buffered, "project_region": analysis}
    )
    refs = {
        "region_record_ref": "project_region_buffered",
        "analysis_region_record_ref": "project_region",
    }

    def run(**extra: Any) -> list[list[float]]:
        params = _resample_params(src_tif, **extra)
        ctx = _make_ctx(params.model_dump() | refs, tmp_path)
        region = {"region": upstream}
        return [
            _areas(RasterGridLoader().derive(ctx, region)),
            _areas(RasterGridLoader().derive_columnar(ctx, region)),
        ]

    for areas in run(planar_cell_area=True):
        assert len(areas) > 100
        assert set(areas) == {0.01}  # bitwise, not "close to"
    # the size is the resampled lattice's, not the source raster's (100 m)
    for areas in run(planar_cell_area=True, resample_m=250.0):
        assert len(areas) > 5
        assert set(areas) == {0.0625}
    # In a UTM zone (the scale is not 1) the ellipsoid's area is 0.1 % larger: the choice matters
    for areas in run():
        assert 0.010007 < min(areas) and max(areas) < 0.010008


def test_native_projected_pixels_have_their_own_rasters_cell_area(
    tmp_path: Path,
) -> None:
    src, region = _projected_raster_and_region(tmp_path)
    params = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="raster_pixels",
        nodata_policy="zero",
        validate_as_cog=False,
        planar_cell_area=True,
    )
    for areas in _both(params, {"region": _make_region_upstream(region)}, tmp_path):
        assert areas and set(areas) == {0.01}


def test_a_pixel_that_is_not_square_has_a_width_times_a_height(tmp_path: Path) -> None:
    src = tmp_path / "rect.tif"
    with rasterio.open(
        src,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype="float64",
        crs="EPSG:32628",
        transform=from_origin(456000.0, 3100200.0, 30.0, 50.0),
    ) as dst:
        dst.write(np.ones((4, 4)), 1)
    import pyproj
    import shapely.ops

    to_4326 = pyproj.Transformer.from_crs(
        "EPSG:32628", "EPSG:4326", always_xy=True
    ).transform
    region = shapely.ops.transform(
        to_4326, box(456010.0, 3100010.0, 456110.0, 3100190.0)
    )
    params = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="raster_pixels",
        nodata_policy="zero",
        validate_as_cog=False,
        planar_cell_area=True,
    )
    for areas in _both(params, {"region": _make_region_upstream(region)}, tmp_path):
        assert areas and set(areas) == {0.0015}


def test_a_geographic_lattice_keeps_the_geodesic_area(tmp_path: Path) -> None:
    src = tmp_path / "ras.tif"
    _make_synthetic_raster(src, pixels=np.arange(1, 17, dtype="float32").reshape(4, 4))
    upstreams = {"region": _make_region_upstream(box(0.0, 0.0, 4.0, 4.0))}

    def params(**extra: Any) -> RasterGridLoaderParams:
        return RasterGridLoaderParams(
            source_path=str(src),
            feature_type_id=str(uuid4()),
            attribute_key="population_total",
            unit="people",
            **extra,
        )

    with_flag = _both(params(planar_cell_area=True), upstreams, tmp_path)
    without = _both(params(), upstreams, tmp_path)
    assert with_flag == without
    assert all(
        a > 1000.0 for a in with_flag[0]
    )  # a degree square: tens of thousands of km²


def test_a_fishnet_has_its_grid_sizes_square(tmp_path: Path) -> None:
    src = tmp_path / "ras.tif"
    _make_synthetic_raster(src, pixels=np.arange(1, 17, dtype="float32").reshape(4, 4))
    params = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=100_000.0,
        grid_crs="EPSG:3857",
        planar_cell_area=True,
    )
    for areas in _both(
        params, {"region": _make_region_upstream(box(0.5, 0.5, 3.5, 3.5))}, tmp_path
    ):
        assert areas and set(areas) == {10_000.0}


def test_a_canonical_lattice_has_its_cell_size_square() -> None:
    from ghsci.loaders.builtins._grid_registry import registered_grids

    name = next(iter(registered_grids()))
    from ghsci.loaders.builtins._grid_registry import get_grid

    size = get_grid(name).cell_size_m
    params = RasterGridLoaderParams(
        source_path="/x.tif",
        feature_type_id=str(uuid4()),
        dataset_id="ghs_pop_2023a",
        value_semantics="count",
        nodata_policy="zero",
        grid_method="canonical",
        active_grid_name=name,
        planar_cell_area=True,
    )
    region = box(0.5, 0.5, 3.5, 3.5)
    assert RasterGridLoader._lattice_cell_size(params, region) == (size, size)  # noqa: SLF001


def test_the_planar_area_is_not_stamped_unless_asked_and_the_dump_says_nothing(
    tmp_path: Path,
) -> None:
    plain = _resample_params(tmp_path / "x.tif")
    assert "planar_cell_area" not in plain.model_dump()
    asked = _resample_params(tmp_path / "x.tif", planar_cell_area=True)
    assert asked.model_dump()["planar_cell_area"] is True
    assert RasterGridLoaderParams.model_validate(asked.model_dump()) == asked


# ---------------------------------------------------------------------------
# What reads it
# ---------------------------------------------------------------------------


def _density(methodology: str, area: float, people: float) -> tuple[Any, Any]:
    """``(population_per_sqkm row, grid_area_sqkm row)``: the density is the ratio of
    the cell's stored population and area (``city_profile.RATIOS``), and the area
    row says which area it is."""
    cell_id = uuid4()
    cell = SimpleNamespace(
        id=cell_id, attributes_json={"area_km2": area}, geometry_wkb_hex=""
    )
    ctx = SimpleNamespace(methodology=resolve_methodology(methodology))
    (area_row,) = list(compute_grid_area_sqkm(ctx, {"cells": [cell]}, None))
    (row,) = batch_rows(
        city_profile.population_per_sqkm(
            ctx,
            {"population": {cell_id: people}, "area": {cell_id: area_row.value}},
            None,
        )
    )
    return row, area_row


def test_a_density_is_the_people_over_the_stamped_area_and_says_which_area_it_is() -> (
    None
):
    legacy, legacy_area = _density("legacy_v4_16", 0.01, 12.0)
    assert legacy.value == 12.0 / 0.01 == 1200.0
    assert legacy_area.lineage_json["method"] == "planar_area_in_grid_crs"
    _own, own_area = _density("legacy_v0", 0.010000000050649048, 12.0)
    assert own_area.lineage_json["method"] == "geodesic_area_via_pyproj_Geod_WGS84"


def test_only_legacy_v4_16_measures_a_cell_in_its_grids_crs() -> None:
    assert {
        v: resolve_methodology(v).cell_area for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {
        "legacy_v0": "geodesic",
        "v1": "geodesic",
        "legacy_v4_16": "planar",
    }
