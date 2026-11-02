"""Tier 2 — the analysis region's area in the metric CRS (``region_area="planar"``, S4.3).

Legacy GHSCI measures its study region as ``ST_Area(geom) / 10^6`` in the project CRS
(``_04``), and divides its population and its intersection count by that. ghsci has measured
the polygon on the WGS84 ellipsoid. Under ``legacy_v4_16`` the region loader stamps the
planar area it measures from the polygon it stores, in the CRS the buffer is drawn in
(``planar_area_km2``, ``planar_area_crs``), and the region kernels read it; every other
methodology keeps the geodesic area, and every project that does not ask keeps its loader
parameters and fingerprint byte for byte.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import shapely
import shapely.geometry as sg
import shapely.ops
import shapely.wkb
from pyproj import Transformer

from ghsci.indicators.builtins.city_profile import (
    IntersectionCountParams,
    compute_region_area_sqkm,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.region import (
    REGION_BUFFERED_SOURCE_RECORD_REF,
    REGION_SOURCE_RECORD_REF,
    RegionLoader,
    RegionLoaderParams,
)
from ghsci.roi import BoundsSpec
from ghsci.roi._geometry import geodesic_area_km2, planar_area_km2
from tests.unit.test_indicator_covariates import (
    _ctx,
    _feat,
    _intersection_graph,
    _network_sentinel,
    compute_intersections_per_sqkm,
    compute_pop_per_sqkm,
)
from tests.unit.test_region_loader_unit import _make_ctx

pytestmark = pytest.mark.unit

_METRIC_CRS = "EPSG:32633"
_PROJECT_CRS = "EPSG:3035"
_BBOX = (12.0, 44.0, 12.01, 44.01)
_TO_METRIC = Transformer.from_crs("EPSG:4326", _METRIC_CRS, always_xy=True)


def _params(crs: str = _METRIC_CRS, **extra: Any) -> RegionLoaderParams:
    return RegionLoaderParams(
        kind="bounds",
        bounds=BoundsSpec(bbox=_BBOX),
        feature_type_id="00000000-0000-0000-0000-0000000000a1",
        buffer_crs=crs,
        **extra,
    )


# ---------------------------------------------------------------------------
# The geometry
# ---------------------------------------------------------------------------


def test_the_planar_area_is_the_area_of_the_polygon_in_the_metric_crs() -> None:
    polygon = sg.box(*_BBOX)
    area, crs = planar_area_km2(polygon, _METRIC_CRS)
    assert crs == _METRIC_CRS
    assert area == shapely.ops.transform(_TO_METRIC.transform, polygon).area / 1e6
    # a UTM zone's scale is not 1: the ellipsoid says something else, by about a part in a thousand
    assert area != geodesic_area_km2(polygon)
    assert abs(area / geodesic_area_km2(polygon) - 1) < 2e-3


def test_without_a_metric_crs_the_zone_is_picked_from_the_region() -> None:
    area, crs = planar_area_km2(sg.box(*_BBOX))
    assert crs in {"EPSG:32632", "EPSG:32633"}
    assert area == planar_area_km2(sg.box(*_BBOX), crs)[0]


# ---------------------------------------------------------------------------
# The loader
# ---------------------------------------------------------------------------


def test_the_parameter_is_never_dumped_while_it_is_off() -> None:
    """A dump that gained a key would change every project's stored region parameters
    and, with them, its ingestion key."""
    off = _params()
    assert "planar_area" not in off.model_dump()
    assert "planar_area" not in off.model_dump(mode="json")
    assert _params(planar_area=False).model_dump() == off.model_dump()
    assert _params(planar_area=True).model_dump()["planar_area"] is True


def test_the_parameter_is_part_of_the_fingerprint_only_when_set() -> None:
    absent = _params().model_dump()
    fingerprint = RegionLoader.source_fingerprint
    assert fingerprint(absent) == fingerprint({**absent, "planar_area": False})
    assert fingerprint(absent) != fingerprint({**absent, "planar_area": True})
    # what this bounds region fingerprinted to before the parameter existed
    assert fingerprint(absent) == (
        "c81e97b3c007928342227f7fe10b1e490a805f50ee12baaff21ba441cc0429cf"
    )


@pytest.mark.parametrize("buffer_m", [1600.0, 0.0])
def test_the_loader_stamps_the_analysis_region_only_when_asked(
    tmp_path: Path, buffer_m: float
) -> None:
    def derive(**extra: Any) -> dict[str, Any]:
        # a CRS the auto-picked UTM zone is not, so the one asked for is the one used
        params = _params(_PROJECT_CRS, buffer_m=buffer_m, **extra)
        batch = RegionLoader().derive(
            _make_ctx(params.model_dump(), tmp_path), upstreams={}
        )
        return {f.source_record_ref: f for f in batch.features}

    on = derive(planar_area=True)
    expected, crs = planar_area_km2(sg.box(*_BBOX), _PROJECT_CRS)
    assert crs == _PROJECT_CRS != planar_area_km2(sg.box(*_BBOX))[1]
    attrs = on[REGION_SOURCE_RECORD_REF].attributes_json
    assert (attrs["planar_area_km2"], attrs["planar_area_crs"]) == (expected, crs)
    # the buffered acquisition region is not the city: it carries no area
    if buffer_m > 0:
        assert (
            "planar_area_km2"
            not in on[REGION_BUFFERED_SOURCE_RECORD_REF].attributes_json
        )
    off = derive()
    assert "planar_area_km2" not in off[REGION_SOURCE_RECORD_REF].attributes_json
    assert "planar_area_crs" not in off[REGION_SOURCE_RECORD_REF].attributes_json


# ---------------------------------------------------------------------------
# The kernels
# ---------------------------------------------------------------------------

PLANAR = 1.2345  # km², deliberately unlike either area of the box below


def _region(*, stamped: bool = True) -> Any:
    attrs = (
        {"planar_area_km2": PLANAR, "planar_area_crs": _METRIC_CRS} if stamped else {}
    )
    return _feat(
        "region",
        sg.box(0.0, 0.0, 0.002, 0.002),
        attrs=attrs,
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )


def _geodesic(region: Any) -> float:
    return geodesic_area_km2(shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex)))


def _area_row(version: str | None, region: Any) -> Any:
    ctx = None if version is None else _ctx(version)
    (row,) = compute_region_area_sqkm(ctx, {"region": [region]}, None)
    return row


def test_the_legacy_methodology_reads_the_stamped_area_and_says_where_it_was_measured() -> (
    None
):
    row = _area_row("legacy_v4_16", _region())
    assert row.value == PLANAR
    assert row.lineage_json == {
        "method": "planar_area_in_metric_crs",
        "area_crs": _METRIC_CRS,
    }


@pytest.mark.parametrize("version", ["legacy_v0", "v1", None])
def test_every_other_methodology_measures_on_the_ellipsoid_whatever_is_stamped(
    version: str | None,
) -> None:
    region = _region()
    row = _area_row(version, region)
    assert row.value == _geodesic(region)
    assert row.lineage_json == {"method": "geodesic_area_via_pyproj_Geod_WGS84"}


def test_a_region_stored_before_the_methodology_asked_falls_back_and_says_so() -> None:
    region = _region(stamped=False)
    row = _area_row("legacy_v4_16", region)
    assert row.value == _geodesic(region)
    assert row.lineage_json == {"method": "geodesic_area_via_pyproj_Geod_WGS84"}


def test_the_city_population_density_divides_by_the_planar_area() -> None:
    region = _region()
    cell = "c0"
    inputs = {
        "region": [region],
        "pop": {cell: 1000.0},
        "cell_overlap": {region.id: {cell: 1.0}},
    }
    (row,) = compute_pop_per_sqkm(_ctx("legacy_v4_16"), inputs, None)
    # legacy stores the density as a whole number
    assert row.value == float(round(1000.0 / PLANAR))
    # The density divides by the stored area; the area's row says how it was measured.
    area = _area_row("legacy_v4_16", region)
    assert area.lineage_json["method"] == "planar_area_in_metric_crs"
    (own,) = compute_pop_per_sqkm(_ctx("legacy_v0"), inputs, None)
    assert own.value == pytest.approx(1000.0 / _geodesic(region))
    own_area = _area_row("legacy_v0", region)
    assert own_area.lineage_json["method"] == "geodesic_area_via_pyproj_Geod_WGS84"


def test_the_city_intersection_density_divides_by_the_planar_area(
    tmp_path: Path,
) -> None:
    sentinel = _network_sentinel(_intersection_graph(), tmp_path)
    region = _region()
    cell = _feat("grid_cell", sg.box(0.0, 0.0, 0.002, 0.002))
    inputs = {
        "region": [region],
        "network": [sentinel],
        "grid_cells": [cell],
        "cell_overlap": {region.id: {cell.id: 1.0}},
    }
    params = IntersectionCountParams(intersection_count_tolerance_m=None)
    legacy = SimpleNamespace(
        methodology=resolve_methodology("legacy_v4_16"), shared_artifacts=None
    )
    own_ctx = SimpleNamespace(
        methodology=resolve_methodology("legacy_v0"), shared_artifacts=None
    )
    (row,) = compute_intersections_per_sqkm(legacy, inputs, params)
    assert row.value == 1 / PLANAR
    # The density divides by the stored area; the area's row says how it was measured.
    (area,) = compute_region_area_sqkm(legacy, {"region": [region]}, None)
    assert area.lineage_json["method"] == "planar_area_in_metric_crs"
    assert area.lineage_json["area_crs"] == _METRIC_CRS
    (own,) = compute_intersections_per_sqkm(own_ctx, inputs, params)
    assert own.value == pytest.approx(1 / _geodesic(region))


def test_only_legacy_v4_16_asks_for_the_planar_area() -> None:
    assert {
        v: resolve_methodology(v).region_area
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {"legacy_v0": "geodesic", "v1": "geodesic", "legacy_v4_16": "planar"}
