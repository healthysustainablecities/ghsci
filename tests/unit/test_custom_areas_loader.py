"""Tier 2 — ``CustomAreasLoader``: reading a file of polygons, per polygon."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import shapely
from rasterio.transform import from_origin
from shapely import segmentize
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box

from ghsci.loaders._ingestion import params_for_key
from ghsci.loaders.builtins._grid_allocation import population_shares
from ghsci.loaders.builtins.custom_areas import (
    CELL_AREA_SHARES_ATTRIBUTE,
    CELL_PEOPLE_SHARES_ATTRIBUTE,
    CustomAreasLoader,
    CustomAreasLoaderParams,
)
from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.roi._geometry import AnalysisRegionOverlap

pytestmark = pytest.mark.unit

REGION = box(0, 0, 1, 1)


def _write(
    path: Path, geometries: list[Any], crs: str | None = "EPSG:4326", **columns: Any
) -> str:
    gpd.GeoDataFrame(columns, geometry=geometries, crs=crs).to_file(path)
    return str(path)


def _derive(
    source_path: str,
    *,
    region_shape: Any = REGION,
    grid: Any = None,
    **params: Any,
) -> Any:
    if grid is None:
        # The grid always runs first: over a uniform raster by default.
        data = np.ones((10, 10))
        raster = _raster(Path(source_path).parent, data, "default_pop.tif")
        grid = _grid(raster, data, _FOUR_CELLS, region_shape, basis="pixels")
    params.setdefault("population_border_cells", "share")
    ctx = SimpleNamespace(
        params={
            "source_path": source_path,
            "feature_type_id": str(uuid4()),
            **params,
        },
        source_id=uuid4(),
        ingestion_run_id=uuid4(),
        started_at=datetime.now(UTC),
    )
    region = SimpleNamespace(
        applied={
            "features": [
                SimpleNamespace(
                    source_record_ref=REGION_SOURCE_RECORD_REF,
                    geometry_wkb_hex=shapely.to_wkb(region_shape, hex=True),
                )
            ]
        }
    )
    upstreams = {"region": region, "raster_grid": grid}
    return CustomAreasLoader().derive(ctx, upstreams)  # type: ignore[arg-type]


def _shape(feature: Any) -> Any:
    return shapely.from_wkb(feature.geometry_wkb_hex)


def test_one_feature_per_polygon_named_from_the_column(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.5, 1), box(0.5, 0, 1, 1)],
        barrio=["Vegueta", "Triana"],
    )
    batch = _derive(path, name_column="barrio")

    assert [f.name for f in batch.features] == ["Vegueta", "Triana"]
    assert [f.source_record_ref for f in batch.features] == ["area:0", "area:1"]
    assert {f.type_slug for f in batch.features} == {"custom_area"}
    assert batch.relationships == []
    assert batch.details_json == {
        "areas": 2,
        "skipped_no_polygon": 0,
        "skipped_outside_region": 0,
        "file_overlaps": False,
    }


def test_without_a_column_areas_are_numbered_in_file_order(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1), box(0.5, 0, 1, 1)])
    assert [f.name for f in _derive(path).features] == ["Area 1", "Area 2"]


def test_a_blank_name_falls_back_to_its_number(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.5, 1), box(0.5, 0, 1, 1)],
        barrio=["Vegueta", None],
    )
    names = [f.name for f in _derive(path, name_column="barrio").features]
    assert names == ["Vegueta", "Area 2"]


def test_an_area_is_clipped_and_says_how_much_of_it_was_analysed(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path / "a.geojson", [box(0.5, 0, 1.5, 1)])
    [feature] = _derive(path).features

    assert _shape(feature).equals(box(0.5, 0, 1, 1))
    assert feature.attributes_json["analysed_share"] == pytest.approx(0.5)


def test_an_area_inside_the_region_is_fully_analysed(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0.2, 0.2, 0.4, 0.4)])
    [feature] = _derive(path).features
    assert feature.attributes_json["analysed_share"] == pytest.approx(1.0)


def test_a_multi_part_area_stays_one_feature(tmp_path: Path) -> None:
    parts = MultiPolygon([box(0, 0, 0.1, 0.1), box(0.5, 0.5, 0.6, 0.6)])
    [feature] = _derive(_write(tmp_path / "a.geojson", [parts])).features
    assert isinstance(_shape(feature), MultiPolygon)


def test_a_bowtie_is_repaired_rather_than_refused(tmp_path: Path) -> None:
    bowtie = Polygon([(0, 0), (0.5, 0.5), (0.5, 0), (0, 0.5)])
    [feature] = _derive(_write(tmp_path / "a.geojson", [bowtie])).features
    assert _shape(feature).is_valid


def test_a_projected_file_is_stored_in_lon_lat(tmp_path: Path) -> None:
    utm = gpd.GeoSeries([box(0.2, 0.2, 0.8, 0.8)], crs="EPSG:4326").to_crs("EPSG:32631")
    path = _write(tmp_path / "a.gpkg", list(utm), crs="EPSG:32631")
    [feature] = _derive(path).features
    assert _shape(feature).buffer(1e-3).contains(box(0.21, 0.21, 0.79, 0.79))


def test_overlapping_polygons_are_flagged_on_every_area(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.6, 1), box(0.4, 0, 1, 1)])
    batch = _derive(path)
    assert [f.attributes_json["file_overlaps"] for f in batch.features] == [True, True]


def test_small_nested_area_makes_the_file_overlap(tmp_path: Path) -> None:
    """A barrio inside its district overlaps, however small beside the file: its
    overlap is ~1.1 km across, a mean width of ~556 m."""
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.5, 1), box(0.5, 0, 1, 1), box(0.1, 0.1, 0.11, 0.11)],
    )
    assert _derive(path).details_json["file_overlaps"] is True


def test_identical_areas_make_the_file_overlap(tmp_path: Path) -> None:
    """Two identical areas cannot be told apart by geometry, so the seeded draw
    would depend on row order: they overlap, even as thin boxes (mean width
    ~5 m, below the width a real overlap needs)."""
    thin = box(0, 0, 0.00005, 1)
    path = _write(tmp_path / "a.geojson", [thin, thin])
    assert _derive(path).details_json["file_overlaps"] is True


def test_edge_offset_does_not_make_the_file_overlap(tmp_path: Path) -> None:
    """Neighbours digitised ~1 m apart along their shared edge: a strip ~1 m wide,
    however long, is not an overlap."""
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.50001, 1), box(0.5, 0, 1, 1)])
    assert _derive(path).details_json["file_overlaps"] is False


def test_overlap_and_touch_in_one_pair(tmp_path: Path) -> None:
    """A pair that overlaps by a ~33 m square in one place and shares a ~100 km edge
    in another: the width is the square's (~17 m), not one diluted by the edge."""
    neighbour = MultiPolygon([box(0.4997, 0, 0.5003, 0.0003), box(0.5, 0.1, 0.6, 1)])
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1), neighbour])
    assert _derive(path).details_json["file_overlaps"] is True


def test_rows_with_no_polygon_or_outside_the_region_are_counted_not_written(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [
            box(0, 0, 1, 1),
            None,
            Point(0.5, 0.5),
            box(5, 5, 6, 6),
            box(1, 0, 2, 1),  # shares only an edge with the region
        ],
    )
    batch = _derive(path)
    assert [f.source_record_ref for f in batch.features] == ["area:0"]
    assert batch.details_json["skipped_no_polygon"] == 2
    assert batch.details_json["skipped_outside_region"] == 2


def test_the_planar_area_is_stamped_when_the_methodology_asks(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.1, 0.1)])
    [plain] = _derive(path).features
    assert "planar_area_km2" not in plain.attributes_json

    [feature] = _derive(path, planar_area=True, metric_crs="EPSG:32631").features
    assert feature.attributes_json["planar_area_km2"] == pytest.approx(123, rel=0.01)
    assert feature.attributes_json["planar_area_crs"] == "EPSG:32631"


def test_a_file_without_a_coordinate_system_is_read_in_the_source_crs(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path / "a.gpkg", [box(11132, 11132, 22264, 22264)], crs=None)
    assert len(_derive(path, source_crs="EPSG:3857").features) == 1
    with pytest.raises(ValueError, match="CustomAreasLoader: .*under Advanced"):
        _derive(path)


def test_a_file_of_several_layers_is_refused_by_name(tmp_path: Path) -> None:
    path = tmp_path / "a.gpkg"
    frame = gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs="EPSG:4326")
    frame.to_file(path, layer="barrios")
    frame.to_file(path, layer="distritos", mode="a")
    with pytest.raises(ValueError, match="barrios, distritos.*choose the layer"):
        _derive(str(path))


def test_an_unknown_name_column_lists_the_ones_there_are(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], barrio=["Vegueta"])
    with pytest.raises(ValueError, match="no column 'nombre'. It has: barrio"):
        _derive(path, name_column="nombre")


def test_a_file_of_points_is_refused(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson", [Point(0.5, 0.5), LineString([(0, 0), (1, 1)])]
    )
    with pytest.raises(ValueError, match="no polygons"):
        _derive(path)


def test_a_file_that_misses_the_region_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(5, 5, 6, 6)])
    with pytest.raises(ValueError, match="no area touches the study region"):
        _derive(path)


def test_the_fingerprint_follows_the_bytes_not_the_path(tmp_path: Path) -> None:
    first = tmp_path / "staged-1.geojson"
    copy = tmp_path / "staged-2.geojson"
    _write(first, [box(0, 0, 1, 1)])
    copy.write_bytes(first.read_bytes())
    changed = _write(tmp_path / "changed.geojson", [box(0, 0, 0.5, 1)])

    def fingerprint(path: Any) -> str:
        return CustomAreasLoader.source_fingerprint({"source_path": str(path)})

    assert fingerprint(first) == fingerprint(copy)
    assert fingerprint(first) != fingerprint(changed)


def test_the_file_is_in_the_raw_inventory(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)])
    [report] = CustomAreasLoader.external_file_reports({"source_path": path})
    assert report.path == Path(path)
    assert report.format == "geojson"


def test_params_are_strict() -> None:
    with pytest.raises(ValueError):
        CustomAreasLoaderParams.model_validate(
            {
                "source_path": "a.gpkg",
                "feature_type_id": "x",
                "population_border_cells": "share",
                "clip": False,
            }
        )


# ---- Each area's cell shares, measured as the region's are (ADR 0021) --------------

# 10 x 10 pixels of 0.01 degrees over (0, 0)-(0.1, 0.1); a coarse cell is 5 x 5 pixels.
_PIXEL = 0.01


def _raster(tmp_path: Path, data: Any, name: str = "pop.tif") -> Path:
    path = tmp_path / name
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(0.0, 0.1, _PIXEL, _PIXEL),
        nodata=-200.0,
    ) as dst:
        dst.write(np.asarray(data, dtype="float32"), 1)
    return path


def _population(path: Path) -> dict[str, Any]:
    return {
        "source_path": str(path),
        "feature_type_id": str(uuid4()),
        "attribute_key": "population_total",
        "unit": "people",
    }


def _cell(x0: float, y0: float, size: float) -> Any:
    # Densified like the stored cell footprints.
    return segmentize(box(x0, y0, x0 + size, y0 + size), 0.001)


def _cell_people(data: Any, cell: Any) -> float:
    """The cell's pixels summed: the value the grid stores for a cell on whole pixels."""
    x0, y0, x1, y1 = cell.bounds
    rows = slice(round((0.1 - y1) / _PIXEL), round((0.1 - y0) / _PIXEL))
    cols = slice(round(x0 / _PIXEL), round(x1 / _PIXEL))
    return float(np.asarray(data, dtype="float64")[rows, cols].sum())


def _grid(raster: Path, data: Any, cells: list[Any], region: Any, *, basis: str) -> Any:
    """A ``raster_grid`` upstream as the grid loader leaves it: each cell's region
    share measured by the grid's own call (``_raster_grid_canonical``)."""
    people = [_cell_people(data, cell) for cell in cells]
    overlap = AnalysisRegionOverlap(region)
    fractions, _ = overlap.evaluate(cells)
    if basis == "area":
        shares = list(fractions)
    else:
        with rasterio.open(raster) as src:
            shares = population_shares(
                cells,
                fractions,
                people,
                boundary_4326=overlap.region,
                src=src,
                params=RasterGridLoaderParams.model_validate(_population(raster)),
            )
    features, observations = [], []
    for cell, value, fraction, share in zip(
        cells, people, fractions, shares, strict=True
    ):
        cell_id = uuid4()
        features.append(
            SimpleNamespace(
                id=cell_id,
                type_slug="grid_cell",
                geometry_wkb_hex=shapely.to_wkb(cell, hex=True),
                attributes_json={
                    "analysis_region_overlap_fraction": share,
                    "analysis_region_area_fraction": fraction,
                    "population_share_basis": basis,
                },
            )
        )
        observations.append(
            SimpleNamespace(
                feature_id=cell_id,
                attribute_key="population_total",
                value_numeric=value,
            )
        )
    return SimpleNamespace(
        applied={"features": features, "observations": observations},
        # As the runner leaves them: the grid's params as resolved in this apply
        # and the digest of the raster they name.
        params=_population(raster),
        source_content_sha256=f"sha256-of-{raster.name}",
    )


_FOUR_CELLS = [_cell(x, y, 0.05) for y in (0.0, 0.05) for x in (0.0, 0.05)]


@pytest.mark.parametrize("basis", ["pixels", "area"])
def test_tiling_areas_shares_add_up_to_region_shares(
    tmp_path: Path, basis: str
) -> None:
    data = 1.0 + np.arange(100, dtype="float64").reshape(10, 10)
    raster = _raster(tmp_path, data)
    # Every cell straddles the region's edge, and the split crosses two of them.
    # Densified like a real boundary file: where an area's edge meets the region's,
    # the clip adds a vertex on the region's edge, and a straight lon/lat edge 9 km
    # long measured as one geodesic or as two differs by 1.6e-9 of the cell.
    region = segmentize(
        Polygon([(0.013, 0.006), (0.094, 0.011), (0.087, 0.093), (0.008, 0.081)]),
        0.001,
    )
    grid = _grid(raster, data, _FOUR_CELLS, region, basis=basis)
    path = _write(tmp_path / "a.gpkg", [box(-1, -1, 0.0437, 1), box(0.0437, -1, 1, 1)])
    batch = _derive(path, region_shape=region, grid=grid)

    assert len(batch.features) == 2
    for cell in grid.applied["features"]:
        key = str(cell.id)
        people = sum(
            f.attributes_json[CELL_PEOPLE_SHARES_ATTRIBUTE].get(key, 0.0)
            for f in batch.features
        )
        area = sum(
            f.attributes_json[CELL_AREA_SHARES_ATTRIBUTE].get(key, 0.0)
            for f in batch.features
        )
        attributes = cell.attributes_json
        assert abs(people - attributes["analysis_region_overlap_fraction"]) < 1e-9
        assert abs(area - attributes["analysis_region_area_fraction"]) < 1e-9


def test_area_inside_one_cell(tmp_path: Path) -> None:
    data = np.full((10, 10), 20.0)
    raster = _raster(tmp_path, data)
    region = _cell(0.0, 0.0, 0.1)
    grid = _grid(raster, data, _FOUR_CELLS, region, basis="pixels")
    path = _write(tmp_path / "a.gpkg", [box(0.0, 0.0, 0.025, 0.025)])
    [feature] = _derive(path, region_shape=region, grid=grid).features

    corner = str(grid.applied["features"][0].id)
    shares = feature.attributes_json[CELL_PEOPLE_SHARES_ATTRIBUTE]
    assert list(shares) == [corner]
    assert shares[corner] == pytest.approx(0.25, abs=1e-9)


def test_coarse_cell_people_follow_pixels(tmp_path: Path) -> None:
    """A 10 x 10-pixel cell whose people all live in its left half: the area holding
    that half holds half the cell's land and all its people."""
    data = np.zeros((10, 10))
    data[:, :5] = 20.0
    raster = _raster(tmp_path, data)
    whole = _cell(0.0, 0.0, 0.1)
    grid = _grid(raster, data, [whole], whole, basis="pixels")
    left = segmentize(box(0.0, 0.0, 0.05, 0.1), 0.001)
    [feature] = _derive(
        _write(tmp_path / "a.gpkg", [left]),
        region_shape=whole,
        grid=grid,
    ).features

    key = str(grid.applied["features"][0].id)
    attributes = feature.attributes_json
    assert attributes[CELL_AREA_SHARES_ATTRIBUTE][key] == pytest.approx(0.5, abs=1e-9)
    assert attributes[CELL_PEOPLE_SHARES_ATTRIBUTE][key] == pytest.approx(1.0, abs=1e-9)


def test_area_people_share_is_a_fraction_of_pixel_people(tmp_path: Path) -> None:
    """An area's people share of a cell is P(cell ∩ area) ÷ P(cell) on the source
    pixels, as the region's is: a stored value that is not the cell's pixel sum only
    says the cell holds people. 1000 of the cell's 1500 pixel people are in the left
    half, whatever the stored 600 says."""
    data = np.full((10, 10), 10.0)
    data[:, :5] = 20.0
    raster = _raster(tmp_path, data)
    whole = _cell(0.0, 0.0, 0.1)
    grid = _grid(raster, data, [whole], whole, basis="pixels")
    grid.applied["observations"][0].value_numeric = 600.0
    left = segmentize(box(0.0, 0.0, 0.05, 0.1), 0.001)
    [feature] = _derive(
        _write(tmp_path / "a.gpkg", [left]), region_shape=whole, grid=grid
    ).features

    key = str(grid.applied["features"][0].id)
    shares = feature.attributes_json[CELL_PEOPLE_SHARES_ATTRIBUTE]
    assert shares[key] == pytest.approx(1000.0 / 1500.0, rel=1e-9)


def _resolved_key(grid: Any, rule: str = "share") -> dict[str, Any]:
    params = {
        "source_path": "a.gpkg",
        "feature_type_id": "x",
        "population_border_cells": rule,
    }
    resolved = CustomAreasLoader.resolve_runtime_params(params, {"raster_grid": grid})
    return params_for_key(
        CustomAreasLoader, CustomAreasLoaderParams.model_validate(resolved).model_dump()
    )


def test_the_grids_raster_digest_changes_the_key() -> None:
    """The grid's stored rows can stay identical while its raster's bytes change; the
    people shares read those bytes, so the areas' key must follow them."""
    first = SimpleNamespace(params={}, source_content_sha256="aaa")
    second = SimpleNamespace(params={}, source_content_sha256="bbb")
    assert _resolved_key(first)["population_sha256"] == "aaa"
    assert _resolved_key(first) != _resolved_key(second)
    # Under "whole" no share is stored, so the raster is not an input.
    assert _resolved_key(first, "whole") == _resolved_key(second, "whole")


def test_custom_areas_reads_the_grids_raster_without_fetching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The grid downloaded the raster; the areas read it from the grid's resolved
    params, so no fetch runs and no raster is hashed again."""
    from ghsci.loaders.builtins import _population_fetch
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the custom-areas loader fetched or hashed the raster")

    monkeypatch.setattr(_population_fetch, "fetch_population_raster", refuse)
    monkeypatch.setattr(RasterGridLoader, "resolve_runtime_params", refuse)
    monkeypatch.setattr(RasterGridLoader, "resolve_source_with_context", refuse)

    data = np.zeros((10, 10))
    data[:, :5] = 20.0
    raster = _raster(tmp_path, data)
    whole = _cell(0.0, 0.0, 0.1)
    grid = _grid(raster, data, [whole], whole, basis="pixels")
    params = {
        "source_path": _write(tmp_path / "a.gpkg", [box(0.0, 0.0, 0.05, 0.1)]),
        "feature_type_id": str(uuid4()),
        "population_border_cells": "share",
    }
    resolved = CustomAreasLoader.resolve_runtime_params(params, {"raster_grid": grid})
    assert resolved["population_sha256"] == grid.source_content_sha256
    CustomAreasLoader.source_fingerprint(resolved)

    [feature] = _derive(params["source_path"], region_shape=whole, grid=grid).features
    key = str(grid.applied["features"][0].id)
    shares = feature.attributes_json[CELL_PEOPLE_SHARES_ATTRIBUTE]
    assert shares[key] == pytest.approx(1.0, abs=1e-9)


def test_whole_writes_no_shares(tmp_path: Path) -> None:
    """Under "whole" the kernels share a cell by its planar area: stored shares would
    be read by nothing."""
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1), box(0.5, 0, 1, 1)])
    for feature in _derive(path, population_border_cells="whole").features:
        assert CELL_AREA_SHARES_ATTRIBUTE not in feature.attributes_json
        assert CELL_PEOPLE_SHARES_ATTRIBUTE not in feature.attributes_json


def test_area_basis_grid_never_opens_the_raster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cells that are source pixels take the area share for people too: there is
    nothing to read from the raster."""
    data = np.full((10, 10), 20.0)
    raster = _raster(tmp_path, data)
    region = _cell(0.0, 0.0, 0.1)
    grid = _grid(raster, data, _FOUR_CELLS, region, basis="area")

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the raster was opened")

    monkeypatch.setattr(rasterio, "open", refuse)
    path = _write(tmp_path / "a.gpkg", [box(0.0, 0.0, 0.025, 0.06)])
    [feature] = _derive(path, region_shape=region, grid=grid).features
    attributes = feature.attributes_json
    assert (
        attributes[CELL_PEOPLE_SHARES_ATTRIBUTE]
        == attributes[CELL_AREA_SHARES_ATTRIBUTE]
    )
    assert len(attributes[CELL_PEOPLE_SHARES_ATTRIBUTE]) == 2


def test_an_empty_cell_keeps_its_area_share(tmp_path: Path) -> None:
    """A cell holding no people has none to locate: its people share is its area
    share."""
    data = np.zeros((10, 10))
    raster = _raster(tmp_path, data)
    whole = _cell(0.0, 0.0, 0.1)
    grid = _grid(raster, data, [whole], whole, basis="pixels")
    left = segmentize(box(0.0, 0.0, 0.05, 0.1), 0.001)
    [feature] = _derive(
        _write(tmp_path / "a.gpkg", [left]), region_shape=whole, grid=grid
    ).features
    attributes = feature.attributes_json
    assert (
        attributes[CELL_PEOPLE_SHARES_ATTRIBUTE]
        == attributes[CELL_AREA_SHARES_ATTRIBUTE]
    )


def test_an_area_piece_off_the_raster_keeps_its_area_share(tmp_path: Path) -> None:
    """No piece reaches the raster: no coverage, so the people share is the area
    share, as the region's is (``population_shares``)."""
    data = np.full((10, 10), 20.0)
    raster = _raster(tmp_path, data)
    off = _cell(0.2, 0.0, 0.1)
    grid = _grid(raster, data, [off], off, basis="pixels")
    grid.applied["observations"][0].value_numeric = 1000.0
    left = segmentize(box(0.2, 0.0, 0.25, 0.1), 0.001)
    [feature] = _derive(
        _write(tmp_path / "a.gpkg", [left]), region_shape=off, grid=grid
    ).features
    attributes = feature.attributes_json
    key = str(grid.applied["features"][0].id)
    assert attributes[CELL_AREA_SHARES_ATTRIBUTE][key] == pytest.approx(0.5, abs=1e-9)
    assert (
        attributes[CELL_PEOPLE_SHARES_ATTRIBUTE]
        == attributes[CELL_AREA_SHARES_ATTRIBUTE]
    )


def test_batched_shares_equal_per_area_shares(tmp_path: Path) -> None:
    """One exactextract pass over every area's pieces gives each area the shares it
    gets measured alone."""
    rng = np.random.default_rng(7)
    data = rng.uniform(0.0, 50.0, (10, 10))
    raster = _raster(tmp_path, data)
    region = _cell(0.0, 0.0, 0.1)
    grid = _grid(raster, data, _FOUR_CELLS, region, basis="pixels")
    shapes = [
        box(0.0, 0.0, 0.0437, 0.1),
        box(0.0437, 0.0, 0.1, 0.062),
        box(0.0437, 0.062, 0.1, 0.1),
        box(0.02, 0.02, 0.08, 0.08),
    ]
    together = _derive(
        _write(tmp_path / "all.gpkg", shapes), region_shape=region, grid=grid
    ).features
    for i, shape in enumerate(shapes):
        [alone] = _derive(
            _write(tmp_path / f"{i}.gpkg", [shape]), region_shape=region, grid=grid
        ).features
        batched = together[i].attributes_json[CELL_PEOPLE_SHARES_ATTRIBUTE]
        single = alone.attributes_json[CELL_PEOPLE_SHARES_ATTRIBUTE]
        assert batched.keys() == single.keys()
        assert any(0.0 < share < 1.0 for share in single.values())
        for key, share in single.items():
            assert abs(batched[key] - share) < 1e-12


def test_layer_and_where_reach_the_file_and_failures_keep_the_prefix(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.1, 0.1), box(0.2, 0.2, 0.3, 0.3)],
        kind=["a", "b"],
    )
    [feature] = _derive(path, where="kind == 'b'").features
    assert feature.name == "Area 2"
    with pytest.raises(ValueError, match="CustomAreasLoader: the file has no layer"):
        _derive(path, layer="nope")
    with pytest.raises(
        ValueError,
        match="CustomAreasLoader: the where filter 'missing == 1' uses a column",
    ):
        _derive(path, where="missing == 1")


def test_an_unreadable_file_or_source_crs_keeps_the_prefix(tmp_path: Path) -> None:
    """They reach the diagnostics link through the loader's prefix."""
    broken = tmp_path / "a.gpkg"
    broken.write_bytes(b"not a geopackage")
    with pytest.raises(ValueError, match="CustomAreasLoader: the file cannot be read"):
        _derive(str(broken))
    path = _write(tmp_path / "b.gpkg", [box(0, 0, 0.1, 0.1)], crs=None)
    with pytest.raises(ValueError, match="CustomAreasLoader: the coordinate system"):
        _derive(path, source_crs="EPSG:nope")


def test_a_gdal_crs_failure_keeps_the_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pyogrio.errors import CRSError

    from ghsci.loaders.builtins import _custom_area_file

    def _raise(*_a: Any, **_k: Any) -> Any:
        raise CRSError("cannot make sense of the CRS")

    monkeypatch.setattr(_custom_area_file, "read_vector_features", _raise)
    path = _write(tmp_path / "a.gpkg", [box(0, 0, 0.1, 0.1)])
    with pytest.raises(ValueError, match="CustomAreasLoader: the file cannot be read"):
        _derive(path)


def test_attribute_columns_leave_out_the_geometry_column_whatever_its_name() -> None:
    from ghsci.roi._geometry import attribute_columns

    frame = gpd.GeoDataFrame(
        {"name": ["a"], "geometry": [1], "geom": [box(0, 0, 1, 1)]}
    ).set_geometry("geom")

    assert attribute_columns(frame) == ("name", "geometry")
