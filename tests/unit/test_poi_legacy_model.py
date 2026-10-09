"""Tier 2 — destinations made the way legacy GHSCI's OSM import presents them
(``osm_model="legacy"``).

Legacy reads OSM through osm2pgsql into a point and a polygon table and builds each
destination from them (``_05_compile_destinations``): a node as it is, an area as
``ST_Centroid`` of the projected geometry, one row per outer ring of a multipolygon,
no lines, and no ``supermarket`` tag (the column is added empty). ghsci's own model
puts a point on the surface of each element, clipped to the study area, one per
element, lines included. These tests pin both on a small extract, the references of
the extra destinations, and that an unset model leaves the loader parameters alone.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyproj
import pytest
import shapely
import shapely.geometry as sg
import shapely.ops

from ghsci.loaders.builtins.poi import PoiLoader, PoiLoaderParams
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    ConfigSnapshotId,
    CuratedWriteBatch,
    DataSourceId,
    IngestionRunId,
    LoaderContext,
    ProjectId,
    StandardizedAsset,
)
from tests.unit.test_sample_point_loader import _make_region_upstream_box

pytestmark = pytest.mark.unit

METRIC = "EPSG:5635"
# Las Palmas, as the project's own metric CRS (UTM 28N / REGCAN95) covers it.
_TO_METRIC = pyproj.Transformer.from_crs("EPSG:4326", METRIC, always_xy=True)
_TO_LONLAT = pyproj.Transformer.from_crs(METRIC, "EPSG:4326", always_xy=True)
LON, LAT = -15.43, 28.10


def _lonlat(geometry: Any) -> Any:
    """A geometry given in the metric CRS, as lon/lat."""
    return shapely.ops.transform(_TO_LONLAT.transform, geometry)


X0, Y0 = _TO_METRIC.transform(LON, LAT)
# An L: its centroid is inside the elbow's notch side, its point on the surface is not the same.
L_SHAPE = sg.Polygon(
    [
        (X0, Y0),
        (X0 + 100, Y0),
        (X0 + 100, Y0 + 20),
        (X0 + 20, Y0 + 20),
        (X0 + 20, Y0 + 100),
        (X0, Y0 + 100),
    ]
)
PART_A = sg.box(X0 + 300, Y0, X0 + 340, Y0 + 40)
PART_B = sg.box(X0 + 500, Y0, X0 + 560, Y0 + 60)


def _write_osm(path: Path) -> None:
    from ghsci.storage.duckdb.spatial_session import spatial_session

    node = sg.Point(LON, LAT + 0.001)
    platform = sg.LineString([(LON + 0.002, LAT), (LON + 0.002, LAT + 0.0005)])
    odd = sg.Point(LON, LAT + 0.0015)
    rows = [
        ("node/1", {"shop": "supermarket"}, node),
        ("way/2", {"shop": "supermarket"}, _lonlat(L_SHAPE)),
        ("way/3", {"public_transport": "platform", "bus": "yes"}, platform),
        (
            "relation/4",
            {"shop": "supermarket", "type": "multipolygon"},
            sg.MultiPolygon([_lonlat(PART_A), _lonlat(PART_B)]),
        ),
        ("node/5", {"supermarket": "yes"}, odd),
    ]
    values = ",\n".join(
        "('{fid}', MAP([{keys}], [{vals}]), ST_GeomFromText('{wkt}'))".format(
            fid=fid,
            keys=", ".join(f"'{k}'" for k in tags),
            vals=", ".join(f"'{v}'" for v in tags.values()),
            wkt=geometry.wkt,
        )
        for fid, tags, geometry in rows
    )
    with spatial_session() as con:
        con.execute(
            f"COPY (SELECT * FROM (VALUES {values}) AS t(feature_id, tags, geometry)) "
            f"TO '{path}' (FORMAT PARQUET)"
        )


def _osm_upstream(parquet: Path) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    return LoaderRunResult(
        loader_cls=type("FakeOsm", (), {}),
        spec=LoaderSpec(
            provider="OpenStreetMap",
            integration_role="osm",
            transformation_steps=["raw_fetch", "standardize", "to_curated"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={},
        standardized_asset=StandardizedAsset(
            path=parquet,
            contract="vector_v1",
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
        ),
    )


def _derive(tmp_path: Path, **params: Any) -> dict[str, Any]:
    """``{source_record_ref: point (lon/lat)}`` of the destinations derived."""
    parquet = tmp_path / "osm.parquet"
    _write_osm(parquet)
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=PoiLoaderParams(
            feature_type_id=str(uuid4()), conflation="none", **params
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = PoiLoader().derive(
        ctx,
        {
            "region": _make_region_upstream_box(
                sg.box(LON - 0.01, LAT - 0.01, LON + 0.02, LAT + 0.01)
            ),
            "osm": _osm_upstream(parquet),
        },
    )
    return {
        f.source_record_ref: shapely.from_wkb(bytes.fromhex(f.geometry_wkb_hex))
        for f in batch.features
    }


def _metric(point: Any) -> Any:
    return shapely.ops.transform(_TO_METRIC.transform, point)


# ---------------------------------------------------------------------------


def test_the_ghsci_model_puts_a_point_on_every_element_lines_and_the_supermarket_key_included(
    tmp_path: Path,
) -> None:
    refs = sorted(_derive(tmp_path))
    assert refs == [
        "poi_node_1_fresh_food_market",
        "poi_node_5_fresh_food_market",  # supermarket=yes alone matches
        "poi_relation_4_fresh_food_market",  # one destination for the two rings
        "poi_way_2_fresh_food_market",
        "poi_way_3_pt_any",  # a platform drawn as a line
    ]


def test_the_legacy_model_reads_only_nodes_and_areas_and_splits_a_multipolygon(
    tmp_path: Path,
) -> None:
    refs = sorted(_derive(tmp_path, osm_model="legacy", metric_crs=METRIC))
    assert refs == [
        "poi_node_1_fresh_food_market",
        "poi_relation_4_fresh_food_market_part0",
        "poi_relation_4_fresh_food_market_part1",
        "poi_way_2_fresh_food_market",
    ]


def test_the_legacy_model_puts_an_area_at_the_centroid_of_its_projected_geometry(
    tmp_path: Path,
) -> None:
    points = _derive(tmp_path, osm_model="legacy", metric_crs=METRIC)
    for ref, area in (
        ("poi_way_2_fresh_food_market", L_SHAPE),
        ("poi_relation_4_fresh_food_market_part0", PART_A),
        ("poi_relation_4_fresh_food_market_part1", PART_B),
    ):
        got = _metric(points[ref])
        assert got.distance(area.centroid) < 5e-3, ref  # a 4326 round trip is ~1.4 mm
    # ...which for an L is not where ghsci puts its point
    (tmp_path / "own").mkdir()
    own = _derive(tmp_path / "own")["poi_way_2_fresh_food_market"]
    assert _metric(own).distance(L_SHAPE.centroid) > 1.0


def test_a_node_stays_where_it_is(tmp_path: Path) -> None:
    got = _derive(tmp_path, osm_model="legacy", metric_crs=METRIC)[
        "poi_node_1_fresh_food_market"
    ]
    assert (got.x, got.y) == pytest.approx((LON, LAT + 0.001), abs=1e-12)


def test_the_unset_model_leaves_the_loader_parameters_as_they_were() -> None:
    plain = PoiLoaderParams(feature_type_id=str(uuid4()))
    assert "osm_model" not in plain.model_dump()
    assert "metric_crs" not in plain.model_dump()
    ruled = PoiLoaderParams(
        feature_type_id=str(uuid4()), osm_model="legacy", metric_crs=METRIC
    )
    dumped = ruled.model_dump(mode="json")
    assert (dumped["osm_model"], dumped["metric_crs"]) == ("legacy", METRIC)
    assert PoiLoaderParams.model_validate(dumped) == ruled
