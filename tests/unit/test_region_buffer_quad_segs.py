"""Tier 2 — the corner shape of the study region's buffer (``legacy_v4_16``).

Legacy GHSCI buffers its study region with PostGIS ``ST_Buffer``
(``_01_create_study_region.py:202``), which draws 8 segments per quarter circle.
``buffer_polygon`` has always drawn shapely's 16. The two polygons differ only at
the rounded corners (0.12 % of the area in Las Palmas), but the network, the
destinations and the grid cells are cut from that polygon, so its edge decides
which of them exist. ``region_buffer_quad_segs`` on the methodology policy asks for
8; every other methodology, and every project that does not set it, keeps 16 and
keeps its loader parameters and fingerprint byte for byte.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely
import shapely.ops
import shapely.wkb
from pydantic import ValidationError
from pyproj import Transformer
from shapely.geometry import box

from ghsci.loaders.builtins.region import RegionLoader, RegionLoaderParams
from ghsci.orchestration import resolve_apply_args
from ghsci.roi import BoundsSpec
from ghsci.roi._geometry import DEFAULT_BUFFER_QUAD_SEGS, buffer_polygon
from ghsci.storage.ids import ProjectId
from ghsci.testing import (
    make_osm_source,
    make_population_source,
    make_project_config,
)
from tests._support.duckdb_backend import duckdb_backend
from tests.unit.test_region_loader_unit import _make_ctx

# A study region of two parts (an L and a square, EPSG:32633 metres) whose 1600 m
# buffers overlap, and that buffer as legacy's own database computes it:
#   SELECT ST_AsText(ST_Buffer(ST_GeomFromText(<region>, 32633), 1600), 6);
# on PostGIS 3.5.2 / GEOS 3.9.0 (the legacy ``ghscic_postgis`` container), with
# PostGIS's default of 8 segments per quarter circle. 57 vertices.
_REGION_WKT = (
    "MULTIPOLYGON (((500000 4600000, 501000 4600000, 501000 4600400, 500400 4600400, "
    "500400 4601000, 500000 4601000, 500000 4600000)), "
    "((503000 4600200, 503400 4600200, 503400 4600600, 503000 4600600, 503000 4600200)))"
)
_POSTGIS_BUFFER_WKT = (
    "POLYGON((498400 4600000,498400 4601000,498430.743551 4601312.144515,"
    "498521.792748 4601612.293492,498669.64862 4601888.912373,"
    "498868.62915 4602131.37085,499111.087627 4602330.35138,"
    "499387.706508 4602478.207252,499687.855485 4602569.256449,500000 4602600,"
    "500400 4602600,500712.144515 4602569.256449,501012.293492 4602478.207252,"
    "501288.912373 4602330.35138,501531.37085 4602131.37085,"
    "501730.35138 4601888.912373,501785.582401 4601785.582401,"
    "501875.876945 4601737.318961,502111.087627 4601930.35138,"
    "502387.706508 4602078.207252,502687.855485 4602169.256449,503000 4602200,"
    "503400 4602200,503712.144515 4602169.256449,504012.293492 4602078.207252,"
    "504288.912373 4601930.35138,504531.37085 4601731.37085,"
    "504730.35138 4601488.912373,504878.207252 4601212.293492,"
    "504969.256449 4600912.144515,505000 4600600,505000 4600200,"
    "504969.256449 4599887.855485,504878.207252 4599587.706508,"
    "504730.35138 4599311.087627,504531.37085 4599068.62915,"
    "504288.912373 4598869.64862,504012.293492 4598721.792748,"
    "503712.144515 4598630.743551,503400 4598600,503000 4598600,"
    "502687.855485 4598630.743551,502387.706508 4598721.792748,"
    "502124.123055 4598862.681039,501888.912373 4598669.64862,"
    "501612.293492 4598521.792748,501312.144515 4598430.743551,501000 4598400,"
    "500000 4598400,499687.855485 4598430.743551,499387.706508 4598521.792748,"
    "499111.087627 4598669.64862,498868.62915 4598868.62915,"
    "498669.64862 4599111.087627,498521.792748 4599387.706508,"
    "498430.743551 4599687.855485,498400 4600000))"
)
_METRIC_CRS = "EPSG:32633"
_TO_4326 = Transformer.from_crs(_METRIC_CRS, "EPSG:4326", always_xy=True)
_TO_METRIC = Transformer.from_crs("EPSG:4326", _METRIC_CRS, always_xy=True)


# ---------------------------------------------------------------------------
# The geometry
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_eight_segments_is_what_postgis_st_buffer_draws() -> None:
    region = shapely.from_wkt(_REGION_WKT)
    golden = shapely.from_wkt(_POSTGIS_BUFFER_WKT)
    eight = region.buffer(1600.0, quad_segs=8)
    assert (
        shapely.get_num_coordinates(eight) == shapely.get_num_coordinates(golden) == 57
    )
    # The golden is rounded to a micrometre, which is all the area left over.
    assert eight.symmetric_difference(golden).area < 0.01
    assert shapely.hausdorff_distance(eight, golden) < 1e-5
    # The default is another polygon, by far more than that, so this pin can fail.
    sixteen = region.buffer(1600.0, quad_segs=DEFAULT_BUFFER_QUAD_SEGS)
    assert sixteen.symmetric_difference(golden).area > 10_000
    assert shapely.hausdorff_distance(sixteen, golden) > 5.0


@pytest.mark.unit
def test_buffer_polygon_draws_legacys_polygon_when_asked_for_eight_segments() -> None:
    """Through ``buffer_polygon``'s own projection round trip (EPSG:4326 in and out),
    not just shapely: the polygon equals PostGIS's to a millimetre."""
    region_4326 = shapely.ops.transform(
        _TO_4326.transform, shapely.from_wkt(_REGION_WKT)
    )
    golden = shapely.from_wkt(_POSTGIS_BUFFER_WKT)

    eight = shapely.ops.transform(
        _TO_METRIC.transform,
        buffer_polygon(region_4326, 1600.0, crs=_METRIC_CRS, quad_segs=8),
    )
    assert shapely.hausdorff_distance(eight, golden) < 1e-3
    assert abs(eight.area - golden.area) < 0.1

    default = shapely.ops.transform(
        _TO_METRIC.transform, buffer_polygon(region_4326, 1600.0, crs=_METRIC_CRS)
    )
    assert shapely.hausdorff_distance(default, golden) > 5.0


@pytest.mark.unit
def test_the_default_corner_shape_is_sixteen_and_only_the_corners_change() -> None:
    assert DEFAULT_BUFFER_QUAD_SEGS == 16
    region = box(12.0, 44.0, 12.01, 44.01)
    default = buffer_polygon(region, 1600.0, crs=_METRIC_CRS)
    explicit = buffer_polygon(region, 1600.0, crs=_METRIC_CRS, quad_segs=16)
    eight = buffer_polygon(region, 1600.0, crs=_METRIC_CRS, quad_segs=8)
    assert default.equals_exact(explicit, tolerance=0.0)
    # Four corners: 16 (or 8) segments each, so 17 (or 9) vertices, and the ring closes.
    assert shapely.get_num_coordinates(default) == 4 * 17 + 1 == 69
    assert shapely.get_num_coordinates(eight) == 4 * 9 + 1 == 37
    # The straight sides are shared, so the rings differ only where the 8-segment
    # chords sag below the circle: 1600 m x (1 - cos 5.625 degrees) = 7.70 m, at a
    # vertex of the 16-segment ring.
    metric = [shapely.ops.transform(_TO_METRIC.transform, g) for g in (default, eight)]
    assert 7.5 < shapely.hausdorff_distance(*metric) < 7.8


# ---------------------------------------------------------------------------
# The loader parameter
# ---------------------------------------------------------------------------


def _params(**extra: Any) -> RegionLoaderParams:
    return RegionLoaderParams(
        kind="bounds",
        bounds=BoundsSpec(bbox=(12.0, 44.0, 12.01, 44.01)),
        feature_type_id="00000000-0000-0000-0000-0000000000a1",
        buffer_crs=_METRIC_CRS,
        **extra,
    )


@pytest.mark.unit
def test_the_default_corner_shape_is_never_dumped() -> None:
    """A dump that gained a key would change every project's stored region parameters
    and, with them, its ingestion key."""
    default = _params()
    assert default.buffer_quad_segs == DEFAULT_BUFFER_QUAD_SEGS
    assert "buffer_quad_segs" not in default.model_dump()
    assert "buffer_quad_segs" not in default.model_dump(mode="json")
    assert "buffer_quad_segs" not in default.model_dump_json()
    explicit = _params(buffer_quad_segs=16)
    assert explicit.model_dump() == default.model_dump()
    assert explicit.model_dump_json() == default.model_dump_json()
    assert _params(buffer_quad_segs=8).model_dump()["buffer_quad_segs"] == 8
    assert _params(buffer_quad_segs=8).model_dump(mode="json")["buffer_quad_segs"] == 8


@pytest.mark.unit
def test_a_corner_shape_below_one_segment_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _params(buffer_quad_segs=0)


@pytest.mark.unit
def test_the_corner_shape_is_part_of_the_fingerprint() -> None:
    absent = _params().model_dump()
    sixteen = {**absent, "buffer_quad_segs": 16}
    eight = {**absent, "buffer_quad_segs": 8}
    fingerprint = RegionLoader.source_fingerprint
    assert fingerprint(absent) == fingerprint(sixteen) != fingerprint(eight)
    # What this bounds region fingerprinted to before the corner shape existed
    # (computed on 2888ccc7): a project that does not set it must not move.
    assert fingerprint(absent) == (
        "c81e97b3c007928342227f7fe10b1e490a805f50ee12baaff21ba441cc0429cf"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("extra", "n_coordinates", "recorded"),
    [
        ({}, 69, None),
        ({"buffer_quad_segs": 16}, 69, None),
        ({"buffer_quad_segs": 8}, 37, 8),
    ],
)
def test_the_region_loader_draws_the_buffer_with_the_requested_corners(
    tmp_path: Path, extra: dict[str, Any], n_coordinates: int, recorded: int | None
) -> None:
    params = _params(**extra)
    batch = RegionLoader().derive(
        _make_ctx(params.model_dump(), tmp_path), upstreams={}
    )
    analysis, buffered = batch.features
    assert "buffer_quad_segs" not in analysis.attributes_json
    polygon = shapely.wkb.loads(bytes.fromhex(buffered.geometry_wkb_hex))
    assert shapely.get_num_coordinates(polygon) == n_coordinates
    # Lineage says so when the corners are not the default, and says nothing otherwise.
    assert ("buffer_quad_segs" in buffered.attributes_json) == (recorded is not None)
    assert buffered.attributes_json.get("buffer_quad_segs") == recorded
    assert buffered.attributes_json["buffer_m"] == 1600.0


# ---------------------------------------------------------------------------
# The resolver
# ---------------------------------------------------------------------------


@pytest.fixture
def project_backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as db:
        yield db.open_project_backend(ProjectId(uuid4()))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("methodology", "quad_segs"),
    [("legacy_v0", None), ("v1", None), ("legacy_v4_16", 8)],
)
@pytest.mark.parametrize("buffer_m", [1600.0, 0.0])
def test_the_resolver_forwards_the_corner_shape_only_where_a_methodology_sets_it(
    project_backend: Any, methodology: str, quad_segs: int | None, buffer_m: float
) -> None:
    """``legacy_v0`` and ``v1`` hand the region loader the params they always did;
    ``legacy_v4_16`` adds the corner shape, and only when there is a buffer to draw, and
    asks for the region's planar area (S4.3), which needs the metric CRS buffer or not."""
    cfg = make_project_config(
        osm=make_osm_source(),
        population=make_population_source(
            params={"source_path": "pop.tif", "validate_as_cog": False}
        ),
        methodology=methodology,
        buffer_m=buffer_m,
    )
    region = resolve_apply_args(cfg, project_backend).params_by_role["region"]
    expected: dict[str, Any] = {
        "bounds": {"bbox": [0.0, 0.0, 0.5, 0.5]},
        "buffer_m": buffer_m,
        "kind": "bounds",
    }
    if buffer_m > 0 or methodology == "legacy_v4_16":
        expected["buffer_crs"] = _METRIC_CRS
    if methodology == "legacy_v4_16":
        expected["planar_area"] = True
    if buffer_m > 0 and quad_segs is not None:
        expected["buffer_quad_segs"] = quad_segs
    assert {k: v for k, v in region.items() if k != "feature_type_id"} == expected
