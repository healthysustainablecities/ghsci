"""Tier 2 — the area-file checks the loader and the preview share."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, box

from ghsci.loaders.builtins._custom_area_file import (
    OVERLAP_MIN_WIDTH_M,
    check_area_file,
    overlapping_areas,
)
from ghsci.roi._where import validate_where_expression

pytestmark = pytest.mark.unit

REGION = box(0, 0, 1, 1)


def _write(
    path: Path, geometries: list[Any], crs: str | None = "EPSG:4326", **columns: Any
) -> str:
    gpd.GeoDataFrame(columns, geometry=geometries, crs=crs).to_file(path)
    return str(path)


def _check(path: str, **kw: Any) -> Any:
    kw.setdefault("region", REGION)
    kw.setdefault("name_column", None)
    kw.setdefault("layer", None)
    kw.setdefault("where", None)
    kw.setdefault("source_crs", "EPSG:4326")
    kw.setdefault("metric_crs", None)
    return check_area_file(path, **kw)


def test_names_from_column_and_numbered(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.1, 0.1), box(0.2, 0.2, 0.3, 0.3)],
        barrio=["Vegueta", None],
    )
    assert [a.name for a in _check(path, name_column="barrio").areas] == [
        "Vegueta",
        "Area 2",
    ]
    assert [a.name for a in _check(path).areas] == ["Area 1", "Area 2"]


def test_blank_and_whitespace_names_are_numbered(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.1, 0.1), box(0.2, 0.2, 0.3, 0.3), box(0.4, 0.4, 0.5, 0.5)],
        barrio=["", "   ", " Vegueta "],
    )
    assert [a.name for a in _check(path, name_column="barrio").areas] == [
        "Area 1",
        "Area 2",
        " Vegueta ",
    ]


def test_integer_codes_with_a_null_print_as_integers(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.gpkg",
        [box(0, 0, 0.1, 0.1), box(0.2, 0.2, 0.3, 0.3), box(0.4, 0.4, 0.5, 0.5)],
        code=pd.array([28079, None, 28001], dtype="Int64"),
    )
    assert [a.name for a in _check(path, name_column="code").areas] == [
        "28079",
        "Area 2",
        "28001",
    ]


def test_a_real_float_name_keeps_its_decimals(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.1, 0.1), box(0.2, 0.2, 0.3, 0.3)],
        score=[1.5, 2.0],
    )
    assert [a.name for a in _check(path, name_column="score").areas] == ["1.5", "2"]


def test_a_whole_numpy_float_prints_as_an_integer() -> None:
    from ghsci.loaders.builtins._custom_area_file import _area_name

    assert _area_name(np.float32(1.0), 0) == "1"
    assert _area_name(np.float64(28079.0), 0) == "28079"
    assert _area_name(np.float32(1.5), 0) == "1.5"
    assert _area_name(True, 0) == "True"


def test_skipped_rows_have_reasons(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.1, 0.1), Point(0.5, 0.5), box(5, 5, 6, 6)],
    )
    checked = _check(path)
    assert [a.row for a in checked.areas] == [0]
    assert {(s.row, s.reason) for s in checked.skipped} == {
        (1, "no_polygon"),
        (2, "outside_region"),
    }
    assert checked.columns == []


def test_clip_and_analysed_share(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0.5, 0.2, 1.5, 0.4)])
    [area] = _check(path).areas
    assert area.analysed_share == pytest.approx(0.5, abs=1e-9)
    assert area.clipped.bounds == pytest.approx((0.5, 0.2, 1.0, 0.4))
    assert area.whole.bounds == pytest.approx((0.5, 0.2, 1.5, 0.4))


def test_overlapping_areas_by_width_and_identity() -> None:
    assert OVERLAP_MIN_WIDTH_M == 10.0
    m = 1 / 111_320  # about a metre of latitude
    # Two 100 m-tall boxes; the overlap is 20 m wide / 2 m wide.
    a = box(0.5, 0.5, 0.5 + 100 * m, 0.5 + 100 * m)
    wide = box(0.5 + 80 * m, 0.5, 0.5 + 180 * m, 0.5 + 100 * m)
    sliver = box(0.5 + 98 * m, 0.5, 0.5 + 200 * m, 0.5 + 100 * m)
    assert overlapping_areas([a, wide], REGION, None) == frozenset({0, 1})
    assert overlapping_areas([a, sliver], REGION, None) == frozenset()
    assert overlapping_areas([a, a, sliver], REGION, None) == frozenset({0, 1})


def test_several_layers_need_a_layer(tmp_path: Path) -> None:
    path = tmp_path / "a.gpkg"
    frame = gpd.GeoDataFrame(geometry=[box(0, 0, 0.1, 0.1)], crs="EPSG:4326")
    frame.to_file(path, layer="barrios")
    frame.to_file(path, layer="distritos", mode="a")
    with pytest.raises(ValueError, match="barrios, distritos.*choose the layer"):
        _check(str(path))
    assert len(_check(str(path), layer="distritos").areas) == 1


def test_layer_and_where_select_rows(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.1, 0.1), box(0.2, 0.2, 0.3, 0.3)],
        kind=["a", "b"],
    )
    [area] = _check(path, where="kind == 'b'").areas
    assert (area.row, area.name) == (1, "Area 2")
    assert _check(path, where="kind == 'b'").columns == ["kind"]


def test_crsless_file_read_in_source_crs(tmp_path: Path) -> None:
    # Web-Mercator metres: about 0.1 to 0.2 degrees.
    path = _write(tmp_path / "a.gpkg", [box(11132, 11132, 22264, 22264)], crs=None)
    [area] = _check(path, source_crs="EPSG:3857").areas
    assert area.whole.bounds == pytest.approx((0.1, 0.1, 0.2, 0.2), abs=1e-3)
    with pytest.raises(ValueError, match="under Advanced"):
        _check(path)


def test_unknown_name_column_and_empty_files(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], barrio=["V"])
    with pytest.raises(ValueError, match="no column 'nombre'. It has: barrio"):
        _check(path, name_column="nombre")
    points = _write(tmp_path / "p.geojson", [Point(0.5, 0.5)])
    with pytest.raises(ValueError, match="The file has no polygons"):
        _check(points)
    far = _write(tmp_path / "f.geojson", [box(5, 5, 6, 6)])
    with pytest.raises(ValueError, match="No area touches"):
        _check(far)


def test_messages_are_full_sentences_and_lower_first_reads_on_after_a_prefix(
    tmp_path: Path,
) -> None:
    from ghsci.loaders.builtins._custom_area_file import lower_first

    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], barrio=["V"])
    with pytest.raises(ValueError) as refused:
        _check(path, name_column="nombre")
    assert str(refused.value).startswith("The file has no column")
    assert lower_first(str(refused.value)).startswith("the file has no column")
    assert lower_first("") == ""


def test_unknown_layer_names_the_ones_there_are(tmp_path: Path) -> None:
    path = tmp_path / "a.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 0.1, 0.1)], crs="EPSG:4326").to_file(
        path, layer="barrios"
    )
    with pytest.raises(
        ValueError, match="The file has no layer 'nope'. It has: barrios"
    ):
        _check(str(path), layer="nope")


def test_where_on_an_unknown_column_lists_the_columns(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], kind=["a"], pop=[1])
    with pytest.raises(
        ValueError, match="column the file does not have. It has: kind, pop."
    ) as refused:
        _check(path, where="missing == 1")
    assert "ROI" not in str(refused.value)


def test_where_matching_nothing_is_worded_for_custom_areas(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], kind=["a"])
    with pytest.raises(ValueError, match="matches no rows") as refused:
        _check(path, where="kind == 'z'")
    assert "ROI" not in str(refused.value)


def test_an_invalid_where_is_worded_for_custom_areas(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], kind=["a"])
    with pytest.raises(ValueError) as bad:
        _check(path, where="kind.str.len() > 1")
    message = str(bad.value)
    assert message.startswith("The where filter 'kind.str.len() > 1' cannot be used (")
    assert "or clear the filter" in message
    assert "ROI" not in message and "custom areas:" not in message


def test_an_invalid_where_is_refused_before_the_file_is_opened(
    tmp_path: Path,
) -> None:
    """The filter is checked before anything reads the file: a missing file with an
    invalid filter is refused for the filter, not as unreadable."""
    with pytest.raises(ValueError, match="The where filter 'a\\.b == 1' cannot be"):
        _check(str(tmp_path / "missing.gpkg"), where="a.b == 1")


def test_where_comparing_unlike_types_is_worded_for_custom_areas(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], pop=[10])
    with pytest.raises(ValueError, match="compares a column") as refused:
        _check(path, where="pop > 'x'")
    message = str(refused.value)
    assert "ROI" not in message and "pop > 'x'" in message


def test_a_wrong_source_crs_points_to_advanced(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.gpkg", [box(500000, 500000, 600000, 600000)], crs=None)
    with pytest.raises(ValueError, match="under Advanced") as refused:
        _check(path)
    message = str(refused.value)
    assert "ROI" not in message and "spec" not in message
    assert "polygon from" not in message and "EPSG:4326" in message


def test_a_geojson_in_metres_without_a_crs_member_asks_to_fix_the_file(
    tmp_path: Path,
) -> None:
    """GDAL reports a GeoJSON with no ``crs`` member as EPSG:4326, so source_crs is
    unused and the advice to choose one under Advanced would loop forever."""
    path = tmp_path / "utm.geojson"
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [240000, 1610000],
                                    [241000, 1610000],
                                    [241000, 1611000],
                                    [240000, 1611000],
                                    [240000, 1610000],
                                ]
                            ],
                        },
                    }
                ],
            }
        )
    )
    with pytest.raises(ValueError, match="fix the file's coordinate system") as refused:
        _check(str(path), source_crs="EPSG:32628")
    message = str(refused.value)
    assert "Advanced" not in message and "EPSG:4326" in message
    assert "ROI" not in message and "polygon from" not in message


def test_a_crsless_shapefile_still_points_to_advanced(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.shp", [box(500000, 500000, 600000, 600000)], crs=None)
    with pytest.raises(ValueError, match="under Advanced"):
        _check(path)


def test_a_file_with_no_layers_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pandas as pd

    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)])
    monkeypatch.setattr(gpd, "list_layers", lambda _p: pd.DataFrame({"name": []}))
    with pytest.raises(ValueError, match="The file has no layers"):
        _check(path)


def test_an_unreadable_file_is_worded_for_custom_areas(tmp_path: Path) -> None:
    path = tmp_path / "a.gpkg"
    path.write_bytes(b"not a geopackage")
    with pytest.raises(ValueError, match="cannot be read as a file of areas"):
        _check(str(path))


def test_an_invalid_source_crs_is_worded_for_custom_areas(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.gpkg", [box(0, 0, 1, 1)], crs=None)
    with pytest.raises(
        ValueError, match="'EPSG:nope' is not one that is known. Under Advanced"
    ):
        _check(path, source_crs="EPSG:nope")


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(("pyogrio.errors", "CRSError"), id="gdal-crs"),
        pytest.param(("pyogrio.errors", "FieldError"), id="gdal-field"),
        pytest.param(("pyproj.exceptions", "CRSError"), id="pyproj-crs"),
    ],
)
def test_a_gdal_or_pyproj_read_failure_is_worded_for_custom_areas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: tuple[str, str]
) -> None:
    """A declared CRS GDAL cannot read raises a RuntimeError family that is not
    ``DataSourceError``: it is still worded as a ``ValueError``."""
    import importlib

    from ghsci.loaders.builtins import _custom_area_file

    exc_type = getattr(importlib.import_module(error[0]), error[1])

    def _raise(*_a: Any, **_k: Any) -> Any:
        raise exc_type("cannot make sense of the CRS")

    monkeypatch.setattr(_custom_area_file, "read_vector_features", _raise)
    path = _write(tmp_path / "a.gpkg", [box(0, 0, 1, 1)])
    with pytest.raises(ValueError, match="cannot be read as a file of areas"):
        _check(path)


@pytest.mark.parametrize(("locale", "lead"), [("en", "such as "), ("es", "como ")])
def test_where_hint_example_is_valid_where(locale: str, lead: str) -> None:
    """The settings hint's example passes the filter grammar it describes."""
    repo = Path(__file__).resolve().parents[2]
    messages = json.loads((repo / f"svelte/messages/{locale}.json").read_text())
    example = messages["custom_areas_where_hint"].split(lead, 1)[1].rstrip(".")
    validate_where_expression(example)


@pytest.mark.parametrize("where", ["kind", "pop"])
def test_where_that_is_not_a_condition_is_worded_for_custom_areas(
    tmp_path: Path, where: str
) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], kind=["a"], pop=[10])
    with pytest.raises(ValueError, match="not a true/false condition") as refused:
        _check(path, where=where)
    message = str(refused.value)
    assert "ROI" not in message and f"'{where}'" in message
    assert ("such as `pop == 1`" if where == "pop" else "kind == 'district'") in message


@pytest.mark.parametrize("where", ["kind is None", "kind is not None"])
def test_where_with_is_is_worded_for_custom_areas(tmp_path: Path, where: str) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], kind=["a"])
    with pytest.raises(ValueError, match="cannot be used") as refused:
        _check(path, where=where)
    message = str(refused.value)
    assert "ROI" not in message and f"'{where}'" in message


@pytest.mark.parametrize("where", ["flag and 3", "code | 1"])
def test_where_pandas_cannot_evaluate_is_worded_for_custom_areas(
    tmp_path: Path, where: str
) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], flag=[1], code=[3])
    with pytest.raises(ValueError, match="not a true/false condition") as refused:
        _check(path, where=where)
    message = str(refused.value)
    assert "ROI" not in message and f"'{where}'" in message


def _write_table(path: Path, layer: str) -> None:
    """A GeoPackage layer of attributes only, as QGIS saves ``layer_styles``."""
    import pyogrio

    pyogrio.write_dataframe(
        pd.DataFrame({"styleName": ["x"]}), path, layer=layer, driver="GPKG"
    )


def test_a_file_with_no_geometry_is_worded_for_custom_areas(tmp_path: Path) -> None:
    from ghsci.roi._geometry import NoGeometryError

    path = tmp_path / "a.gpkg"
    _write_table(path, "table")
    with pytest.raises(ValueError, match="no shapes") as refused:
        _check(str(path))
    assert "ROI" not in str(refused.value)
    assert isinstance(refused.value.__cause__, NoGeometryError)


def test_a_layer_styles_table_beside_the_areas_does_not_count_as_a_layer(
    tmp_path: Path,
) -> None:
    path = tmp_path / "a.gpkg"
    _write_table(path, "layer_styles")  # first, so a plain read would pick it
    gpd.GeoDataFrame(
        {"barrio": ["Vegueta"]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:4326"
    ).to_file(path, layer="barrios", driver="GPKG")
    checked = _check(str(path), name_column="barrio")
    assert [a.name for a in checked.areas] == ["Vegueta"]


def test_several_layers_names_only_the_layers_with_shapes(tmp_path: Path) -> None:
    path = tmp_path / "a.gpkg"
    for name in ("barrios", "distritos"):
        gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs="EPSG:4326").to_file(
            path, layer=name, driver="GPKG"
        )
    _write_table(path, "layer_styles")
    with pytest.raises(ValueError, match="2 layers") as refused:
        _check(str(path))
    assert "layer_styles" not in str(refused.value)


def test_choosing_a_layer_with_no_shapes_is_worded(tmp_path: Path) -> None:
    path = tmp_path / "a.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs="EPSG:4326").to_file(
        path, layer="barrios", driver="GPKG"
    )
    _write_table(path, "layer_styles")
    with pytest.raises(ValueError, match="'layer_styles' has no shapes") as refused:
        _check(str(path), layer="layer_styles")
    assert "ROI" not in str(refused.value)


def test_any_other_read_failure_is_worded_and_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from ghsci.loaders.builtins import _custom_area_file

    def _raise(*_a: Any, **_k: Any) -> Any:
        raise AttributeError("'DataFrame' object has no attribute 'crs'")

    monkeypatch.setattr(_custom_area_file, "read_vector_features", _raise)
    path = _write(tmp_path / "a.gpkg", [box(0, 0, 1, 1)])
    with caplog.at_level(logging.WARNING, logger=_custom_area_file.__name__):
        with pytest.raises(ValueError, match="^The file could not be read: ") as e:
            _check(path)
    assert "no attribute 'crs'" in str(e.value)
    assert isinstance(e.value.__cause__, AttributeError)
    assert any(r.exc_info for r in caplog.records)


@pytest.mark.parametrize("where", ["pop > 0 and pop", "pop > 1 and kind"])
def test_where_with_an_operand_that_is_not_a_condition_is_worded(
    tmp_path: Path, where: str
) -> None:
    path = _write(
        tmp_path / "a.gpkg",
        [box(0, 0, 0.1, 0.1), box(0.2, 0.2, 0.3, 0.3)],
        pop=[1, 2],
        kind=["a", ""],
    )
    with pytest.raises(ValueError, match="not a true/false condition") as refused:
        _check(path, where=where)
    message = str(refused.value)
    assert "ROI" not in message and f"'{where}'" in message
    assert f"`{where.rsplit(' ', 1)[1]}` is not one" in message


def test_a_missing_layer_in_a_file_of_tables_names_the_layer(tmp_path: Path) -> None:
    path = tmp_path / "a.gpkg"
    _write_table(path, "layer_styles")
    _write_table(path, "notes")
    with pytest.raises(
        ValueError, match="^The file has no layer 'barrios'. It has: none."
    ):
        _check(str(path), layer="barrios")


def test_a_where_pandas_cannot_compare_is_worded_as_a_filter(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.gpkg", [box(0, 0, 1, 1)], pop=[1])
    with pytest.raises(ValueError, match="^The where filter ") as refused:
        _check(path, where="pop > (1, 2, 3)")
    assert "Lengths must match" in str(refused.value)


def test_a_where_too_long_to_evaluate_is_worded_as_a_filter(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.gpkg", [box(0, 0, 1, 1)], pop=[1])
    where = " or ".join(["pop == 1"] * 2000)
    with pytest.raises(ValueError, match="^The where filter ") as refused:
        _check(path, where=where)
    assert "too long" in str(refused.value)
    assert where not in str(refused.value) and len(str(refused.value)) < 400
    assert "\u2026" in str(refused.value)


def test_a_number_column_as_a_condition_says_what_to_write(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.gpkg", [box(0, 0, 1, 1)], flag=[1], kind=["a"])
    with pytest.raises(ValueError, match="not a true/false condition") as number:
        _check(path, where="flag")
    assert "such as `flag == 1` (" in str(number.value)
    assert "(a true/false column with blanks reads as numbers)" in str(number.value)
    with pytest.raises(ValueError, match="not a true/false condition") as text:
        _check(path, where="kind")
    assert "such as kind == 'district'" in str(text.value)
    assert "blanks" not in str(text.value)


def test_a_where_over_two_lines_is_worded_as_unusable(tmp_path: Path) -> None:
    """pandas refused a filter over two lines only after the file was opened; it is
    refused before, with the upload's wording."""
    from ghsci.roi._where import WhereError

    with pytest.raises(ValueError, match="cannot be used") as refused:
        _check(str(tmp_path / "missing.gpkg"), where="(kind == 'a'\nor kind == 'b')")
    assert "(it spans more than one line)" in str(refused.value)
    assert "ROI" not in str(refused.value)
    assert isinstance(refused.value.__cause__, WhereError)


def test_in_a_list_of_one_column_says_to_write_equals(tmp_path: Path) -> None:
    """pandas lost ``x in [col]`` (an internal error: "The file could not be read");
    it is refused with what to write instead."""
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], kind=["a"], name=["a"])
    with pytest.raises(ValueError, match="cannot be used") as refused:
        _check(path, where="kind in [name]")
    message = str(refused.value)
    assert "(to compare with one column, write == rather than in [...])" in message
    assert "ROI" not in message
