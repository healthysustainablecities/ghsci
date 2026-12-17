"""Tier 2 — which grid cells are analysed (``grid_cell_min_inside``).

Legacy GHSCI summarises a grid cell only when at least a tenth of its planar area lies
inside the study region (``_12_aggregation``). The grid loader measures that share in the
CRS the grid was built in (``analysis_region_planar_fraction``); the indicator worker drops
the cells under the methodology's share from every grid-cell indicator, and the regional
figures, which take the cells that have a value, follow. These tests pin the measure, the
stamp, the rows that go and the methodologies that ask.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pyproj
import pytest
import shapely
import shapely.ops
from shapely.geometry import box

from ghsci.indicators._analysed_cells import (
    PLANAR_FRACTION_ATTRIBUTE as INDICATORS_KEY,
)
from ghsci.indicators._analysed_cells import analysed_cell_ids, restrict_to_cells
from ghsci.indicators.idl import IndicatorResultBatch, IndicatorResultRow
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins._raster_grid_membership import (
    PLANAR_FRACTION_ATTRIBUTE,
    planar_fractions,
    stamp_planar_fractions,
)
from ghsci.loaders.builtins.raster_grid import RasterGridLoader, RasterGridLoaderParams
from ghsci.roi._geometry import resolve_metric_crs
from tests.unit.test_raster_grid_loader import (
    _make_ctx,
    _make_region_upstream,
    _make_region_upstream_with_refs,
    _make_synthetic_raster,
    _mollweide_counts,
    _mollweide_regions,
    _resample_params,
)

pytestmark = pytest.mark.unit

UTM = "EPSG:32628"
TO_4326 = pyproj.Transformer.from_crs(UTM, "EPSG:4326", always_xy=True).transform
TO_UTM = pyproj.Transformer.from_crs("EPSG:4326", UTM, always_xy=True).transform
X0, Y0 = 450_000.0, 3_100_000.0


def _lattice(n: int) -> list[Any]:
    """``n`` 100 m cells in a row, straight-sided in UTM, as shapely polygons in 4326."""
    return [
        shapely.ops.transform(
            TO_4326, box(X0 + 100 * i, Y0, X0 + 100 * (i + 1), Y0 + 100)
        )
        for i in range(n)
    ]


def _wkb(cells: list[Any]) -> list[bytes]:
    return [bytes(shapely.to_wkb(c)) for c in cells]


# ---------------------------------------------------------------------------
# The measure
# ---------------------------------------------------------------------------


def test_the_planar_share_of_a_cell_is_the_ratio_of_areas_in_the_grids_crs() -> None:
    cells = _lattice(4)
    # A region whose east edge cuts cell 2 at 7 % and whose far side takes in cells 0 and 1.
    region_utm = box(X0 - 500, Y0 - 500, X0 + 207, Y0 + 500)
    region = shapely.ops.transform(TO_4326, region_utm)
    geodesic = [1.0, 1.0, 0.07, 0.0]
    got = planar_fractions(_wkb(cells), geodesic, region, UTM)
    assert got[0] == 1.0 and got[1] == 1.0 and got[3] == 0.0
    assert got[2] == pytest.approx(0.07, abs=1e-9)


def test_a_diagonal_cut_and_the_crs_it_is_measured_in() -> None:
    """The same cell, region and 4326 coordinates read differently in another projection:
    a cell that is a box in UTM is not one in Web Mercator. That is why the grid is measured
    in its own CRS and not in whichever one is at hand."""
    cell = _lattice(1)
    region = shapely.ops.transform(
        TO_4326,
        shapely.Polygon(
            [
                (X0 - 50, Y0 - 50),
                (X0 + 160, Y0 - 50),
                (X0 - 50, Y0 + 107),
            ]
        ),
    )
    utm = planar_fractions(_wkb(cell), [0.5], region, UTM)[0]
    expected = (
        shapely.Polygon([(X0 - 50, Y0 - 50), (X0 + 160, Y0 - 50), (X0 - 50, Y0 + 107)])
        .intersection(box(X0, Y0, X0 + 100, Y0 + 100))
        .area
        / 10_000.0
    )
    assert utm == pytest.approx(expected, abs=1e-9)
    mercator = planar_fractions(_wkb(cell), [0.5], region, "EPSG:3857")[0]
    assert abs(mercator - utm) > 1e-6


def test_only_the_cells_the_boundary_cuts_are_measured() -> None:
    """A cell wholly inside reads 1 and one outside 0 from the geodesic share, without
    an intersection: the geometry of those two is never read."""
    garbage = [b"not a geometry", b"not a geometry"]
    got = planar_fractions(garbage, [1.0, 0.0], box(0, 0, 1, 1), UTM)
    assert list(got) == [1.0, 0.0]


def test_the_stamp_is_added_to_each_cells_attributes_and_nothing_else_changes() -> None:
    cells = _lattice(2)
    region = shapely.ops.transform(TO_4326, box(X0 - 10, Y0 - 10, X0 + 130, Y0 + 200))
    attributes = [
        {"analysis_region_area_fraction": 1.0, "area_km2": 0.01},
        {"analysis_region_area_fraction": 0.3, "area_km2": 0.01},
    ]
    stamp_planar_fractions(attributes, _wkb(cells), region, UTM)
    assert attributes[0] == {
        "analysis_region_area_fraction": 1.0,
        "area_km2": 0.01,
        PLANAR_FRACTION_ATTRIBUTE: 1.0,
    }
    assert attributes[1][PLANAR_FRACTION_ATTRIBUTE] == pytest.approx(0.3, abs=1e-9)
    assert attributes[1]["area_km2"] == 0.01


def test_the_loader_and_the_indicators_name_the_attribute_alike() -> None:
    assert (
        INDICATORS_KEY == PLANAR_FRACTION_ATTRIBUTE == "analysis_region_planar_fraction"
    )


# ---------------------------------------------------------------------------
# The loader stamps what the planar ratio of its own lattice is
# ---------------------------------------------------------------------------


def _legacy_grid_batches(tmp_path: Path, *, stamp: bool) -> tuple[Any, Any, Any, Any]:
    src_tif = tmp_path / "pop_54009.tif"
    _mollweide_counts(src_tif)
    buffered, analysis = _mollweide_regions()
    params = _resample_params(src_tif, analysis_planar_fraction=stamp)
    upstream, _ = _make_region_upstream_with_refs(
        {"project_region_buffered": buffered, "project_region": analysis}
    )
    region = {"region": upstream}
    params_dict = params.model_dump() | {
        "region_record_ref": "project_region_buffered",
        "analysis_region_record_ref": "project_region",
    }
    rows = RasterGridLoader().derive(_make_ctx(params_dict, tmp_path), region)
    columnar = RasterGridLoader().derive_columnar(
        _make_ctx(params_dict, tmp_path), region
    )
    return rows, columnar, buffered, analysis


def test_each_cell_of_the_legacy_grid_carries_its_planar_share_in_the_project_crs(
    tmp_path: Path,
) -> None:
    rows, columnar, _, analysis = _legacy_grid_batches(tmp_path, stamp=True)
    analysis_utm = shapely.ops.transform(TO_UTM, analysis)
    stamped = {
        f.source_record_ref: f.attributes_json[PLANAR_FRACTION_ATTRIBUTE]
        for f in rows.features
    }
    assert {
        ref: attrs[PLANAR_FRACTION_ATTRIBUTE]
        for ref, attrs in zip(
            columnar.features.source_record_ref,
            columnar.features.attributes_json,
            strict=True,
        )
    } == stamped
    # Independent measure: each stored footprint, put back in UTM, against the region.
    checked = 0
    for feature in rows.features:
        cell = shapely.ops.transform(
            TO_UTM, shapely.from_wkb(bytes.fromhex(feature.geometry_wkb_hex))
        )
        expected = cell.intersection(analysis_utm).area / cell.area
        assert stamped[feature.source_record_ref] == pytest.approx(expected, abs=1e-6)
        checked += 1
    assert checked > 100
    values = np.array(list(stamped.values()))
    assert (values == 1.0).any() and (values == 0.0).any()
    assert ((values > 0.0) & (values < 1.0)).sum() > 10
    # the geodesic share stays as it was
    assert all(
        "analysis_region_area_fraction" in f.attributes_json for f in rows.features
    )


def test_native_pixels_are_measured_in_the_source_rasters_own_crs(
    tmp_path: Path,
) -> None:
    """A raster a project supplies already resampled into its CRS (legacy's chain writes
    one) has no ``resample_crs``: its pixels are boxes in the raster's CRS, not in the
    region's UTM zone, and the share is measured there."""
    crs = "EPSG:32629"  # not the zone Las Palmas (28) is in: the raster's CRS must win
    to_raster = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform
    to_4326 = pyproj.Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform
    x, y = to_raster(-15.43, 28.12)
    origin = (round(x, -2), round(y, -2) + 600.0)
    src = tmp_path / "utm29.tif"
    _make_synthetic_raster(
        src,
        pixels=np.full((6, 6), 5.0),
        origin=origin,
        pixel_size=100.0,
        crs=crs,
    )
    lattice = box(origin[0], origin[1] - 600.0, origin[0] + 600.0, origin[1])
    region_raster = lattice.intersection(
        shapely.Point(origin[0] + 290.0, origin[1] - 310.0).buffer(262.0)
    )
    region = shapely.ops.transform(to_4326, region_raster)
    params = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="raster_pixels",
        nodata_policy="zero",
        validate_as_cog=False,
        analysis_planar_fraction=True,
    )
    upstream = {"region": _make_region_upstream(region)}
    batch = RasterGridLoader().derive_columnar(
        _make_ctx(params.model_dump(), tmp_path), upstream
    )
    cut = 0
    for attrs, wkb in zip(
        batch.features.attributes_json, batch.features.geometry_wkb, strict=True
    ):
        cell = shapely.ops.transform(to_raster, shapely.from_wkb(wkb))
        expected = cell.intersection(region_raster).area / cell.area
        assert attrs[PLANAR_FRACTION_ATTRIBUTE] == pytest.approx(expected, abs=1e-9)
        cut += 0.0 < attrs[PLANAR_FRACTION_ATTRIBUTE] < 1.0
    assert cut >= 4


def test_a_fishnets_planar_share_is_measured_in_the_crs_its_cells_are_built_in(
    tmp_path: Path,
) -> None:
    """With no ``grid_crs`` the fishnet takes the acquisition region's UTM zone. The
    study area inside it can have its centroid in the next zone: the cells are not
    square there, so the share is the fishnet's, never that zone's."""
    region = box(5.9, 45.0, 6.5, 45.3)  # centroid 6.2 E: zone 32
    analysis = shapely.Polygon([(5.92, 45.02), (6.02, 45.05), (5.93, 45.2)])
    region_crs = resolve_metric_crs(region, None)
    analysis_crs = resolve_metric_crs(analysis, None)
    assert (region_crs, analysis_crs) == ("EPSG:32632", "EPSG:32631")
    src = tmp_path / "pop.tif"
    _make_synthetic_raster(
        src, pixels=np.ones((20, 20)), origin=(5.6, 45.6), pixel_size=0.05
    )
    params = RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="metric_regular",
        grid_size_m=5000.0,
        value_semantics="count",
        nodata_policy="zero",
        validate_as_cog=False,
        region_record_ref="project_region_buffered",
        analysis_region_record_ref="project_region",
        analysis_planar_fraction=True,
    )
    upstream, _ = _make_region_upstream_with_refs(
        {"project_region_buffered": region, "project_region": analysis}
    )
    batch = RasterGridLoader().derive_columnar(
        _make_ctx(params.model_dump(), tmp_path), {"region": upstream}
    )

    attributes = batch.features.attributes_json
    stamped = np.array([a[PLANAR_FRACTION_ATTRIBUTE] for a in attributes])
    shares = [a["analysis_region_area_fraction"] for a in attributes]
    cells = batch.features.geometry_wkb
    assert ((stamped > 0) & (stamped < 1)).sum() >= 3
    np.testing.assert_array_equal(
        stamped, planar_fractions(cells, shares, analysis, region_crs)
    )
    in_the_next_zone = planar_fractions(cells, shares, analysis, analysis_crs)
    assert np.abs(stamped - in_the_next_zone).max() > 1e-6


def test_the_planar_share_is_not_stamped_unless_asked_and_the_dump_says_nothing(
    tmp_path: Path,
) -> None:
    rows, columnar, _, _ = _legacy_grid_batches(tmp_path, stamp=False)
    assert all(
        PLANAR_FRACTION_ATTRIBUTE not in f.attributes_json for f in rows.features
    )
    assert all(
        PLANAR_FRACTION_ATTRIBUTE not in a for a in columnar.features.attributes_json
    )
    plain = _resample_params(tmp_path / "x.tif")
    assert "analysis_planar_fraction" not in plain.model_dump()
    asked = _resample_params(tmp_path / "x.tif", analysis_planar_fraction=True)
    assert asked.model_dump()["analysis_planar_fraction"] is True
    assert RasterGridLoaderParams.model_validate(asked.model_dump()) == asked


# ---------------------------------------------------------------------------
# The worker drops the cells under the share
# ---------------------------------------------------------------------------


def test_a_batch_loses_the_rows_of_cells_that_are_not_analysed() -> None:
    ids = [uuid4() for _ in range(4)]
    batch = IndicatorResultBatch(
        feature_ids=ids,
        values=np.array([10.0, 20.0, 30.0, 40.0]),
        nulls=[False, True, False, False],
        null_lineage_json={"reason": "x"},
    )
    kept = restrict_to_cells(batch, {str(ids[0]), str(ids[1]), str(ids[3])})
    assert list(kept.feature_ids) == [ids[0], ids[1], ids[3]]
    assert list(kept.values) == [10.0, 20.0, 40.0]
    assert list(kept.nulls) == [False, True, False]
    assert kept.null_lineage_json == {"reason": "x"}
    # nothing to drop: the batch itself
    assert restrict_to_cells(batch, {str(i) for i in ids}) is batch
    # and plain lists of values or a batch without nulls
    listy = IndicatorResultBatch(feature_ids=ids, values=[1, 2, 3, 4])
    assert list(restrict_to_cells(listy, {str(ids[2])}).values) == [3]
    assert restrict_to_cells(listy, {str(ids[2])}).nulls is None


def test_rows_lose_the_cells_that_are_not_analysed() -> None:
    ids = [uuid4(), uuid4()]
    rows = [IndicatorResultRow(feature_id=i, value=1.0) for i in ids]
    assert restrict_to_cells(rows, {str(ids[1])}) == [rows[1]]


class _Features:
    def __init__(self, planar: dict[Any, float | None], area: dict[Any, float | None]):
        self._attrs = {
            PLANAR_FRACTION_ATTRIBUTE: planar,
            "analysis_region_area_fraction": area,
        }
        self.calls: list[str] = []

    def list_current_feature_attribute(
        self, *, feature_type_slug: str, attribute_key: str, scenario_id: Any = None
    ) -> dict[Any, float | None]:
        assert feature_type_slug == "grid_cell"
        self.calls.append(attribute_key)
        return self._attrs[attribute_key]


def _backend(planar: dict[Any, float | None], area: dict[Any, float | None]) -> Any:
    return SimpleNamespace(feature=_Features(planar, area))


def test_a_cell_is_analysed_from_a_tenth_inclusive() -> None:
    a, b, c, d = (uuid4() for _ in range(4))
    backend = _backend({a: 0.1, b: 0.0999999, c: 1.0, d: 0.0}, {})
    assert analysed_cell_ids(backend, min_inside=0.1, scenario_id=None) == {
        str(a),
        str(c),
    }
    # the geodesic share is not read while every cell has a planar one
    assert backend.feature.calls == [PLANAR_FRACTION_ATTRIBUTE]


def test_the_geodesic_share_stands_in_for_a_cell_with_no_planar_one() -> None:
    """A cell a scenario adds has the geodesic share its derivation stamps, no planar one."""
    a, b = uuid4(), uuid4()
    backend = _backend({a: 0.5, b: None}, {a: 0.5, b: 0.2})
    assert analysed_cell_ids(backend, min_inside=0.1, scenario_id=None) == {
        str(a),
        str(b),
    }


def test_a_cell_with_no_share_at_all_is_kept_and_the_run_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown is not small: dropping data on no information is the worse mistake."""
    a, b = uuid4(), uuid4()
    with caplog.at_level("WARNING", logger="ghsci.indicators.analysed_cells"):
        got = analysed_cell_ids(
            _backend({a: None, b: 0.01}, {a: None, b: 0.01}),
            min_inside=0.1,
            scenario_id=None,
        )
    assert got == {str(a)}
    assert "1 grid cells have neither" in caplog.text


# ---------------------------------------------------------------------------
# Who asks
# ---------------------------------------------------------------------------


def test_only_legacy_v4_16_analyses_cells_by_their_share_inside() -> None:
    assert {
        v: resolve_methodology(v).grid_cell_min_inside
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {"legacy_v0": None, "v1": None, "legacy_v4_16": 0.1}
