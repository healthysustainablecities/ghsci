"""Tier 2 — RegionLoader urban_clip parameter.

Covers the new ``UrbanClipSpec`` knob added for legacy parity
(M10.6.4): legacy v0's ``urban_intersection: true`` clips the base
region to a GHS Urban Centres polygon. Without it, Las Palmas
includes ~20% rural area not in the legacy reference; with it, the
v2 region matches legacy's urban-only footprint.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pytest
import shapely.wkb
from pydantic import ValidationError
from shapely.geometry import GeometryCollection, LineString, Point, box

from ghsci.loaders.builtins.region import (
    RegionFromFileSpec,
    RegionLoader,
    RegionLoaderParams,
    UrbanClipSpec,
    _coerce_to_polygonal,
)
from ghsci.loaders.types import LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)


def _make_ctx(params_dict: dict[str, Any], tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params=params_dict,
        started_at=datetime.now(UTC),
    )


def _write_urban_gpkg(
    path: Path, polygons: list[Any], attrs: list[dict[str, Any]] | None = None
) -> None:
    """Write a GeoPackage of urban polygons for the test's
    ``urban_clip.polygon_path`` to read back."""
    rows = attrs or [{} for _ in polygons]
    gdf = gpd.GeoDataFrame(rows, geometry=polygons, crs="EPSG:4326")
    gdf.to_file(path, driver="GPKG")


# ---- params validation -------------------------------------------


@pytest.mark.unit
def test_urban_clip_default_is_none() -> None:
    """Modern default is unset — existing configs untouched."""
    p = RegionLoaderParams(
        bbox=(-1.0, -1.0, 1.0, 1.0),
        feature_type_id=str(uuid4()),
    )
    assert p.urban_clip is None


@pytest.mark.unit
def test_urban_clip_extra_keys_rejected() -> None:
    """``UrbanClipSpec`` honors ``extra='forbid'`` — typos
    surface at config-load time, not silently."""
    with pytest.raises(ValidationError):
        UrbanClipSpec(polygon_path="/x.gpkg", layerr="oops")  # type: ignore[call-arg]


@pytest.mark.unit
def test_urban_clip_polygon_path_required() -> None:
    """``polygon_path`` is the only required field on UrbanClipSpec."""
    with pytest.raises(ValidationError):
        UrbanClipSpec()  # type: ignore[call-arg]


# ---- derive integration ------------------------------------------


@pytest.mark.unit
def test_derive_without_urban_clip_uses_bbox_unchanged(tmp_path: Path) -> None:
    """Default path: no urban_clip → derive emits the bbox polygon
    verbatim. Catches regressions where the new field would
    accidentally get applied even when None."""
    bbox = (-1.0, -1.0, 1.0, 1.0)
    ctx = _make_ctx(
        RegionLoaderParams(bbox=bbox, feature_type_id=str(uuid4())).model_dump(),
        tmp_path,
    )
    batch = RegionLoader().derive(ctx, upstreams={})
    [feat] = batch.features
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(box(*bbox))
    assert "urban_clip_polygon_path" not in feat.attributes_json


@pytest.mark.unit
def test_derive_with_urban_clip_intersects_with_polygon(tmp_path: Path) -> None:
    """Standard urban-clip case: bbox covers (0,0)→(2,2); urban
    polygon covers (1,1)→(3,3); intersection is (1,1)→(2,2)."""
    urban_path = tmp_path / "urban.gpkg"
    _write_urban_gpkg(urban_path, [box(1.0, 1.0, 3.0, 3.0)])

    p = RegionLoaderParams(
        bbox=(0.0, 0.0, 2.0, 2.0),
        feature_type_id=str(uuid4()),
        urban_clip=UrbanClipSpec(polygon_path=str(urban_path)),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})
    [feat] = batch.features

    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    expected = box(1.0, 1.0, 2.0, 2.0)
    assert geom.equals(expected)
    assert feat.attributes_json["urban_clip_polygon_path"] == str(urban_path)


@pytest.mark.unit
def test_derive_with_urban_clip_where_filter_selects_named_polygon(
    tmp_path: Path,
) -> None:
    """The ``where`` filter applies a pandas .query() to the urban
    polygons; only matching rows participate in the intersection."""
    urban_path = tmp_path / "urban.gpkg"
    _write_urban_gpkg(
        urban_path,
        polygons=[
            box(1.0, 1.0, 3.0, 3.0),  # "Las Palmas"
            box(10.0, 10.0, 11.0, 11.0),  # "Other City" — must be filtered out
        ],
        attrs=[{"name": "Las Palmas"}, {"name": "Other City"}],
    )

    p = RegionLoaderParams(
        bbox=(0.0, 0.0, 2.0, 2.0),
        feature_type_id=str(uuid4()),
        urban_clip=UrbanClipSpec(
            polygon_path=str(urban_path),
            where='name == "Las Palmas"',
        ),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})
    [feat] = batch.features

    # Should only include Las Palmas's intersection with bbox; the
    # "Other City" row is filtered out by `where`.
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(box(1.0, 1.0, 2.0, 2.0))
    assert feat.attributes_json["urban_clip_where"] == 'name == "Las Palmas"'


@pytest.mark.unit
def test_derive_urban_clip_where_no_match_raises_clear_error(tmp_path: Path) -> None:
    """A `where` that filters out everything is almost certainly
    a misconfigured filter — raise rather than silently emitting an
    empty region."""
    urban_path = tmp_path / "urban.gpkg"
    _write_urban_gpkg(urban_path, [box(1.0, 1.0, 3.0, 3.0)], [{"name": "Las Palmas"}])
    p = RegionLoaderParams(
        bbox=(0.0, 0.0, 2.0, 2.0),
        feature_type_id=str(uuid4()),
        urban_clip=UrbanClipSpec(
            polygon_path=str(urban_path), where='name == "Nonexistent City"'
        ),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    with pytest.raises(ValueError, match="zero rows"):
        RegionLoader().derive(ctx, upstreams={})


@pytest.mark.unit
def test_derive_urban_clip_disjoint_raises_clear_error(tmp_path: Path) -> None:
    """If the urban polygon doesn't intersect the base bbox at all,
    fail loud — almost always a wrong polygon file or wrong bbox."""
    urban_path = tmp_path / "urban.gpkg"
    _write_urban_gpkg(urban_path, [box(10.0, 10.0, 11.0, 11.0)])
    p = RegionLoaderParams(
        bbox=(0.0, 0.0, 1.0, 1.0),
        feature_type_id=str(uuid4()),
        urban_clip=UrbanClipSpec(polygon_path=str(urban_path)),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    with pytest.raises(ValueError, match="empty"):
        RegionLoader().derive(ctx, upstreams={})


@pytest.mark.unit
def test_derive_urban_clip_reprojects_non_4326(tmp_path: Path) -> None:
    """Urban polygon files are often in regional metric CRS
    (legacy GHS UCDB extracts can be in EPSG:54009 Mollweide).
    The clip helper reprojects to EPSG:4326 before intersecting."""
    urban_path = tmp_path / "urban.gpkg"
    # Write a polygon in EPSG:3857 (WebMercator). Intersecting it
    # with a 4326 bbox would silently produce empty without
    # reprojection (4326 lon/lat is in degrees, 3857 is in metres).
    poly_3857 = box(0.0, 0.0, 200_000.0, 200_000.0)  # ~equator, 0°-1.8°
    gdf = gpd.GeoDataFrame({}, geometry=[poly_3857], crs="EPSG:3857")
    gdf.to_file(urban_path, driver="GPKG")

    p = RegionLoaderParams(
        bbox=(0.5, 0.0, 1.5, 1.5),  # intersects the 3857 box once reprojected
        feature_type_id=str(uuid4()),
        urban_clip=UrbanClipSpec(polygon_path=str(urban_path)),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})
    [feat] = batch.features
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    # Non-empty intersection proves the reprojection happened (and
    # was correct enough that the box overlap survived).
    assert not geom.is_empty
    assert geom.area > 0


# ---- kind="file" alternative -------------------------------------


@pytest.mark.unit
def test_kind_file_requires_region_file() -> None:
    """``kind='file'`` without ``region_file`` is an obvious config
    error — fail at validation time."""
    with pytest.raises(ValidationError, match="region_file"):
        RegionLoaderParams(
            kind="file",
            feature_type_id=str(uuid4()),
        )


@pytest.mark.unit
def test_kind_bounds_rejects_region_file() -> None:
    """Setting ``kind='bounds'`` AND ``region_file`` is contradictory.
    Reject at config time so the user notices."""
    from ghsci.loaders.builtins.region import RegionFromFileSpec

    with pytest.raises(ValidationError, match="rejects region_file"):
        RegionLoaderParams(
            kind="bounds",
            bbox=(0.0, 0.0, 1.0, 1.0),
            feature_type_id=str(uuid4()),
            region_file=RegionFromFileSpec(polygon_path="/x.geojson"),
        )


@pytest.mark.unit
def test_kind_file_rejects_bbox() -> None:
    """Setting ``kind='file'`` AND ``bbox`` is contradictory."""
    from ghsci.loaders.builtins.region import RegionFromFileSpec

    with pytest.raises(ValidationError, match="rejects bbox"):
        RegionLoaderParams(
            kind="file",
            bbox=(0.0, 0.0, 1.0, 1.0),
            feature_type_id=str(uuid4()),
            region_file=RegionFromFileSpec(polygon_path="/x.geojson"),
        )


@pytest.mark.unit
def test_kind_unknown_rejected() -> None:
    """``kind='place'`` (deferred) and any unknown value rejected."""
    with pytest.raises(ValidationError, match="bounds.*file"):
        RegionLoaderParams(
            kind="place",
            feature_type_id=str(uuid4()),
        )


@pytest.mark.unit
def test_derive_kind_file_reads_polygon_from_disk(tmp_path: Path) -> None:
    """Standard kind='file' case: write a non-rectangular polygon to
    GeoPackage; loader reads it; emitted region geometry equals the
    input polygon."""
    from shapely.geometry import Polygon

    from ghsci.loaders.builtins.region import RegionFromFileSpec

    # Triangle — non-rectangular so the bbox would not match.
    triangle = Polygon([(0.0, 0.0), (2.0, 0.0), (1.0, 2.0)])
    region_path = tmp_path / "region.gpkg"
    _write_urban_gpkg(region_path, [triangle])  # reuse helper

    p = RegionLoaderParams(
        kind="file",
        feature_type_id=str(uuid4()),
        region_file=RegionFromFileSpec(polygon_path=str(region_path)),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})
    [feat] = batch.features
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(triangle)
    assert feat.attributes_json["kind"] == "file"
    assert feat.attributes_json["region_file_path"] == str(region_path)


@pytest.mark.unit
def test_derive_kind_file_with_where_filter(tmp_path: Path) -> None:
    """File polygon with multiple rows + where filter selects one."""
    from shapely.geometry import Polygon

    from ghsci.loaders.builtins.region import RegionFromFileSpec

    triangle_a = Polygon([(0.0, 0.0), (2.0, 0.0), (1.0, 2.0)])
    triangle_b = Polygon([(10.0, 10.0), (12.0, 10.0), (11.0, 12.0)])
    region_path = tmp_path / "region.gpkg"
    _write_urban_gpkg(
        region_path,
        polygons=[triangle_a, triangle_b],
        attrs=[{"name": "alpha"}, {"name": "beta"}],
    )

    p = RegionLoaderParams(
        kind="file",
        feature_type_id=str(uuid4()),
        region_file=RegionFromFileSpec(
            polygon_path=str(region_path), where='name == "beta"'
        ),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})
    geom = shapely.wkb.loads(bytes.fromhex(batch.features[0].geometry_wkb_hex))
    assert geom.equals(triangle_b)


@pytest.mark.unit
def test_derive_kind_file_plus_urban_clip(tmp_path: Path) -> None:
    """Two alternatives compose: kind='file' base region + urban_clip
    intersect cleanly. This is the legacy-equivalent recipe."""
    from shapely.geometry import box

    from ghsci.loaders.builtins.region import RegionFromFileSpec

    base_path = tmp_path / "base.gpkg"
    urban_path = tmp_path / "urban.gpkg"
    # Base = (0..2, 0..2); urban = (1..3, 1..3); intersection = (1..2, 1..2)
    _write_urban_gpkg(base_path, [box(0.0, 0.0, 2.0, 2.0)])
    _write_urban_gpkg(urban_path, [box(1.0, 1.0, 3.0, 3.0)])

    p = RegionLoaderParams(
        kind="file",
        feature_type_id=str(uuid4()),
        region_file=RegionFromFileSpec(polygon_path=str(base_path)),
        urban_clip=UrbanClipSpec(polygon_path=str(urban_path)),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})
    geom = shapely.wkb.loads(bytes.fromhex(batch.features[0].geometry_wkb_hex))
    assert geom.equals(box(1.0, 1.0, 2.0, 2.0))
    attrs = batch.features[0].attributes_json
    assert attrs["kind"] == "file"
    assert attrs["region_file_path"] == str(base_path)
    assert attrs["urban_clip_polygon_path"] == str(urban_path)


@pytest.mark.unit
def test_derive_kind_file_reprojects_non_4326(tmp_path: Path) -> None:
    """Region polygon files in non-EPSG:4326 CRS auto-reproject."""
    import geopandas as gpd
    from shapely.geometry import box

    from ghsci.loaders.builtins.region import RegionFromFileSpec

    region_path = tmp_path / "region_3857.gpkg"
    poly_3857 = box(0.0, 0.0, 200_000.0, 200_000.0)
    gpd.GeoDataFrame({}, geometry=[poly_3857], crs="EPSG:3857").to_file(
        region_path, driver="GPKG"
    )

    p = RegionLoaderParams(
        kind="file",
        feature_type_id=str(uuid4()),
        region_file=RegionFromFileSpec(polygon_path=str(region_path)),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})
    geom = shapely.wkb.loads(bytes.fromhex(batch.features[0].geometry_wkb_hex))
    # Reprojected polygon must be non-empty + within longitude
    # range [0, ~2°] (200km ≈ 1.8° at the equator).
    assert not geom.is_empty
    minx, _, maxx, _ = geom.bounds
    assert -1.0 < minx < 0.5 and 1.0 < maxx < 3.0


# ====================================================================
# Deep-test pass — branch & edge-case coverage (RegionLoader)
# ====================================================================


# ---- Tier A: _coerce_to_polygonal (pure shapely, no I/O) ----------


@pytest.mark.unit
def test_coerce_passes_through_polygon() -> None:
    poly = box(0.0, 0.0, 1.0, 1.0)
    assert _coerce_to_polygonal(poly, context="x").equals(poly)


@pytest.mark.unit
def test_coerce_extracts_polygon_from_mixed_collection() -> None:
    """A GeometryCollection mixing a polygon with a dangling line (the
    classic edge-touch ``intersection`` result) keeps only the polygon."""
    poly = box(0.0, 0.0, 1.0, 1.0)
    line = LineString([(2.0, 2.0), (3.0, 3.0)])
    result = _coerce_to_polygonal(GeometryCollection([poly, line]), context="x")
    assert result.equals(poly)


@pytest.mark.unit
def test_coerce_unions_multiple_polygon_parts_in_collection() -> None:
    a = box(0.0, 0.0, 1.0, 1.0)
    b = box(2.0, 2.0, 3.0, 3.0)
    line = LineString([(5.0, 5.0), (6.0, 6.0)])
    result = _coerce_to_polygonal(GeometryCollection([a, b, line]), context="x")
    assert result.geom_type == "MultiPolygon"
    assert result.contains(a.centroid) and result.contains(b.centroid)


@pytest.mark.unit
def test_coerce_collection_without_polygon_raises() -> None:
    gc = GeometryCollection([LineString([(0.0, 0.0), (1.0, 1.0)]), Point(2.0, 2.0)])
    with pytest.raises(ValueError, match="no polygonal area"):
        _coerce_to_polygonal(gc, context="ctx-label")


@pytest.mark.unit
def test_coerce_bare_linestring_raises() -> None:
    with pytest.raises(ValueError, match="no polygonal area"):
        _coerce_to_polygonal(LineString([(0.0, 0.0), (1.0, 1.0)]), context="x")


# ---- Tier B: _consistent_kind validator branches ------------------


@pytest.mark.unit
def test_bounds_requires_bbox() -> None:
    with pytest.raises(ValidationError, match="requires bbox"):
        RegionLoaderParams(kind="bounds", feature_type_id=str(uuid4()))


@pytest.mark.unit
def test_bounds_rejects_non_4326_crs() -> None:
    with pytest.raises(ValidationError, match="EPSG:4326"):
        RegionLoaderParams(
            kind="bounds",
            bbox=(0.0, 0.0, 1.0, 1.0),
            crs="EPSG:3857",
            feature_type_id=str(uuid4()),
        )


@pytest.mark.unit
def test_bounds_rejects_out_of_range_longitude() -> None:
    with pytest.raises(ValidationError, match="longitudes must be within"):
        RegionLoaderParams(bbox=(-181.0, 0.0, 1.0, 1.0), feature_type_id=str(uuid4()))


@pytest.mark.unit
def test_bounds_rejects_out_of_range_latitude() -> None:
    with pytest.raises(ValidationError, match="latitudes must be within"):
        RegionLoaderParams(bbox=(0.0, -1.0, 1.0, 91.0), feature_type_id=str(uuid4()))


# ---- Tier C: _read_polygon_from_file edges ------------------------


@pytest.mark.unit
def test_file_without_crs_metadata_assumed_4326(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A polygon file whose read returns ``crs=None`` is assumed EPSG:4326
    (set_crs labels, does NOT reproject — so coordinates are unchanged)."""
    gdf = gpd.GeoDataFrame({"x": [1]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs=None)
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    poly = RegionLoader._read_polygon_from_file("/fake.gpkg", None, None)
    # Coords intact → set_crs (label-only), not to_crs (transform).
    assert poly.equals(box(0.0, 0.0, 1.0, 1.0))


@pytest.mark.unit
def test_multi_row_file_unions_to_single_geometry(tmp_path: Path) -> None:
    """Several rows in the source union into one (Multi)Polygon."""
    path = tmp_path / "multi.gpkg"
    _write_urban_gpkg(path, [box(0.0, 0.0, 1.0, 1.0), box(2.0, 2.0, 3.0, 3.0)])
    poly = RegionLoader._read_polygon_from_file(str(path), None, None)
    assert poly.geom_type == "MultiPolygon"
    assert poly.contains(box(0.0, 0.0, 1.0, 1.0).centroid)
    assert poly.contains(box(2.0, 2.0, 3.0, 3.0).centroid)


@pytest.mark.unit
def test_multi_layer_gpkg_reads_named_layer(tmp_path: Path) -> None:
    """The ``layer`` kwarg is threaded to ``read_file`` — the named layer
    is read, not the first."""
    path = tmp_path / "multi_layer.gpkg"
    gpd.GeoDataFrame(
        {"n": ["a"]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG", layer="layer_a")
    gpd.GeoDataFrame(
        {"n": ["b"]}, geometry=[box(5.0, 5.0, 6.0, 6.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG", layer="layer_b")

    poly = RegionLoader._read_polygon_from_file(str(path), "layer_b", None)
    assert poly.equals(box(5.0, 5.0, 6.0, 6.0))


@pytest.mark.unit
def test_derive_kind_file_records_layer_attr(tmp_path: Path) -> None:
    """``region_file.layer`` lands in attributes_json for lineage."""
    path = tmp_path / "multi_layer.gpkg"
    gpd.GeoDataFrame(
        {"n": ["a"]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG", layer="layer_a")
    gpd.GeoDataFrame(
        {"n": ["b"]}, geometry=[box(5.0, 5.0, 6.0, 6.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG", layer="layer_b")

    p = RegionLoaderParams(
        kind="file",
        region_file=RegionFromFileSpec(polygon_path=str(path), layer="layer_b"),
        feature_type_id=str(uuid4()),
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    [feat] = RegionLoader().derive(ctx, upstreams={}).features
    assert feat.attributes_json["kind"] == "file"
    assert feat.attributes_json["region_file_layer"] == "layer_b"


# ---- Geometry/CRS invariants on the emitted feature ----------------


@pytest.mark.unit
def test_derive_bounds_emits_4326_wkb_with_fixed_record_ref(tmp_path: Path) -> None:
    """The region feature carries the canonical record_ref and round-trips
    to the bbox geometry in EPSG:4326."""
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    bbox = (-15.5, 28.0, -15.3, 28.2)
    ctx = _make_ctx(
        RegionLoaderParams(bbox=bbox, feature_type_id=str(uuid4())).model_dump(),
        tmp_path,
    )
    [feat] = RegionLoader().derive(ctx, upstreams={}).features
    assert feat.source_record_ref == REGION_SOURCE_RECORD_REF
    assert feat.valid_from == ctx.started_at
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(box(*bbox))
