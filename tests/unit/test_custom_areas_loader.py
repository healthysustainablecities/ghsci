"""Tier 2 — ``CustomAreasLoader``: reading a file of polygons, per polygon."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pytest
import shapely
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box

from ghsci.loaders.builtins.custom_areas import (
    CustomAreasLoader,
    CustomAreasLoaderParams,
)
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

pytestmark = pytest.mark.unit

REGION = box(0, 0, 1, 1)


def _write(
    path: Path, geometries: list[Any], crs: str | None = "EPSG:4326", **columns: Any
) -> str:
    gpd.GeoDataFrame(columns, geometry=geometries, crs=crs).to_file(path)
    return str(path)


def _derive(source_path: str, **params: Any) -> Any:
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
                    geometry_wkb_hex=shapely.to_wkb(REGION, hex=True),
                )
            ]
        }
    )
    return CustomAreasLoader().derive(ctx, {"region": region})  # type: ignore[arg-type]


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


def test_a_sliver_between_neighbours_is_not_an_overlap(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5001, 1), box(0.5, 0, 1, 1)])
    assert _derive(path).details_json["file_overlaps"] is False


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


def test_a_file_without_a_coordinate_system_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.gpkg", [box(0, 0, 1, 1)], crs=None)
    with pytest.raises(ValueError, match="does not say which coordinate system"):
        _derive(path)


def test_a_file_of_several_layers_is_refused_by_name(tmp_path: Path) -> None:
    path = tmp_path / "a.gpkg"
    frame = gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs="EPSG:4326")
    frame.to_file(path, layer="barrios")
    frame.to_file(path, layer="distritos", mode="a")
    with pytest.raises(ValueError, match="barrios, distritos"):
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

    fingerprint = CustomAreasLoader.source_fingerprint
    assert fingerprint({"source_path": str(first)}) == fingerprint(
        {"source_path": str(copy)}
    )
    assert fingerprint({"source_path": str(first)}) != fingerprint(
        {"source_path": changed}
    )


def test_the_file_is_in_the_raw_inventory(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)])
    [report] = CustomAreasLoader.external_file_reports({"source_path": path})
    assert report.path == Path(path)
    assert report.format == "geojson"


def test_params_are_strict() -> None:
    with pytest.raises(ValueError):
        CustomAreasLoaderParams.model_validate(
            {"source_path": "a.gpkg", "feature_type_id": "x", "clip": False}
        )
