"""Tier 2 — RegionLoader unit tests.

Covers the loader-level concerns: the ``_consistent_kind`` validator branches
and ``derive`` emitting one EPSG:4326 region feature with the right
``attributes_json``. The reusable geometry helpers and ``resolve_roi`` itself
are tested in ``test_roi.py``.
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

from ghsci.loaders.builtins.region import RegionLoader, RegionLoaderParams
from ghsci.loaders.types import LoaderContext
from ghsci.roi import BoundsSpec, FileSpec, GeoJSONSpec, WKTSpec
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


def _write_gpkg(
    path: Path, polygons: list[Any], attrs: list[dict[str, Any]] | None = None
) -> None:
    rows = attrs or [{} for _ in polygons]
    gpd.GeoDataFrame(rows, geometry=polygons, crs="EPSG:4326").to_file(
        path, driver="GPKG"
    )


def _polygon_geojson() -> dict[str, Any]:
    return {
        "type": "Polygon",
        "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]],
    }


def _derive(p: RegionLoaderParams, tmp_path: Path) -> Any:
    # These helpers assert the single analysis-region feature; pin buffer_m=0
    # (the loader default is 1600, which would also emit a buffered feature).
    # The buffered path has its own dedicated test.
    p = p.model_copy(update={"buffer_m": 0.0})
    [feat] = (
        RegionLoader()
        .derive(_make_ctx(p.model_dump(), tmp_path), upstreams={})
        .features
    )
    return feat


# ---- _consistent_kind validator ----------------------------------


@pytest.mark.unit
def test_kind_requires_matching_field() -> None:
    for kind in ("file", "place", "wkt", "geojson"):
        with pytest.raises(ValidationError, match=f"requires the {kind!r} field"):
            RegionLoaderParams(kind=kind, feature_type_id=str(uuid4()))
    with pytest.raises(ValidationError, match="requires the 'bounds' field"):
        RegionLoaderParams(kind="bounds", feature_type_id=str(uuid4()))


@pytest.mark.unit
def test_kind_rejects_other_source_fields() -> None:
    with pytest.raises(ValidationError, match="rejects the 'file' field"):
        RegionLoaderParams(
            kind="bounds",
            bounds=BoundsSpec(bbox=(0.0, 0.0, 1.0, 1.0)),
            file=FileSpec(path="/x.geojson"),
            feature_type_id=str(uuid4()),
        )
    with pytest.raises(ValidationError, match="rejects the 'bounds' field"):
        RegionLoaderParams(
            kind="file",
            file=FileSpec(path="/x.geojson"),
            bounds=BoundsSpec(bbox=(0.0, 0.0, 1.0, 1.0)),
            feature_type_id=str(uuid4()),
        )
    with pytest.raises(ValidationError, match="rejects the 'wkt' field"):
        RegionLoaderParams(
            kind="geojson",
            geojson=GeoJSONSpec(geojson=_polygon_geojson()),
            wkt=WKTSpec(wkt="POLYGON((0 0,1 0,1 1,0 1,0 0))"),
            feature_type_id=str(uuid4()),
        )


@pytest.mark.unit
def test_kind_unknown_rejected() -> None:
    with pytest.raises(ValidationError, match="bounds.*file.*place.*wkt.*geojson"):
        RegionLoaderParams(kind="hexgrid", feature_type_id=str(uuid4()))


@pytest.mark.unit
def test_bounds_rejects_non_4326_crs() -> None:
    with pytest.raises(ValidationError, match="EPSG:4326"):
        RegionLoaderParams(
            kind="bounds",
            bounds=BoundsSpec(bbox=(0.0, 0.0, 1.0, 1.0), crs="EPSG:3857"),
            feature_type_id=str(uuid4()),
        )


@pytest.mark.unit
def test_bounds_rejects_out_of_range_bbox() -> None:
    with pytest.raises(ValidationError, match="longitudes must be within"):
        RegionLoaderParams(
            bounds=BoundsSpec(bbox=(-181.0, 0.0, 1.0, 1.0)),
            feature_type_id=str(uuid4()),
        )
    with pytest.raises(ValidationError, match="latitudes must be within"):
        RegionLoaderParams(
            bounds=BoundsSpec(bbox=(0.0, -1.0, 1.0, 91.0)),
            feature_type_id=str(uuid4()),
        )


# ---- derive ------------------------------------------------------


@pytest.mark.unit
def test_derive_bounds_emits_4326_wkb_with_fixed_record_ref(tmp_path: Path) -> None:
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    bbox = (-15.5, 28.0, -15.3, 28.2)
    p = RegionLoaderParams(bounds=BoundsSpec(bbox=bbox), feature_type_id=str(uuid4()))
    feat = _derive(p, tmp_path)
    assert feat.source_record_ref == REGION_SOURCE_RECORD_REF
    assert feat.attributes_json == {
        "kind": "bounds",
        "bbox": [-15.5, 28.0, -15.3, 28.2],
        "crs": "EPSG:4326",
    }
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(box(*bbox))


@pytest.mark.unit
def test_derive_without_buffer_emits_single_feature(tmp_path: Path) -> None:
    p = RegionLoaderParams(
        bounds=BoundsSpec(bbox=(-15.5, 28.0, -15.3, 28.2)),
        feature_type_id=str(uuid4()),
        buffer_m=0.0,  # default is 1600; disable to assert the single-feature case
    )
    features = (
        RegionLoader()
        .derive(_make_ctx(p.model_dump(), tmp_path), upstreams={})
        .features
    )
    assert len(features) == 1


@pytest.mark.unit
def test_derive_with_buffer_emits_buffered_acquisition_feature(tmp_path: Path) -> None:
    from ghsci.loaders.builtins.region import (
        REGION_BUFFERED_SOURCE_RECORD_REF,
        REGION_SOURCE_RECORD_REF,
    )

    bbox = (-15.5, 28.0, -15.3, 28.2)
    p = RegionLoaderParams(
        bounds=BoundsSpec(bbox=bbox),
        feature_type_id=str(uuid4()),
        buffer_m=1600.0,
        buffer_crs="EPSG:32628",
    )
    features = (
        RegionLoader()
        .derive(_make_ctx(p.model_dump(), tmp_path), upstreams={})
        .features
    )
    by_ref = {f.source_record_ref: f for f in features}
    assert set(by_ref) == {
        REGION_SOURCE_RECORD_REF,
        REGION_BUFFERED_SOURCE_RECORD_REF,
    }

    analysis = shapely.wkb.loads(
        bytes.fromhex(by_ref[REGION_SOURCE_RECORD_REF].geometry_wkb_hex)
    )
    buffered = shapely.wkb.loads(
        bytes.fromhex(by_ref[REGION_BUFFERED_SOURCE_RECORD_REF].geometry_wkb_hex)
    )
    # The analysis region is unbuffered (exactly the bbox); the buffered region
    # is strictly larger and contains it.
    assert analysis.equals(box(*bbox))
    assert buffered.area > analysis.area
    assert buffered.contains(analysis)

    buf_attrs = by_ref[REGION_BUFFERED_SOURCE_RECORD_REF].attributes_json
    assert buf_attrs["buffered_from"] == REGION_SOURCE_RECORD_REF
    assert buf_attrs["buffer_m"] == 1600.0
    assert buf_attrs["buffer_crs"] == "EPSG:32628"


@pytest.mark.unit
def test_buffer_m_default_is_the_single_legacy_constant() -> None:
    """One source of truth: the region's ``buffer_m`` AND the loader param both
    default to ``LEGACY_STUDY_BUFFER_M`` (1600). Guards against the default
    drifting or the two diverging again."""
    from ghsci.roi._geometry import LEGACY_STUDY_BUFFER_M
    from ghsci.settings.region import RegionFromBounds

    assert LEGACY_STUDY_BUFFER_M == 1600.0
    assert RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)).buffer_m == LEGACY_STUDY_BUFFER_M
    assert (
        RegionLoaderParams(
            bounds=BoundsSpec(bbox=(0.0, 0.0, 1.0, 1.0)),
            feature_type_id=str(uuid4()),
        ).buffer_m
        == LEGACY_STUDY_BUFFER_M
    )


@pytest.mark.unit
def test_fingerprint_shifts_when_buffer_changes() -> None:
    fp = RegionLoader.source_fingerprint
    base = RegionLoaderParams(
        bounds=BoundsSpec(bbox=(-15.5, 28.0, -15.3, 28.2)),
        feature_type_id=str(uuid4()),
        buffer_m=0.0,
    ).model_dump(mode="json")
    buffered = {**base, "buffer_m": 1600.0}
    assert fp(base) != fp(buffered)
    assert fp(buffered) == fp(buffered)


@pytest.mark.unit
def test_derive_rejects_bad_feature_type_id(tmp_path: Path) -> None:
    ctx = _make_ctx(
        RegionLoaderParams(
            bounds=BoundsSpec(bbox=(0.0, 0.0, 1.0, 1.0)),
            feature_type_id=str(uuid4()),
        ).model_dump(),
        tmp_path,
    )
    ctx.params["feature_type_id"] = "not-a-uuid"
    with pytest.raises(ValueError, match="badly formed hexadecimal UUID|string"):
        RegionLoader().derive(ctx, upstreams={})


@pytest.mark.unit
def test_derive_file_reads_polygon_and_records_crs_lineage(tmp_path: Path) -> None:
    from shapely.geometry import Polygon

    triangle = Polygon([(0.0, 0.0), (2.0, 0.0), (1.0, 2.0)])
    region_path = tmp_path / "region.gpkg"
    _write_gpkg(region_path, [triangle])

    p = RegionLoaderParams(
        kind="file",
        file=FileSpec(path=str(region_path)),
        feature_type_id=str(uuid4()),
    )
    feat = _derive(p, tmp_path)
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(triangle)
    assert feat.attributes_json["kind"] == "file"
    # The resolver stages every upload to a fresh random path, so a path on the
    # feature made identical bytes a different feature on every apply.
    assert "path" not in feat.attributes_json
    copy = tmp_path / "staged_copy.gpkg"
    copy.write_bytes(region_path.read_bytes())
    again = _derive(p.model_copy(update={"file": FileSpec(path=str(copy))}), tmp_path)
    assert again.attributes_json == feat.attributes_json
    assert again.geometry_wkb_hex == feat.geometry_wkb_hex
    assert feat.attributes_json["declared_crs"] == "EPSG:4326"
    assert feat.attributes_json["source_crs_used"] is False
    assert "source_crs" not in feat.attributes_json
    # output_crs is omitted — it is always EPSG:4326 (== crs).
    assert "output_crs" not in feat.attributes_json


@pytest.mark.unit
def test_derive_file_records_source_crs_when_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gdf = gpd.GeoDataFrame(
        {"x": [1]}, geometry=[box(0.0, 0.0, 1000.0, 1000.0)], crs=None
    )
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    p = RegionLoaderParams(
        kind="file",
        file=FileSpec(path="/fake.gpkg", source_crs="EPSG:3857"),
        feature_type_id=str(uuid4()),
    )
    feat = _derive(p, tmp_path)
    assert feat.attributes_json["source_crs"] == "EPSG:3857"
    assert feat.attributes_json["source_crs_used"] is True
    assert "declared_crs" not in feat.attributes_json


@pytest.mark.unit
def test_derive_file_with_where_filter(tmp_path: Path) -> None:
    from shapely.geometry import Polygon

    tri_a = Polygon([(0.0, 0.0), (2.0, 0.0), (1.0, 2.0)])
    tri_b = Polygon([(10.0, 10.0), (12.0, 10.0), (11.0, 12.0)])
    region_path = tmp_path / "region.gpkg"
    _write_gpkg(region_path, [tri_a, tri_b], [{"name": "alpha"}, {"name": "beta"}])

    p = RegionLoaderParams(
        kind="file",
        file=FileSpec(path=str(region_path), where='name == "beta"'),
        feature_type_id=str(uuid4()),
    )
    feat = _derive(p, tmp_path)
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(tri_b)
    assert feat.attributes_json["where"] == 'name == "beta"'


@pytest.mark.unit
def test_derive_file_records_layer_attr(tmp_path: Path) -> None:
    path = tmp_path / "multi_layer.gpkg"
    gpd.GeoDataFrame(
        {"n": ["a"]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG", layer="layer_a")
    gpd.GeoDataFrame(
        {"n": ["b"]}, geometry=[box(5.0, 5.0, 6.0, 6.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG", layer="layer_b")

    p = RegionLoaderParams(
        kind="file",
        file=FileSpec(path=str(path), layer="layer_b"),
        feature_type_id=str(uuid4()),
    )
    feat = _derive(p, tmp_path)
    assert feat.attributes_json["layer"] == "layer_b"


@pytest.mark.unit
def test_derive_wkt_emits_region(tmp_path: Path) -> None:
    p = RegionLoaderParams(
        kind="wkt",
        wkt=WKTSpec(wkt="POLYGON((0 0,2 0,2 2,0 2,0 0))"),
        feature_type_id=str(uuid4()),
    )
    feat = _derive(p, tmp_path)
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(box(0.0, 0.0, 2.0, 2.0))
    # The full WKT string is NOT stored (geometry is in geometry_wkb_hex); a
    # default-4326 source CRS records nothing extra.
    assert feat.attributes_json == {"kind": "wkt", "crs": "EPSG:4326"}


@pytest.mark.unit
def test_derive_wkt_records_non_default_source_crs(tmp_path: Path) -> None:
    # A ~1 km box in EPSG:3857 near the origin reprojects to tiny lon/lat.
    p = RegionLoaderParams(
        kind="wkt",
        wkt=WKTSpec(wkt="POLYGON((0 0,1000 0,1000 1000,0 1000,0 0))", crs="EPSG:3857"),
        feature_type_id=str(uuid4()),
    )
    feat = _derive(p, tmp_path)
    assert feat.attributes_json["source_crs"] == "EPSG:3857"


@pytest.mark.unit
def test_derive_geojson_emits_region(tmp_path: Path) -> None:
    p = RegionLoaderParams(
        kind="geojson",
        geojson=GeoJSONSpec(geojson=_polygon_geojson()),
        feature_type_id=str(uuid4()),
    )
    feat = _derive(p, tmp_path)
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(box(0.0, 0.0, 2.0, 2.0))
    assert feat.attributes_json == {
        "kind": "geojson",
        "crs": "EPSG:4326",
        "geojson_type": "Polygon",
    }


@pytest.mark.unit
def test_derive_wkt_rejects_invalid_lonlat(tmp_path: Path) -> None:
    p = RegionLoaderParams(
        kind="wkt",
        wkt=WKTSpec(
            wkt=(
                "POLYGON((400000 5000000,401000 5000000,401000 5001000,"
                "400000 5001000,400000 5000000))"
            )
        ),
        feature_type_id=str(uuid4()),
    )
    with pytest.raises(ValueError, match="outside valid lon/lat ranges"):
        RegionLoader().derive(_make_ctx(p.model_dump(), tmp_path), upstreams={})


@pytest.mark.unit
def test_derive_geojson_rejects_non_polygon(tmp_path: Path) -> None:
    p = RegionLoaderParams(
        kind="geojson",
        geojson=GeoJSONSpec(geojson={"type": "Point", "coordinates": [0, 0]}),
        feature_type_id=str(uuid4()),
    )
    with pytest.raises(ValueError, match="no polygonal area"):
        RegionLoader().derive(_make_ctx(p.model_dump(), tmp_path), upstreams={})


def test_external_file_reports_only_for_kind_file() -> None:
    """Raw-zone inventory: kind="file" reports the polygon file (format from
    its suffix); every other kind reads no external files."""
    from ghsci.loaders.builtins.region import RegionLoader

    reports = RegionLoader.external_file_reports(
        {"kind": "file", "file": {"path": "/data/boundary.geojson"}}
    )
    assert len(reports) == 1
    assert str(reports[0].path) == "/data/boundary.geojson"
    assert reports[0].format == "geojson"

    assert (
        RegionLoader.external_file_reports(
            {"kind": "bounds", "bounds": {"bbox": [0, 0, 1, 1]}}
        )
        == []
    )
