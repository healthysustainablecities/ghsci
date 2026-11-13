"""Tier 2 — the custom-areas preview service: a file of areas over the draft region."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pytest
import shapely
from shapely.geometry import Point, box, shape

import ghsci.api.custom_area_service as custom_area_service
import ghsci.api.upload_staging as upload_staging
from ghsci.api.custom_area_service import (
    CustomAreasPreviewRequest,
    preview_custom_areas,
)
from ghsci.api.errors import RegionResolutionError
from ghsci.api.region_service import RegionPreviewRequest, preview_region
from ghsci.loaders.builtins._custom_area_file import AREA_FILE_RULES_VERSION
from ghsci.loaders.builtins.custom_areas import CustomAreasLoader
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.settings.deployment import DeploymentConfig

pytestmark = pytest.mark.unit

REGION = box(0, 0, 1, 1)


def _write(path: Path, geometries: list[Any], **columns: Any) -> str:
    gpd.GeoDataFrame(columns, geometry=geometries, crs="EPSG:4326").to_file(path)
    return str(path)


def _request(path: str, **areas: Any) -> CustomAreasPreviewRequest:
    return CustomAreasPreviewRequest.model_validate(
        {
            "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0], "buffer_m": 0},
            "areas": {"path": path, **areas},
        }
    )


def _preview(path: str, **areas: Any) -> Any:
    return preview_custom_areas(
        _request(path, **areas), geocoder=None, deployment=None, owner_id=None
    )


def test_preview_lists_areas_columns_and_skips(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.5, 1), Point(0.5, 0.5), box(0.5, 0, 1.5, 1), box(5, 5, 6, 6)],
        barrio=["Vegueta", "pin", "Triana", "far"],
        code=[1, 2, 3, 4],
    )
    result = _preview(path, name_column="barrio")

    assert result.areas["type"] == "FeatureCollection"
    props = [f["properties"] for f in result.areas["features"]]
    assert [(p["row"], p["name"]) for p in props] == [(0, "Vegueta"), (2, "Triana")]
    assert [p["analysed_share"] for p in props] == pytest.approx([1.0, 0.5])
    assert [p["overlaps"] for p in props] == [False, False]
    assert shape(result.areas["features"][1]["geometry"]).equals(box(0.5, 0, 1, 1))
    assert result.columns == ["barrio", "code"]
    assert [(s.row, s.reason) for s in result.skipped] == [
        (1, "no_polygon"),
        (3, "outside_region"),
    ]
    assert result.skipped_counts == {"no_polygon": 1, "outside_region": 1}
    assert result.file_overlaps is False
    assert shape(result.region).equals(REGION)
    # the row wholly outside the region is drawn greyed, and the bbox reaches it
    assert [f["properties"]["row"] for f in result.outside["features"]] == [2, 3]
    assert shape(result.outside["features"][1]["geometry"]).equals(box(5, 5, 6, 6))
    assert result.bbox == pytest.approx((0.0, 0.0, 6.0, 6.0))


def test_preview_counts_every_skipped_row_and_lists_the_first_twenty_per_reason(
    tmp_path: Path,
) -> None:
    pins = [Point(0.01 * i, 0.5) for i in range(25)]
    far = [box(5 + i, 5, 5.5 + i, 5.5) for i in range(3)]
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1), *pins, *far])
    result = _preview(path)

    assert result.skipped_counts == {"no_polygon": 25, "outside_region": 3}
    assert [s.row for s in result.skipped if s.reason == "no_polygon"] == list(
        range(1, 21)
    )
    assert [s.row for s in result.skipped if s.reason == "outside_region"] == [
        26,
        27,
        28,
    ]


def test_rows_wholly_outside_are_drawn_capped_and_leave_the_loader_unchanged(
    tmp_path: Path,
) -> None:
    far = [box(5 + i, 5, 5.5 + i, 5.5) for i in range(25)]
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1), *far])
    preview = _preview(path)
    rows = [f["properties"]["row"] for f in preview.outside["features"]]
    assert rows == list(range(1, 21))
    assert preview.skipped_counts == {"outside_region": 25}
    assert preview.bbox == pytest.approx((0.0, 0.0, 5 + 19 + 0.5, 5.5))
    batch = _loader_batch(path)
    assert [f.source_record_ref for f in batch.features] == ["area:0"]
    assert batch.details_json["skipped_outside_region"] == 25


def test_preview_errors_are_sentences_and_the_loader_lower_cases_them(
    tmp_path: Path,
) -> None:
    from ghsci.api.errors import RegionResolutionError

    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], barrio=["x"])
    with pytest.raises(RegionResolutionError, match="^The file has no column 'nope'"):
        _preview(path, name_column="nope")
    with pytest.raises(ValueError, match="^CustomAreasLoader: the file has no column"):
        _loader_batch(path, name_column="nope")


def test_a_gdal_crs_failure_is_a_worded_preview_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pyogrio.errors import CRSError

    from ghsci.api.errors import RegionResolutionError
    from ghsci.loaders.builtins import _custom_area_file

    def _raise(*_a: Any, **_k: Any) -> Any:
        raise CRSError("cannot make sense of the CRS")

    monkeypatch.setattr(_custom_area_file, "read_vector_features", _raise)
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)])
    with pytest.raises(
        RegionResolutionError, match="cannot be read as a file of areas"
    ):
        _preview(path)


def test_preview_geometry_is_simplified_for_display_only(tmp_path: Path) -> None:
    """The map's shapes are simplified to about 1/2000 of the bbox diagonal; the
    areas, their names and what the run stores are as the file has them."""
    rings = [
        Point(0.3, 0.5).buffer(0.2, quad_segs=500),
        Point(0.8, 0.5).buffer(0.4, quad_segs=500),  # partly outside the region
    ]
    path = _write(tmp_path / "a.geojson", rings, barrio=["Vegueta", "Triana"])
    result = _preview(path, name_column="barrio")
    batch = _loader_batch(path, name_column="barrio")

    x0, y0, x1, y1 = result.bbox
    tolerance = math.hypot(x1 - x0, y1 - y0) / 2000
    drawn = [shape(f["geometry"]) for f in result.areas["features"]]
    stored = [shapely.from_wkb(f.geometry_wkb_hex) for f in batch.features]
    assert [f["properties"]["name"] for f in result.areas["features"]] == [
        "Vegueta",
        "Triana",
    ]
    assert len(drawn) == len(stored) == 2
    assert len(result.outside["features"]) == 1
    for display, kept in zip(drawn, stored, strict=True):
        assert display.is_valid and not display.is_empty
        assert shapely.get_num_coordinates(display) < shapely.get_num_coordinates(kept)
        assert shapely.hausdorff_distance(display, kept) <= tolerance
    outside = shape(result.outside["features"][0]["geometry"])
    assert shapely.get_num_coordinates(outside) < shapely.get_num_coordinates(
        rings[1].difference(REGION)
    )


def test_preview_marks_overlapping_areas(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0, 0, 0.6, 1), box(0.4, 0, 1, 1), box(0.2, 0.2, 0.3, 0.3)],
    )
    result = _preview(path)

    assert [f["properties"]["overlaps"] for f in result.areas["features"]] == [
        True,
        True,
        True,
    ]
    assert result.file_overlaps is True

    apart = _preview(_write(tmp_path / "b.geojson", [box(0, 0, 0.5, 1)]))
    assert [f["properties"]["overlaps"] for f in apart.areas["features"]] == [False]
    assert apart.file_overlaps is False


def test_preview_outside_parts(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [box(0.2, 0.2, 0.4, 0.4), box(0.5, -1, 1.5, 0.5)],
    )
    result = _preview(path)

    assert result.outside["type"] == "FeatureCollection"
    [part] = result.outside["features"]
    assert part["properties"] == {"row": 1}
    expected = box(0.5, -1, 1.5, 0.5).difference(REGION)
    assert shapely.equals_exact(
        shapely.normalize(shape(part["geometry"])),
        shapely.normalize(expected),
        tolerance=1e-9,
    )
    assert result.bbox == pytest.approx((0.0, -1.0, 1.5, 1.0))


def _loader_batch(path: str, **params: Any) -> Any:
    ctx = SimpleNamespace(
        params={
            "source_path": path,
            "feature_type_id": str(uuid4()),
            "population_border_cells": "whole",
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


def test_preview_and_loader_agree(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "a.geojson",
        [
            box(0, 0, 0.6, 1),
            None,
            box(0.4, 0, 1.2, 1),
            box(5, 5, 6, 6),
            Point(0.1, 0.1),
            box(0.2, 0.2, 0.3, 0.3),
        ],
        barrio=["Vegueta", "none", None, "far", "pin", "Triana"],
    )
    preview = _preview(path, name_column="barrio")
    batch = _loader_batch(path, name_column="barrio")

    props = [f["properties"] for f in preview.areas["features"]]
    assert [p["name"] for p in props] == [f.name for f in batch.features]
    assert [f"area:{p['row']}" for p in props] == [
        f.source_record_ref for f in batch.features
    ]
    assert [p["analysed_share"] for p in props] == pytest.approx(
        [f.attributes_json["analysed_share"] for f in batch.features]
    )
    reasons = preview.skipped_counts
    assert reasons["no_polygon"] == batch.details_json["skipped_no_polygon"] == 2
    assert reasons["outside_region"] == batch.details_json["skipped_outside_region"]
    assert preview.file_overlaps is batch.details_json["file_overlaps"] is True


def test_preview_bad_file_is_a_region_resolution_error(tmp_path: Path) -> None:
    from ghsci.api.errors import RegionResolutionError

    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], barrio=["x"])
    with pytest.raises(RegionResolutionError, match="no column 'nope'"):
        _preview(path, name_column="nope")
    with pytest.raises(RegionResolutionError, match="does not exist"):
        _preview(str(tmp_path / "missing.geojson"))


def test_where_comparing_unlike_types_is_refused_by_preview_and_loader(
    tmp_path: Path,
) -> None:
    from ghsci.api.errors import RegionResolutionError

    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], pop=[10])
    with pytest.raises(RegionResolutionError, match="compares a column"):
        _preview(path, where="pop > 'x'")
    with pytest.raises(ValueError, match="^CustomAreasLoader: .*compares a column"):
        _loader_batch(path, where="pop > 'x'")


def test_preview_is_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    deployment = DeploymentConfig(cache={"dir": str(tmp_path / "cache")})
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1)], barrio=["Vegueta"])
    calls: list[int] = []
    real = custom_area_service.check_area_file

    def _spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(custom_area_service, "check_area_file", _spy)

    def run(**areas: Any) -> Any:
        return preview_custom_areas(
            _request(path, **areas),
            geocoder=None,
            deployment=deployment,
            owner_id=None,
        )

    first = run(name_column="barrio")
    second = run(name_column="barrio")
    assert len(calls) == 1
    assert second.model_dump(mode="json") == first.model_dump(mode="json")
    assert (tmp_path / "cache" / "custom_area_preview").is_dir()

    run()  # a different name column is a different preview
    assert len(calls) == 2

    # The request is the config's shape, and only the fields the service reads
    # are the preview's identity: toggling the report choice is still a hit.
    run(name_column="barrio", report_by_areas=True, original_filename="d.geojson")
    assert len(calls) == 2


def test_a_new_area_file_rules_version_is_a_new_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preview's cache key carries the version kept beside ``check_area_file``."""
    deployment = DeploymentConfig(cache={"dir": str(tmp_path / "cache")})
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1)])
    calls: list[int] = []
    real = custom_area_service.check_area_file

    def _spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(custom_area_service, "check_area_file", _spy)

    def run() -> Any:
        return preview_custom_areas(
            _request(path), geocoder=None, deployment=deployment, owner_id=None
        )

    assert custom_area_service.AREA_FILE_RULES_VERSION is AREA_FILE_RULES_VERSION
    run()
    run()
    assert len(calls) == 1
    monkeypatch.setattr(
        custom_area_service, "AREA_FILE_RULES_VERSION", AREA_FILE_RULES_VERSION + 1
    )
    run()
    assert len(calls) == 2


def test_custom_areas_preview_cache_key_carries_the_display_shaping_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = DeploymentConfig(cache={"dir": str(tmp_path / "cache")})
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1)])
    calls: list[int] = []
    real = custom_area_service.check_area_file

    def _spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(custom_area_service, "check_area_file", _spy)

    def run() -> Any:
        return preview_custom_areas(
            _request(path), geocoder=None, deployment=deployment, owner_id=None
        )

    run()
    run()
    assert len(calls) == 1
    monkeypatch.setattr(
        custom_area_service,
        "PREVIEW_SHAPE_VERSION",
        custom_area_service.PREVIEW_SHAPE_VERSION + 1,
    )
    run()
    assert len(calls) == 2


def test_a_cached_preview_does_not_parse_the_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The region is parsed for the clip only, on a miss; a hit reads the cache."""
    deployment = DeploymentConfig(cache={"dir": str(tmp_path / "cache")})
    path = _write(tmp_path / "a.geojson", [box(0, 0, 0.5, 1)])
    parsed: list[int] = []
    real = custom_area_service.geometry_from_geojson

    def _spy(*args: Any, **kwargs: Any) -> Any:
        parsed.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(custom_area_service, "geometry_from_geojson", _spy)

    def run() -> Any:
        return preview_custom_areas(
            _request(path), geocoder=None, deployment=deployment, owner_id=None
        )

    assert run().model_dump(mode="json") == run().model_dump(mode="json")
    assert len(parsed) == 1


def test_only_the_part_of_an_area_outside_the_region_is_drawn_outside(
    tmp_path: Path,
) -> None:
    """A partly outside area draws what the clip cut off; one wholly inside, none."""
    path = _write(
        tmp_path / "a.geojson",
        [box(0.1, 0.1, 0.9, 0.9), box(0.5, 0.5, 1.5, 1.5)],
    )
    result = _preview(path)

    [part] = result.outside["features"]
    assert part["properties"] == {"row": 1}
    assert (
        shape(part["geometry"])
        .normalize()
        .equals_exact(box(0.5, 0.5, 1.5, 1.5).difference(REGION).normalize(), 1e-9)
    )


def test_custom_areas_preview_checks_the_file_kind_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {"uploads_dir": str(uploads)},
            "cache": {"dir": str(tmp_path / "cache")},
        }
    )
    path = _write(uploads / "a.geojson", [box(0, 0, 0.5, 1)])
    calls: list[str] = []
    real = upload_staging.ensure_single_file_vector_upload

    def _spy(path: Any, *, field_label: str) -> None:
        calls.append(field_label)
        real(path, field_label=field_label)

    monkeypatch.setattr(upload_staging, "ensure_single_file_vector_upload", _spy)
    monkeypatch.setattr(
        custom_area_service, "ensure_single_file_vector_upload", _spy, raising=False
    )
    preview_custom_areas(
        _request(path), geocoder=None, deployment=deployment, owner_id=None
    )
    assert calls == ["custom_areas.path"]


def test_custom_areas_preview_refuses_a_multi_file_dataset_without_uploads_dir(
    tmp_path: Path,
) -> None:
    """The custom-areas run always checks the file kind, so its preview does."""
    shapefile = tmp_path / "areas.shp"
    shapefile.write_bytes(b"")
    with pytest.raises(RegionResolutionError, match="single-file vector formats"):
        _preview(str(shapefile))


def test_region_preview_accepts_a_shapefile_path_without_uploads_dir(
    tmp_path: Path,
) -> None:
    """The region's run checks only when ``uploads_dir`` is set; so does its preview."""
    path = tmp_path / "region.shp"
    gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs="EPSG:4326").to_file(path)
    summary = preview_region(
        RegionPreviewRequest.model_validate(
            {"region": {"kind": "file", "path": str(path)}}
        ),
        geocoder=None,
        deployment=None,
        owner_id=None,
    )
    assert summary.area_sqkm > 0


def test_preview_returns_the_region_simplified_but_clips_on_the_full_one(
    tmp_path: Path,
) -> None:
    detailed = Point(0.5, 0.5).buffer(0.45, quad_segs=500)
    request = CustomAreasPreviewRequest.model_validate(
        {
            "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0], "buffer_m": 0},
            "areas": {"path": _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)])},
        }
    )
    summary = SimpleNamespace(
        geometry_geojson=shapely.geometry.mapping(detailed), preview_hash="h"
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(custom_area_service, "preview_region", lambda *a, **k: summary)
        result = preview_custom_areas(
            request, geocoder=None, deployment=None, owner_id=None
        )
    returned = shape(result.region)
    assert len(shapely.get_coordinates(returned)) < len(
        shapely.get_coordinates(detailed)
    )
    assert returned.symmetric_difference(detailed).area < 0.01 * detailed.area
    # the clip used the full geometry: the area's share is the detailed polygon's
    kept = result.areas["features"][0]["properties"]["analysed_share"]
    assert kept == pytest.approx(detailed.area / 1.0)


def test_a_different_region_geometry_is_a_different_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache identity is the geometry the areas were clipped to, not the request."""
    deployment = DeploymentConfig(cache={"dir": str(tmp_path / "cache")})
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)])
    calls: list[int] = []
    real_check = custom_area_service.check_area_file
    real_region = custom_area_service.preview_region
    geometry = {"value": box(0, 0, 1, 1)}

    def _spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real_check(*args, **kwargs)

    def _region(*args: Any, **kwargs: Any) -> Any:
        summary = real_region(*args, **kwargs)
        return summary.model_copy(
            update={"geometry_geojson": shapely.geometry.mapping(geometry["value"])}
        )

    monkeypatch.setattr(custom_area_service, "check_area_file", _spy)
    monkeypatch.setattr(custom_area_service, "preview_region", _region)

    def run() -> Any:
        return preview_custom_areas(
            _request(path), geocoder=None, deployment=deployment, owner_id=None
        )

    run()
    run()
    assert len(calls) == 1
    geometry["value"] = box(0, 0, 0.5, 1)  # same request, a different clip region
    run()
    assert len(calls) == 2


def test_a_region_preview_without_geometry_is_a_region_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)])
    real = custom_area_service.preview_region

    def _no_geometry(*args: Any, **kwargs: Any) -> Any:
        return real(*args, **kwargs).model_copy(update={"geometry_geojson": None})

    monkeypatch.setattr(custom_area_service, "preview_region", _no_geometry)
    with pytest.raises(RegionResolutionError):
        _preview(path)


def test_where_that_is_not_a_condition_is_refused_by_preview_and_loader(
    tmp_path: Path,
) -> None:
    from ghsci.api.errors import RegionResolutionError

    path = _write(tmp_path / "a.geojson", [box(0, 0, 1, 1)], kind=["a"], pop=[10])
    for where in ("kind", "pop"):
        with pytest.raises(RegionResolutionError, match="not a true/false condition"):
            _preview(path, where=where)
        with pytest.raises(
            ValueError, match="^CustomAreasLoader: .*not a true/false condition"
        ):
            _loader_batch(path, where=where)


def test_where_pandas_cannot_evaluate_is_refused_by_preview_and_loader(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path / "a.geojson", [box(0, 0, 1, 1)], kind=["a"], flag=[1], code=[3]
    )
    for where in ("kind is None", "kind is not None", "flag and 3", "code | 1"):
        with pytest.raises(RegionResolutionError, match="The where filter") as shown:
            _preview(path, where=where)
        assert "ROI" not in str(shown.value)
        with pytest.raises(ValueError, match="^CustomAreasLoader: the where filter"):
            _loader_batch(path, where=where)


def test_a_file_with_no_geometry_is_refused_by_preview_and_loader(
    tmp_path: Path,
) -> None:
    import pandas as pd
    import pyogrio

    path = tmp_path / "a.gpkg"
    pyogrio.write_dataframe(pd.DataFrame({"a": [1]}), path, driver="GPKG")
    with pytest.raises(RegionResolutionError, match="no shapes"):
        _preview(str(path))
    with pytest.raises(ValueError, match="^CustomAreasLoader: the file has no shapes"):
        _loader_batch(str(path))
