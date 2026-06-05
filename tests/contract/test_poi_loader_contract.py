"""Tier 3 — PoiLoader end-to-end against project_backend.

Synthesizes a tiny QuackOSM-shaped GeoParquet via DuckDB-spatial
directly (sidesteps the QuackOSM upstream's API breakage and keeps
the test hermetic), then exercises PoiLoader.derive() and the
round-trip into curated.feature on both backends."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.poi import PoiLoader, PoiLoaderParams
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext, StandardizedAsset
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(project_id), project_id
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path / "data"),
                    "global_db_path": str(tmp_path / "data" / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "data" / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(project_id), project_id
        finally:
            backend.close()


def _make_synthetic_osm_parquet(parquet_path: Path) -> None:
    """Write a QuackOSM-shaped parquet (tags MAP, geometry WKB,
    feature_id "node/N" / "way/N") with a handful of POIs scattered
    near (lon=12.5, lat=45.0). Uses the architecture-sanctioned
    spatial_session helper rather than importing duckdb directly."""
    from ghsci.storage.duckdb.spatial_session import spatial_session

    with spatial_session() as con:
        _seed_synthetic_osm(con, parquet_path)


def _seed_synthetic_osm(con: Any, parquet_path: Path) -> None:
    con.execute(
        """
        CREATE TABLE osm_features AS
        SELECT
            feature_id::VARCHAR AS feature_id,
            tags::MAP(VARCHAR, VARCHAR) AS tags,
            ST_GeomFromText(wkt) AS geometry
        FROM (VALUES
            -- A cafe (node)
            ('node/1', MAP(['amenity', 'name'], ['cafe', 'Bar Centrale']),
             'POINT (12.5000 45.0000)'),
            -- A supermarket node + a polygon way for the SAME supermarket
            -- ~5 m apart → dedup should collapse to the polygon
            -- (fresh_food_market sets prefer=polygon). The way is a
            -- REAL polygon — codex slice-3 review #1 caught that the
            -- prior version of this fixture used a POINT for `way/3`
            -- and silently masked the polygon-emitted-as-polygon bug.
            ('node/2', MAP(['shop', 'name'], ['supermarket', 'Coop']),
             'POINT (12.5010 45.0000)'),
            ('way/3', MAP(['shop', 'name'], ['supermarket', 'Coop']),
             'POLYGON ((12.501 45.0, 12.5012 45.0, 12.5012 45.0001, 12.501 45.0001, 12.501 45.0))'),
            -- A bus stop (node) — pt_any
            ('node/4', MAP(['highway', 'name'], ['bus_stop', 'Stop A']),
             'POINT (12.5020 45.0000)'),
            -- A residential road — should NOT match any category.
            ('way/5', MAP(['highway'], ['residential']),
             'POINT (12.5030 45.0000)'),
            -- A pub (node) far from the cafe — distinct POI.
            ('node/6', MAP(['amenity', 'name'], ['pub', 'The Anchor']),
             'POINT (12.5060 45.0000)')
        ) AS t(feature_id, tags, wkt)
        """
    )
    con.execute(f"COPY osm_features TO '{parquet_path}' (FORMAT 'parquet')")


def _seed_poi_feature_type_and_source(backend: Any) -> tuple[Any, Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="poi",
        name="POI",
        geometry_family="point",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="osm_pois",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader="PoiLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "OpenStreetMap",
            "attribution": "© OpenStreetMap contributors",
            "license": "ODbL-1.0",
            "citations": ["https://www.openstreetmap.org/copyright"],
        },
    )
    return ftype, source


# AOI polygon: 12.49..12.51 lon × 44.99..45.01 lat (covers all
# synthetic POIs). Generated via
# ``shapely.wkb.dumps(shapely.geometry.box(...)).hex()``.
_AOI_WKB_HEX = (
    "0103000000010000000500000085EB51B81E0529401F85EB51B87E464085EB51B81"
    "E052940E17A14AE478146407B14AE47E1FA2840E17A14AE478146407B14AE47E1FA"
    "28401F85EB51B87E464085EB51B81E0529401F85EB51B87E4640"
)


def _make_region_upstream(backend: Any) -> LoaderRunResult:
    """Build a LoaderRunResult that mimics RegionLoader having
    written a single AOI polygon — what the shared
    ``_upstreams.region_polygon`` helper expects to read."""
    from ghsci.loaders.decorator import LoaderSpec

    region_ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    region_source = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="x",
        storage_type="vector",
        integration_role="region",
        loader="RegionLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    from ghsci.storage.interfaces.feature import FeatureWrite

    [region_feature] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ftype.id,
                type_slug="region",
                source_id=region_source.id,
                ingestion_run_id=IngestionRunId(uuid4()),
                geometry_wkb_hex=_AOI_WKB_HEX,
                source_record_ref="project_region",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=region_feature.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [region_feature]},
    )


def _make_osm_upstream(parquet_path: Path) -> LoaderRunResult:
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
            path=parquet_path,
            contract="vector_v1",
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
        ),
    )


@pytest.mark.contract
def test_poi_loader_derives_categorized_features_from_synthetic_parquet(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend

    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_osm_parquet(parquet_path)

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)

    poi_ftype, poi_source = _seed_poi_feature_type_and_source(backend)

    ctx = LoaderContext(
        project_id=project_id,
        source_id=poi_source.id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=PoiLoaderParams(
            feature_type_id=str(poi_ftype.id),
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = PoiLoader().derive(ctx, {"region": region_upstream, "osm": osm_upstream})

    # Expected POIs (after dedup):
    # - 1 cafe (node/1)
    # - 1 fresh_food_market (way/3 wins over node/2 — prefer=polygon)
    # - 1 pt_any (node/4 — bus stop)
    # - 1 pub (node/6)
    # = 4 POI features. residential road is unmatched.
    by_category = {f.attributes_json["category_id"]: f for f in batch.features}
    assert set(by_category.keys()) == {
        "cafe",
        "fresh_food_market",
        "pt_any",
        "pub",
    }

    # The deduplicated supermarket should be the way (polygon) per
    # prefer=polygon — verify via the recorded source_element_type
    # quality flag.
    fresh_food = by_category["fresh_food_market"]
    assert fresh_food.attributes_json["osm_element_type"] == "way"
    assert fresh_food.attributes_json["osm_element_id"] == "3"
    assert fresh_food.attributes_json["quality_flags"]["source_element_type"] == "way"

    cafe = by_category["cafe"]
    assert cafe.name == "Bar Centrale"
    assert cafe.attributes_json["quality_flags"]["has_name"] is True
    assert cafe.attributes_json["quality_flags"]["has_address"] is False


@pytest.mark.contract
def test_poi_loader_round_trips_through_backend(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The CuratedWriteBatch from PoiLoader.derive flows through
    backend.apply_curated_write_batch and lands in curated.feature
    queryable via list_current_features."""
    backend, project_id = project_backend

    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_osm_parquet(parquet_path)

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    poi_ftype, poi_source = _seed_poi_feature_type_and_source(backend)

    ctx = LoaderContext(
        project_id=project_id,
        source_id=poi_source.id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=PoiLoaderParams(
            feature_type_id=str(poi_ftype.id),
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = PoiLoader().derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    applied = backend.apply_curated_write_batch(batch)
    assert len(applied["features"]) == 4

    rows = backend.feature.list_current_features(feature_type_slug="poi")
    assert len(rows) == 4
    assert {r.attributes_json["category_id"] for r in rows} == {
        "cafe",
        "fresh_food_market",
        "pt_any",
        "pub",
    }


@pytest.mark.contract
def test_poi_loader_emits_point_wkb_even_for_polygon_sources(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex slice-3 review #1 (HIGH): the POI feature_type is
    geometry_family=point, so polygon ways/relations matching a
    category MUST be normalized to a point. Every emitted feature's
    geometry_wkb_hex decodes to a shapely Point — no Polygon /
    MultiPolygon allowed through, regardless of OSM element type."""
    import shapely.geometry as sg
    import shapely.wkb as swkb

    backend, project_id = project_backend
    parquet_path = tmp_path / "osm.parquet"
    _make_synthetic_osm_parquet(parquet_path)

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    poi_ftype, poi_source = _seed_poi_feature_type_and_source(backend)
    ctx = LoaderContext(
        project_id=project_id,
        source_id=poi_source.id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=PoiLoaderParams(feature_type_id=str(poi_ftype.id)).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = PoiLoader().derive(ctx, {"region": region_upstream, "osm": osm_upstream})

    # The fresh_food_market POI is sourced from a POLYGON way (way/3)
    # — verify it lands as a Point.
    fresh_food = next(
        f
        for f in batch.features
        if f.attributes_json["category_id"] == "fresh_food_market"
    )
    assert fresh_food.attributes_json["osm_element_type"] == "way"
    geom = swkb.loads(bytes.fromhex(fresh_food.geometry_wkb_hex))
    assert isinstance(geom, sg.Point), (
        f"polygon source way/3 emitted as {type(geom).__name__}, not Point — "
        "PoiLoader must normalize via ST_PointOnSurface for the point "
        "feature_type contract."
    )

    # Every POI in the batch is a Point — uniform contract, no
    # downstream consumer needs to branch on geometry kind.
    for feat in batch.features:
        g = swkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        assert isinstance(g, sg.Point), (
            f"category={feat.attributes_json['category_id']} emitted as "
            f"{type(g).__name__}; expected Point for the POI feature_type."
        )


@pytest.mark.contract
def test_poi_loader_keeps_boundary_crossing_polygon_with_centroid_outside(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex slice-3 review #2 (MEDIUM): a polygon POI whose source
    geometry intersects the AOI but whose CENTROID falls outside the
    AOI must still be kept. The previous centroid-based clip silently
    dropped these — common near boundaries for large supermarkets /
    schools / parks straddling the project edge."""
    from ghsci.storage.duckdb.spatial_session import spatial_session

    backend, project_id = project_backend
    parquet_path = tmp_path / "osm.parquet"

    # AOI bounding box (from _AOI_WKB_HEX above): 12.49..12.51 lon ×
    # 44.99..45.01 lat. Synthesize a single polygon supermarket whose
    # bbox is 12.508..12.520 × 45.000..45.002. The polygon STRADDLES
    # the AOI east edge (12.51): the western part is INSIDE, the
    # eastern part is OUTSIDE, and the centroid (~12.514) is outside.
    with spatial_session() as con:
        con.execute(
            """
            CREATE TABLE osm_features AS
            SELECT
                feature_id::VARCHAR AS feature_id,
                tags::MAP(VARCHAR, VARCHAR) AS tags,
                ST_GeomFromText(wkt) AS geometry
            FROM (VALUES
                ('way/100', MAP(['shop', 'name'], ['supermarket', 'BoundaryMart']),
                 'POLYGON ((12.508 45.000, 12.520 45.000, 12.520 45.002, 12.508 45.002, 12.508 45.000))')
            ) AS t(feature_id, tags, wkt)
            """
        )
        con.execute(f"COPY osm_features TO '{parquet_path}' (FORMAT 'parquet')")

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(parquet_path)
    poi_ftype, poi_source = _seed_poi_feature_type_and_source(backend)
    ctx = LoaderContext(
        project_id=project_id,
        source_id=poi_source.id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=PoiLoaderParams(feature_type_id=str(poi_ftype.id)).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = PoiLoader().derive(ctx, {"region": region_upstream, "osm": osm_upstream})

    cats = [f.attributes_json["category_id"] for f in batch.features]
    assert cats == ["fresh_food_market"], (
        f"boundary-crossing polygon dropped: got {cats!r}. PoiLoader's AOI "
        "filter must use ST_Intersects on the full geometry, not "
        "centroid-in-AOI."
    )

    # Codex slice-3 review round 2 #1: the emitted representative
    # point MUST lie inside the AOI. A naive ST_PointOnSurface(full
    # geometry) would put the point near the polygon's geometric
    # centre (~12.514 lon) — OUTSIDE the AOI east edge (12.51).
    # The clipped variant ST_PointOnSurface(ST_Intersection(geom,
    # aoi)) guarantees the point is inside.
    import shapely.wkb as swkb

    aoi_geom = swkb.loads(bytes.fromhex(_AOI_WKB_HEX))
    [poi] = batch.features
    point = swkb.loads(bytes.fromhex(poi.geometry_wkb_hex))
    assert aoi_geom.intersects(point), (
        f"emitted POI point at {point.wkt} falls OUTSIDE the AOI. "
        "PoiLoader must compute the representative point from "
        "ST_PointOnSurface(ST_Intersection(geometry, aoi)) for "
        "non-point sources, not from the full source geometry."
    )
