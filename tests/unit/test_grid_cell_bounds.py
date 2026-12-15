"""Tier 2 — a cell's exact box (``cell_bounds``).

Legacy GHSCI places a node in a grid cell, and counts an intersection in one, with ``ST_Intersects`` and
``ST_Contains`` against the cell polygons of its population grid, whose corners are ``c + col * a`` and
``f + row * e`` of the raster's transform, exactly as GDAL writes a pixel. ghsci stores each cell in EPSG:4326
and used to reproject that back, which moves an edge by about a millimetre in EPSG:5635: a node within a
millimetre of an edge fell in the neighbouring cell. The grid loader stamps the exact box when the methodology
asks, and the neighbourhood densities test against it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pyproj
import pytest
import rasterio
import shapely
import shapely.ops
from shapely.geometry import box

import ghsci.indicators.builtins.accessibility as accessibility
from ghsci.indicators.builtins._spatial_ops import cell_polygons
from ghsci.indicators.methodology import resolve_methodology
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


def _attrs(batch: Any) -> list[dict[str, Any]]:
    if hasattr(batch, "materialize"):
        return list(batch.features.attributes_json)
    return [f.attributes_json for f in batch.features]


def _both(
    params: RasterGridLoaderParams, upstreams: dict[str, Any], tmp_path: Path
) -> Any:
    ctx = _make_ctx(params.model_dump(), tmp_path)
    return [
        _attrs(RasterGridLoader().derive(ctx, upstreams)),
        _attrs(RasterGridLoader().derive_columnar(ctx, upstreams)),
    ]


# ---------------------------------------------------------------------------
# The loader stamps the box GDAL would write
# ---------------------------------------------------------------------------


def test_the_resampled_lattice_cells_carry_the_corners_of_their_pixels(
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
    params = _resample_params(src_tif, exact_cell_bounds=True)
    ctx = _make_ctx(params.model_dump() | refs, tmp_path)
    for batch in (
        RasterGridLoader().derive(ctx, {"region": upstream}),
        RasterGridLoader().derive_columnar(ctx, {"region": upstream}),
    ):
        details = batch.details_json["resample"]
        a, b, c, d, e, f = details["transform"]
        attrs = _attrs(batch)
        assert len(attrs) > 100
        for cell in attrs:
            col, row = cell["col"], cell["row"]
            assert cell["cell_bounds_m"] == [
                c + col * a,
                f + (row + 1) * e,
                c + (col + 1) * a,
                f + row * e,
            ]  # bit for bit, not "close to"
            assert cell["cell_bounds_crs"] == details["crs"]
        # ...and they are the stored footprints, to the projection's round trip
        to_4326 = pyproj.Transformer.from_crs(
            details["crs"], "EPSG:4326", always_xy=True
        ).transform
        features = batch.features if not hasattr(batch, "materialize") else None
        if features is not None:
            for feature, cell in zip(features[:20], attrs[:20], strict=True):
                footprint = shapely.from_wkb(bytes.fromhex(feature.geometry_wkb_hex))
                exact = shapely.ops.transform(to_4326, box(*cell["cell_bounds_m"]))
                assert footprint.symmetric_difference(exact).area < 1e-12


def test_native_projected_pixels_carry_their_rasters_corners(tmp_path: Path) -> None:
    src, region = _projected_raster_and_region(tmp_path)
    params = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="raster_pixels",
        nodata_policy="zero",
        validate_as_cog=False,
        exact_cell_bounds=True,
    )
    with rasterio.open(src) as raster:
        t, crs = raster.transform, raster.crs.to_string()
    for attrs in _both(params, {"region": _make_region_upstream(region)}, tmp_path):
        assert attrs
        for cell in attrs:
            col, row = cell["col"], cell["row"]
            assert cell["cell_bounds_m"] == [
                t.c + col * t.a,
                t.f + (row + 1) * t.e,
                t.c + (col + 1) * t.a,
                t.f + row * t.e,
            ]
            assert cell["cell_bounds_crs"] == crs


def test_a_geographic_raster_and_a_fishnet_carry_no_bounds(tmp_path: Path) -> None:
    src = tmp_path / "ras.tif"
    _make_synthetic_raster(src, pixels=np.arange(1, 17, dtype="float32").reshape(4, 4))
    geographic = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        exact_cell_bounds=True,
    )
    for attrs in _both(
        geographic, {"region": _make_region_upstream(box(0, 0, 4, 4))}, tmp_path
    ):
        assert attrs and not any("cell_bounds_m" in a for a in attrs)
    fishnet = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=100_000.0,
        grid_crs="EPSG:3857",
        exact_cell_bounds=True,
    )
    for attrs in _both(
        fishnet, {"region": _make_region_upstream(box(0.5, 0.5, 3.5, 3.5))}, tmp_path
    ):
        assert attrs and not any("cell_bounds_m" in a for a in attrs)


_STRATEGIES = {
    "raster_pixels": {"grid_method": "raster_pixels"},
    "resample": {
        "grid_method": "raster_pixels",
        "value_semantics": "count",
        "resample_m": 100.0,
        "resample_crs": "EPSG:32628",
    },
    "metric_regular": {
        "grid_method": "metric_regular",
        "value_semantics": "count",
        "grid_size_m": 100.0,
        "grid_crs": "EPSG:32628",
    },
    "canonical": {
        "grid_method": "canonical",
        "value_semantics": "count",
        "active_grid_name": "g1_mollweide_100m",
        "dataset_id": "ghs_pop_2023a",
    },
}


@pytest.mark.parametrize("strategy", sorted(_STRATEGIES))
@pytest.mark.parametrize(
    ("transform", "crs", "error"),
    [
        (
            (100.0, 5.0, 456000.0, 5.0, -100.0, 3100300.0),
            "EPSG:32628",
            "rotated/sheared",
        ),
        (
            (100.0, 0.0, 456000.0, 0.0, 100.0, 3100000.0),
            "EPSG:32628",
            "east-positive, north-up",
        ),
        (
            (-100.0, 0.0, 456300.0, 0.0, -100.0, 3100300.0),
            "EPSG:32628",
            "east-positive, north-up",
        ),
        ((100.0, 0.0, 456000.0, 0.0, -100.0, 3100300.0), None, "has no CRS"),
    ],
    ids=["rotated", "south_up", "west_positive", "no_crs"],
)
def test_every_strategy_refuses_a_source_the_lattice_cannot_index(
    tmp_path: Path,
    strategy: str,
    transform: tuple[float, ...],
    crs: str | None,
    error: str,
) -> None:
    """Every strategy runs the one source preflight first, so a raster that is not
    north-up, or has no CRS, fails with its clear error and never later."""
    from rasterio.transform import Affine

    src = tmp_path / "not_north_up.tif"
    with rasterio.open(
        src,
        "w",
        driver="GTiff",
        height=3,
        width=3,
        count=1,
        dtype="float64",
        crs=crs,
        transform=Affine(*transform),
    ) as dst:
        dst.write(np.ones((3, 3)), 1)
    to_4326 = pyproj.Transformer.from_crs(
        "EPSG:32628", "EPSG:4326", always_xy=True
    ).transform
    footprint = box(456000.0, 3100000.0, 456300.0, 3100300.0)
    params = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        validate_as_cog=False,
        **_STRATEGIES[strategy],
    )
    region = _make_region_upstream(shapely.ops.transform(to_4326, footprint))
    with pytest.raises(ValueError, match=error):
        RasterGridLoader().derive_columnar(
            _make_ctx(params.model_dump(), tmp_path), {"region": region}
        )


def test_the_bounds_are_not_stamped_unless_asked_and_the_dump_says_nothing(
    tmp_path: Path,
) -> None:
    plain = _resample_params(tmp_path / "x.tif")
    assert "exact_cell_bounds" not in plain.model_dump()
    asked = _resample_params(tmp_path / "x.tif", exact_cell_bounds=True)
    assert asked.model_dump()["exact_cell_bounds"] is True
    assert RasterGridLoaderParams.model_validate(asked.model_dump()) == asked


# ---------------------------------------------------------------------------
# The densities test against them
# ---------------------------------------------------------------------------


def _cell(box_m: list[float], crs: str | None, footprint_shift_m: float = 0.0) -> Any:
    to_4326 = pyproj.Transformer.from_crs(
        "EPSG:32628", "EPSG:4326", always_xy=True
    ).transform
    moved = box(
        box_m[0], box_m[1] + footprint_shift_m, box_m[2], box_m[3] + footprint_shift_m
    )
    attrs: dict[str, Any] = (
        {} if crs is None else {"cell_bounds_m": box_m, "cell_bounds_crs": crs}
    )
    return SimpleNamespace(
        id=uuid4(),
        type_slug="grid_cell",
        geometry_wkb_hex=shapely.to_wkb(
            shapely.ops.transform(to_4326, moved), hex=True
        ),
        attributes_json=attrs,
    )


A = [456000.0, 3100000.0, 456100.0, 3100100.0]
B = [456000.0, 3100100.0, 456100.0, 3100200.0]


def test_a_node_a_millimetre_below_an_edge_is_in_the_cell_below_by_the_exact_box_only() -> (
    None
):
    """The stored footprints carry the projection's round trip (here a millimetre and a
    half, moving both cells south); the exact boxes do not. The node is 0.7 mm below the
    edge between A (below) and B (above)."""
    cells = [_cell(A, "EPSG:32628", -1.5e-3), _cell(B, "EPSG:32628", -1.5e-3)]
    node = shapely.Point(456050.0, 3100099.9993)
    exact = cell_polygons(
        cells, grid_cells_crs="EPSG:4326", network_crs="EPSG:32628", exact_bounds=True
    )
    footprint = cell_polygons(
        cells, grid_cells_crs="EPSG:4326", network_crs="EPSG:32628", exact_bounds=False
    )
    assert [bool(shapely.intersects(p, node)) for p in exact] == [True, False]
    # the footprints have both moved 1.5 mm south: A no longer reaches the node, B does
    assert [bool(shapely.intersects(p, node)) for p in footprint] == [False, True]
    assert shapely.equals_exact(exact[0], box(*A), 0.0) and shapely.equals_exact(
        exact[1], box(*B), 0.0
    )


def test_a_cell_with_a_crs_but_no_box_is_not_a_box_either() -> None:
    cells = [_cell(A, "EPSG:32628"), _cell(B, None)]
    cells[1].attributes_json = {"cell_bounds_crs": "EPSG:32628"}
    polygons = cell_polygons(
        cells, grid_cells_crs="EPSG:4326", network_crs="EPSG:32628", exact_bounds=True
    )
    assert not bool(shapely.equals_exact(polygons[0], box(*A), 0.0))  # the footprints


def test_a_fishnet_over_a_projected_raster_carries_no_bounds(tmp_path: Path) -> None:
    """Its rows and columns are the fishnet's, not the raster's pixels'."""
    src, region = _projected_raster_and_region(tmp_path)
    params = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=50.0,
        grid_crs="EPSG:32628",
        exact_cell_bounds=True,
    )
    for attrs in _both(params, {"region": _make_region_upstream(region)}, tmp_path):
        assert attrs and not any("cell_bounds_m" in a for a in attrs)


def test_without_exact_bounds_or_in_another_crs_or_for_one_missing_cell_the_footprints_are_used() -> (
    None
):
    plain = [_cell(A, "EPSG:32628"), _cell(B, "EPSG:32628")]
    off = cell_polygons(
        plain, grid_cells_crs="EPSG:4326", network_crs="EPSG:32628", exact_bounds=False
    )
    for polygons in (
        cell_polygons(
            [_cell(A, "EPSG:32629"), _cell(B, "EPSG:32629")],
            grid_cells_crs="EPSG:4326",
            network_crs="EPSG:32628",
            exact_bounds=True,
        ),
        cell_polygons(
            [_cell(A, "EPSG:32628"), _cell(B, None)],
            grid_cells_crs="EPSG:4326",
            network_crs="EPSG:32628",
            exact_bounds=True,
        ),
    ):
        assert not shapely.equals_exact(
            polygons[0], box(*A), 0.0
        )  # reprojected, not the box
        assert shapely.equals_exact(polygons[0], off[0], 1e-9)


def test_the_same_crs_by_another_name_counts_as_the_same() -> None:
    cells = [_cell(A, "EPSG:32628"), _cell(B, "EPSG:32628")]
    polygons = cell_polygons(
        cells, grid_cells_crs="EPSG:4326", network_crs="epsg:32628", exact_bounds=True
    )
    assert shapely.equals_exact(polygons[0], box(*A), 0.0)


def test_only_legacy_v4_16_places_nodes_by_the_exact_box() -> None:
    assert {
        v: resolve_methodology(v).cell_bounds
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {
        "legacy_v0": "footprint",
        "v1": "footprint",
        "legacy_v4_16": "lattice",
    }


def test_the_density_producer_places_nodes_by_the_box_only_under_the_methodology_that_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kernel hands the methodology's choice to the density pass (stubbed here)."""
    seen: list[bool] = []

    def spy(*_a: Any, exact_cell_bounds: bool = False, **_k: Any) -> dict[Any, Any]:
        seen.append(exact_cell_bounds)
        return {}

    monkeypatch.setattr(accessibility, "_prepare_routing", lambda *_a, **_k: object())
    monkeypatch.setattr(accessibility, "_density_per_sample", spy)
    params = accessibility.DensityProducerParams()
    for version in ("legacy_v0", "v1", "legacy_v4_16"):
        ctx = SimpleNamespace(
            methodology=resolve_methodology(version), shared_artifacts=None
        )
        accessibility._density_kernel(  # noqa: SLF001
            {"grid_cells": [], "pop": {}}, params, "population", ctx
        )
    assert seen == [False, False, True]
