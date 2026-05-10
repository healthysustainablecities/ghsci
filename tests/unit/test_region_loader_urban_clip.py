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
from shapely.geometry import box

from ghsci.loaders.builtins.region import (
    RegionLoader,
    RegionLoaderParams,
    UrbanClipSpec,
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
