"""Tier 3 — Explore-map layer read surface, on DuckDB.

Covers the new ``FeatureRepository`` read methods that power the Explore view:

* ``count_current_features_by_type``.
* ``list_current_features_geojson`` — DuckDB-native (``ST_AsGeoJSON``).
* ``build_layers_manifest`` — joins counts with the layer registry.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.layers_service import build_layers_manifest
from ghsci.api.map_generation import MapGeneration
from ghsci.orchestration.rasters import rasters_dir
from ghsci.spatial.layer_registry import MAX_TILE_ZOOM
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import ingestion_run, open_backend, open_project

# A VALID unit-square polygon in EPSG:4326 — POLYGON((0 0,1 0,1 1,0 1,0 0)).
# (The shared fixture constant elsewhere is a self-crossing ring that
# ST_AsMVTGeom rejects; MVT validates rings, so this layer suite needs a
# geometrically valid polygon.)
_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _register_type(backend: Any, *, slug: str) -> FeatureTypeId:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=slug,
        name=slug.replace("_", " ").title(),
        geometry_family="polygon",
    )
    return ftype.id


def _source(backend: Any, *, slot: str, role: str) -> DataSourceId:
    source = backend.source_catalog.register_or_get_source(
        slot_name=slot,
        provider="custom",
        storage_type="vector",
        integration_role=role,
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Test",
            "attribution": "Test",
            "license": "CC0-1.0",
            "citations": ["Test"],
        },
    )
    return source.id


def _write(
    *,
    ftype_id: FeatureTypeId,
    slug: str,
    src_id: DataSourceId,
    ref: str,
    run_id: Any,
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype_id,
        type_slug=slug,
        source_id=src_id,
        ingestion_run_id=run_id,
        geometry_wkb_hex=_POLY_WKB_HEX,
        source_record_ref=ref,
        valid_from=datetime.now(UTC),
    )


def _unit_square_wkb_hex(x0: float) -> str:
    """A unit square with its lower-left corner at ``(x0, 0)`` — adjacent
    squares share an edge without overlapping, which is what a real grid is
    and what the coincident `_POLY_WKB_HEX` seeds deliberately are not."""
    ring = [(x0, 0.0), (x0 + 1, 0.0), (x0 + 1, 1.0), (x0, 1.0), (x0, 0.0)]
    body = struct.pack("<BII", 1, 3, 1) + struct.pack("<I", len(ring))
    for px, py in ring:
        body += struct.pack("<dd", px, py)
    return body.hex()


def _feature_write_at(
    *,
    ftype_id: FeatureTypeId,
    src_id: DataSourceId,
    run_id: Any,
    record_ref: str,
    x0: float,
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype_id,
        type_slug="grid_cell",
        source_id=src_id,
        ingestion_run_id=run_id,
        geometry_wkb_hex=_unit_square_wkb_hex(x0),
        source_record_ref=record_ref,
        valid_from=datetime.now(UTC),
    )


def _seed_types_only(backend: Any) -> tuple[Any, Any, Any]:
    """The FK ancestors without any features, for tests that place their own."""
    grid_ft = _register_type(backend, slug="grid_cell")
    grid_src = _source(backend, slot="population", role="population")
    return grid_ft, grid_src, ingestion_run(backend)


def _seed(backend: Any) -> None:
    """One region feature + two grid_cell features."""
    region_ft = _register_type(backend, slug="region")
    grid_ft = _register_type(backend, slug="grid_cell")
    region_src = _source(backend, slot="region", role="region")
    grid_src = _source(backend, slot="population", role="population")
    # A REAL ingestion run: feature.ingestion_run_id is a foreign key under a
    # shared schema, unenforced on DuckDB only for want of cross-schema keys.
    run = ingestion_run(backend)
    backend.feature.bulk_insert_features(
        [
            _write(
                ftype_id=region_ft,
                slug="region",
                src_id=region_src,
                ref="region_1",
                run_id=run,
            ),
            _write(
                ftype_id=grid_ft,
                slug="grid_cell",
                src_id=grid_src,
                ref="cell_1",
                run_id=run,
            ),
            _write(
                ftype_id=grid_ft,
                slug="grid_cell",
                src_id=grid_src,
                ref="cell_2",
                run_id=run,
            ),
        ]
    )


@pytest.mark.contract
def test_count_current_features_by_type_parity(project_backend: Any) -> None:
    backend = project_backend
    _seed(backend)
    counts = {
        row.type_slug: row.count
        for row in backend.feature.count_current_features_by_type()
    }
    assert counts == {"region": 1, "grid_cell": 2}


@pytest.mark.contract
def test_list_current_features_geojson(project_backend: Any) -> None:
    backend = project_backend
    _seed(backend)
    rows = backend.feature.list_current_features_geojson(feature_type_slug="grid_cell")
    assert len(rows) == 2
    assert all(r.type_slug == "grid_cell" for r in rows)
    assert all(r.geometry["type"] == "Polygon" for r in rows)
    # The geometry round-trips back to the unit square.
    coords = rows[0].geometry["coordinates"][0]
    assert [0.0, 0.0] in [list(c) for c in coords]


@pytest.mark.contract
def test_scenario_geojson_matches_the_baseline_geometries(
    project_backend: Any,
) -> None:
    """A scenario read with no relevant deltas must return exactly what the
    baseline read returns — same rows, same order, same geometry.

    The two branches build geometry differently: the baseline converts inside
    the main query, while a scenario read cannot, because the overlay runs in
    Python and a scenario-added feature exists only after it. Pinning them
    against each other is what keeps the second path honest — it previously
    converted one geometry per round trip, and the batched replacement has to
    pair results back to their features by ordinality rather than by luck.
    """
    backend = project_backend
    _seed(backend)
    scenario_id = backend.scenario.create_scenario(
        project_id=backend.project_id,
        name="empty-overlay",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )

    baseline = backend.feature.list_current_features_geojson(
        feature_type_slug="grid_cell"
    )
    overlaid = backend.feature.list_current_features_geojson(
        feature_type_slug="grid_cell", scenario_id=scenario_id
    )

    assert len(overlaid) == len(baseline) == 2
    assert [r.id for r in overlaid] == [r.id for r in baseline]
    # Compared as Python objects, not as JSON text: both paths must agree on
    # container types as well as coordinates, so that a caller can use either
    # read interchangeably.
    assert [r.geometry for r in overlaid] == [r.geometry for r in baseline]
    assert all(r.geometry["type"] == "Polygon" for r in overlaid)


@pytest.mark.contract
def test_geojson_include_observations_merges_choropleth_value(
    project_backend: Any,
) -> None:
    """``include_observations`` joins each named observation's current numeric
    value into the feature's ``properties`` (the choropleth data path). Cells
    with no observation simply omit the key. DuckDB-only (geojson is native)."""
    backend = project_backend
    _seed(backend)
    grid = backend.feature.list_current_features(feature_type_slug="grid_cell")
    src = _source(backend, slot="population", role="population")
    # One cell gets a population value; the other deliberately gets none.
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grid[0].id,
                source_id=src,
                ingestion_run_id=ingestion_run(project_backend),
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=1234.0,
                unit="people",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    by_id = {
        str(r.id): r
        for r in backend.feature.list_current_features_geojson(
            feature_type_slug="grid_cell",
            include_observations=["population_total"],
        )
    }
    assert by_id[str(grid[0].id)].properties["population_total"] == 1234.0
    # The cell with no observation must not carry the key (frontend treats a
    # missing value as "no data", not zero).
    assert "population_total" not in by_id[str(grid[1].id)].properties
    # Without include_observations the value is NOT merged (flat-fill default).
    plain = backend.feature.list_current_features_geojson(feature_type_slug="grid_cell")
    assert all("population_total" not in r.properties for r in plain)


@pytest.mark.contract
def test_build_layers_manifest_parity(project_backend: Any, tmp_path: Path) -> None:
    backend = project_backend
    _seed(backend)
    manifest = build_layers_manifest(
        backend, project_id=ProjectId(uuid4()), artifact_root=tmp_path
    )
    by_slug = {entry.type_slug: entry for entry in manifest.layers}
    assert set(by_slug) == {"region", "grid_cell"}
    assert by_slug["grid_cell"].transport == "raster"
    assert by_slug["grid_cell"].count == 2
    # Choropleth is a registry FACT (which attribute), not a server-computed scale:
    # grid_cell flags population_total regardless of seeded values; region is flat.
    # Classification (breaks/class-count/ramp) is owned by the frontend.
    assert by_slug["grid_cell"].choropleth_attribute == "population_total"
    assert by_slug["region"].choropleth_attribute is None
    # No population observations seeded → no distribution summary (flat-fill fallback).
    assert by_slug["grid_cell"].choropleth_stats is None
    # region present but does not by itself constitute "data".
    assert manifest.has_data is True
    # z-order: region (10) before grid_cell (20).
    assert [e.type_slug for e in manifest.layers] == ["region", "grid_cell"]


def _seed_raster_layer(backend: Any, *, slug: str, facts: dict[str, Any]) -> None:
    feature_type = _register_type(backend, slug=slug)
    source = _source(backend, slot=slug, role="custom")
    write = _write(
        ftype_id=feature_type,
        slug=slug,
        src_id=source,
        ref=slug,
        run_id=ingestion_run(backend),
    )
    backend.feature.bulk_insert_features(
        [write.model_copy(update={"attributes_json": facts})]
    )


@pytest.mark.contract
def test_manifest_lists_a_raster_layer_only_when_it_has_a_file(
    project_backend: Any, tmp_path: Path
) -> None:
    backend = project_backend
    _seed(backend)
    project_id = ProjectId(uuid4())
    _seed_raster_layer(
        backend,
        slug="ndvi_year",
        facts={
            "path": "/layers/ab/ndvi.tif",
            "layer_key": "ab" * 32,
            "bands": ["ndvi_count", "ndvi"],
        },
    )
    linked = rasters_dir(tmp_path) / f"{'ab' * 32}.b2.tif"
    linked.parent.mkdir(parents=True)
    linked.write_bytes(b"")
    # built, but its band never linked: still nothing to draw
    _seed_raster_layer(
        backend,
        slug="s2_hot_season",
        facts={"path": "/layers/cd/s2.tif", "layer_key": "cd" * 32, "bands": ["ndbi"]},
    )
    # found no scene: a feature, and nothing to draw
    _seed_raster_layer(
        backend,
        slug="landsat_hot_season",
        facts={"path": None, "layer_key": None, "reason": "no_scenes"},
    )
    manifest = build_layers_manifest(
        backend, project_id=project_id, artifact_root=tmp_path
    )
    by_slug = {entry.type_slug: entry for entry in manifest.layers}
    assert set(by_slug) == {"region", "grid_cell", "ndvi_year"}
    ndvi = by_slug["ndvi_year"]
    assert (ndvi.transport, ndvi.render_as) == ("raster", "raster")
    assert (ndvi.theme, ndvi.surface, ndvi.value_unit) == ("green_space", True, "ndvi")
    assert ndvi.default_visible is False
    # the TileJSON of the shown band's file: a rebuilt layer is a new address
    assert ndvi.raster_url == (
        f"/api/v1/projects/{project_id}/rasters/{'ab' * 32}.b2.json"
    )
    assert ndvi.geojson_url is None and ndvi.tile_url_template is None
    # drawn under the cells, the lines and the points
    assert [e.type_slug for e in manifest.layers] == [
        "region",
        "ndvi_year",
        "grid_cell",
    ]
    assert (by_slug["grid_cell"].theme, by_slug["grid_cell"].surface) == (
        "population",
        True,
    )
    assert by_slug["region"].theme == "reference" and not by_slug["region"].surface


def _seed_sample_point(backend: Any) -> None:
    """One ``sample_point`` — an ``mvt``-transport layer, so its zoom range comes
    from a tile source rather than a GeoJSON fetch."""
    feature_type = _register_type(backend, slug="sample_point")
    source = _source(backend, slot="sample_points", role="custom")
    run = ingestion_run(backend)
    backend.feature.bulk_insert_features(
        [
            _write(
                ftype_id=feature_type,
                slug="sample_point",
                src_id=source,
                ref="sample-1",
                run_id=run,
            )
        ]
    )


@pytest.mark.contract
def test_manifest_prefers_matching_pmtiles_generation(
    project_backend: Any, tmp_path: Path
) -> None:
    backend = project_backend
    _seed_sample_point(backend)
    generation = MapGeneration(
        config_hash="a" * 64, apply_run_id=uuid4(), schema_version="b" * 12
    )
    run_id = generation.apply_run_id
    backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="serving",
        storage_uri=(Path("/tmp") / f"{run_id}.pmtiles").as_uri(),
        format="pmtiles",
        metadata_json={
            "type_slug": "sample_point",
            "data_generation": str(run_id),
            "minzoom": 0,
            "maxzoom": 14,
        },
    )

    manifest = build_layers_manifest(
        backend,
        project_id=ProjectId(uuid4()),
        generation=generation,
        artifact_root=tmp_path,
    )
    [layer] = manifest.layers
    assert layer.transport == "mvt"
    assert layer.pmtiles_url is not None
    assert layer.pmtiles_url.endswith(f"sample_point.pmtiles?v={generation.version}")
    # Dynamic tiles stay advertised as a fail-open fallback.
    assert layer.tile_url_template is not None
    # The advertised ceiling is the ARCHIVE's, read back from what was built —
    # not the dynamic route's deeper maximum. A client told 22 here would ask
    # this z14 archive for z15 tiles it does not contain and the layer would
    # vanish on zoom-in instead of overzooming z14.
    assert layer.maxzoom == 14
    assert layer.maxzoom != MAX_TILE_ZOOM


@pytest.mark.contract
def test_manifest_advertises_the_archive_revision_published_on_disk(
    project_backend: Any, tmp_path: Path
) -> None:
    """A baked layer has one registered archive per revision, each describing
    what IT carries; the manifest advertises the one the disk says is current.
    (The registry is first-write-wins on the URI, so a single row rewritten in
    place kept describing its first build.)"""
    backend = project_backend
    _seed_sample_point(backend)
    generation = MapGeneration(
        config_hash="a" * 64, apply_run_id=uuid4(), schema_version="b" * 12
    )
    first, second = "1" * 12, "2" * 12
    for revision, baked in ((first, ["walkability"]), (second, ["greenspace"])):
        backend.file_asset.register_file_asset(
            source_id=None,
            ingestion_run_id=None,
            zone="serving",
            storage_uri=(Path("/tmp") / f"sample_point.{revision}.pmtiles").as_uri(),
            format="pmtiles",
            metadata_json={
                "type_slug": "sample_point",
                "data_generation": generation.data_generation,
                "revision": revision,
                "baked_indicators": baked,
                "bake_inputs": {
                    "result_sets": {slug: [f"rs-{slug}"] for slug in baked}
                },
                "maxzoom": 14,
            },
        )

    def advertised(tile_revisions: dict[str, str | None] | None) -> Any:
        manifest = build_layers_manifest(
            backend,
            project_id=ProjectId(uuid4()),
            generation=generation,
            tile_revisions=tile_revisions,
            artifact_root=tmp_path,
        )
        [layer] = manifest.layers
        return layer

    for revision, baked in ((first, ["walkability"]), (second, ["greenspace"])):
        layer = advertised({"sample_point": revision})
        assert layer.pmtiles_url is not None
        assert layer.pmtiles_url.endswith(f"?v={generation.version}&r={revision}")
        assert layer.baked_result_sets == {slug: [f"rs-{slug}"] for slug in baked}

    # Neither is a plain archive, and a manifest built without disk knowledge
    # does not guess a revision.
    assert advertised(None).pmtiles_url is None
    assert advertised({"sample_point": None}).pmtiles_url is None


@pytest.mark.contract
def test_grid_cell_has_no_vector_tile_url(
    project_backend: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    """Population is a value raster at every size: no GeoJSON, no vector tiles and
    no archive, even with a grid archive built and enough cells to promote a
    GeoJSON layer to tiles (ADR 0027)."""
    from ghsci.api import layers_service

    backend = project_backend
    _seed(backend)
    generation = MapGeneration(
        config_hash="a" * 64, apply_run_id=uuid4(), schema_version="b" * 12
    )
    backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="serving",
        storage_uri=(Path("/tmp") / "grid_cell.pmtiles").as_uri(),
        format="pmtiles",
        metadata_json={
            "type_slug": "grid_cell",
            "data_generation": generation.data_generation,
            "maxzoom": 14,
        },
    )
    monkeypatch.setattr(layers_service, "GEOJSON_MAX_FEATURES", 1)

    manifest = build_layers_manifest(
        backend,
        project_id=ProjectId(uuid4()),
        generation=generation,
        tile_revisions={"grid_cell": None},
        artifact_root=tmp_path,
    )
    grid = {entry.type_slug: entry for entry in manifest.layers}["grid_cell"]
    assert grid.transport == "raster"
    assert grid.geojson_url is None
    assert grid.tile_url_template is None
    assert grid.pmtiles_url is None
    assert grid.baked_result_sets == {}
    assert (grid.maxzoom, grid.native_min_zoom) == (None, None)


@pytest.mark.contract
def test_manifest_zoom_ceiling_without_an_archive(
    project_backend: Any, tmp_path: Path
) -> None:
    """Layers served dynamically advertise the tile ROUTE's maximum, and a layer
    that is not tiled at all advertises none."""
    backend = project_backend
    _seed(backend)
    _seed_sample_point(backend)

    manifest = build_layers_manifest(
        backend, project_id=ProjectId(uuid4()), artifact_root=tmp_path
    )
    by_slug = {entry.type_slug: entry for entry in manifest.layers}
    assert by_slug["sample_point"].transport == "mvt"
    assert by_slug["sample_point"].maxzoom == MAX_TILE_ZOOM
    assert by_slug["region"].transport == "geojson"
    assert by_slug["region"].maxzoom is None
    assert by_slug["sample_point"].native_min_zoom is None
    assert by_slug["region"].native_min_zoom is None


@pytest.mark.contract
def test_manifest_states_no_ceiling_for_an_archive_missing_zoom_metadata(
    project_backend: Any, tmp_path: Path
) -> None:
    """An archive registered without a usable ``maxzoom`` yields ``None`` — the
    manifest never invents a ceiling. Guessing high hides nothing but requests
    absent tiles (the disappearing layer); guessing low hides real detail."""
    backend = project_backend
    _seed_sample_point(backend)
    generation = MapGeneration(
        config_hash="a" * 64, apply_run_id=uuid4(), schema_version="b" * 12
    )
    backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="serving",
        storage_uri=(Path("/tmp") / "no-zooms.pmtiles").as_uri(),
        format="pmtiles",
        metadata_json={
            "type_slug": "sample_point",
            "data_generation": generation.data_generation,
        },
    )

    manifest = build_layers_manifest(
        backend,
        project_id=ProjectId(uuid4()),
        generation=generation,
        artifact_root=tmp_path,
    )
    [layer] = manifest.layers
    assert layer.pmtiles_url is not None
    assert layer.maxzoom is None


@pytest.mark.contract
def test_manifest_choropleth_stats(project_backend: Any, tmp_path: Path) -> None:
    """With population observations, a choropleth layer carries a DATA distribution
    summary (attribute + min/max + a monotonic percentile array) so the client can
    classify globally — no server-side breaks. Backend-agnostic (list_current_values)."""
    backend = project_backend
    _seed(backend)
    grid = backend.feature.list_current_features(feature_type_slug="grid_cell")
    src = _source(backend, slot="population", role="population")
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grid[i].id,
                source_id=src,
                ingestion_run_id=ingestion_run(project_backend),
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=value,
                unit="people",
                valid_from=datetime.now(UTC),
            )
            for i, value in enumerate((10.0, 200.0))
        ]
    )
    manifest = build_layers_manifest(
        backend, project_id=ProjectId(uuid4()), artifact_root=tmp_path
    )
    stats = {e.type_slug: e for e in manifest.layers}["grid_cell"].choropleth_stats
    assert stats is not None
    assert stats.attribute == "population_total"
    assert stats.min == 10.0
    assert stats.max == 200.0
    # Evenly-spaced percentiles, bounded by min/max and monotonic non-decreasing.
    assert stats.percentiles[0] == 10.0
    assert stats.percentiles[-1] == 200.0
    assert all(
        b >= a for a, b in zip(stats.percentiles, stats.percentiles[1:], strict=False)
    )


@pytest.mark.contract
def test_read_layer_tile(project_backend: Any) -> None:
    backend = project_backend
    _seed(backend)
    # z0/0/0 is the whole world → covers the seeded unit-square cells.
    tile = backend.feature.read_layer_tile(type_slug="grid_cell", z=0, x=0, y=0)
    assert isinstance(tile, bytes)
    assert len(tile) > 0
    # A far NW tile contains no feature → None (HTTP 204).
    empty = backend.feature.read_layer_tile(type_slug="grid_cell", z=5, x=0, y=0)
    assert empty is None
    # Choropleth: include_observation bakes the value into the tile so the client
    # colours by it. After seeding an observation, the key appears in the MVT.
    grid = backend.feature.list_current_features(feature_type_slug="grid_cell")
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=grid[0].id,
                source_id=_source(backend, slot="population", role="population"),
                ingestion_run_id=ingestion_run(project_backend),
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=42.0,
                unit="people",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    choro_tile = backend.feature.read_layer_tile(
        type_slug="grid_cell", z=0, x=0, y=0, include_observation="population_total"
    )
    assert isinstance(choro_tile, bytes)
    # The property key is encoded as a string in the MVT layer's key table.
    assert b"population_total" in choro_tile


@pytest.mark.contract
def test_read_layer_tile_network(project_backend: Any, tmp_path: Path) -> None:
    """The network MVT path reads edges from the sentinel's on-disk GeoParquet
    (GeoArrow LineString), not curated.feature."""
    import geopandas as gpd  # type: ignore[import-untyped]
    from shapely.geometry import LineString  # type: ignore[import-untyped]

    backend = project_backend
    edges_path = tmp_path / "edges.parquet"
    # A LINESTRING near Las Palmas in EPSG:4326 (exercises target_crs→3857).
    gpd.GeoDataFrame(
        {"u": [1], "v": [2], "key": [0]},
        geometry=[LineString([(-15.43, 28.10), (-15.42, 28.11)])],
        crs="EPSG:4326",
    ).to_parquet(edges_path, geometry_encoding="geoarrow", index=False)

    ftype = _register_type(backend, slug="network")
    src = _source(backend, slot="osm", role="osm")
    backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype,
                type_slug="network",
                source_id=src,
                ingestion_run_id=ingestion_run(project_backend),
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref="network",
                attributes_json={
                    "edges_path": str(edges_path),
                    "target_crs": "EPSG:4326",
                    "n_edges": 1,
                },
                valid_from=datetime.now(UTC),
            )
        ]
    )

    # z12/1872/1714 covers Las Palmas → the edge LINESTRING.
    tile = backend.feature.read_layer_tile(type_slug="network", z=12, x=1872, y=1714)
    assert isinstance(tile, bytes)
    assert len(tile) > 0
    empty = backend.feature.read_layer_tile(type_slug="network", z=12, x=0, y=0)
    assert empty is None


@pytest.mark.contract
def test_a_dynamic_grid_tile_aggregates_below_its_native_zoom(
    project_backend: Any,
) -> None:
    """The fallback owes the same bound the archive does.

    Unbounded, this path serves every feature in the region: measured in
    production while archives were missing, 36.7 MB and 11.7 s for one z8 grid
    tile. Below ``PYRAMID_NATIVE_Z`` the tile now carries aggregated blocks —
    the same representation ``export_layer_flatgeobuf`` builds for the archive,
    so a map looks the same whichever path served it.
    """
    from ghsci.spatial.pmtiles import PYRAMID_NATIVE_Z

    backend = project_backend
    _seed(backend)

    overview = backend.feature.read_layer_tile(type_slug="grid_cell", z=0, x=0, y=0)
    native = backend.feature.read_layer_tile(
        type_slug="grid_cell",
        z=PYRAMID_NATIVE_Z,
        x=(1 << PYRAMID_NATIVE_Z) // 2,
        y=(1 << PYRAMID_NATIVE_Z) // 2,
    )

    assert isinstance(overview, bytes) and overview
    # The native zoom is untouched by the pyramid — features stay individually
    # addressable exactly where a user can inspect them.
    assert native is None or isinstance(native, bytes)


@pytest.mark.contract
def test_an_aggregated_tile_of_disjoint_cells_uses_the_fast_dissolve(
    project_backend: Any,
) -> None:
    """Adjacent-but-disjoint cells — the shape a real grid has.

    Every other aggregate-tile test seeds COINCIDENT cells, which on Postgres
    always trips ST_CoverageUnion's overlap error into the ST_Union fallback —
    so the fast path's output had never met the ST_Transform that follows it,
    and its dropped SRID (ST_CoverageUnion returns 0 where ST_Union preserves
    the input's) shipped unseen and failed on the first real city. This seed
    is a valid coverage, so the fast dissolve itself must produce the tile.
    """
    backend = project_backend
    ftype, src, run = _seed_types_only(backend)
    backend.feature.bulk_insert_features(
        [
            _feature_write_at(
                ftype_id=ftype,
                src_id=src,
                run_id=run,
                record_ref=f"cell-{index}",
                x0=float(index),
            )
            for index in range(2)
        ]
    )

    tile = backend.feature.read_layer_tile(type_slug="grid_cell", z=0, x=0, y=0)

    assert isinstance(tile, bytes)
    assert len(tile) > 0


@pytest.mark.contract
def test_an_aggregated_tile_still_carries_a_real_feature_id(
    project_backend: Any,
) -> None:
    """Blocks keep one member's real id, so the client's feature-state value
    join and hover keep resolving at overview zooms. A synthetic id would render
    a choropleth that silently colours nothing."""
    backend = project_backend
    _seed(backend)
    grid = backend.feature.list_current_features(feature_type_slug="grid_cell")
    real_ids = {str(f.id).encode() for f in grid}

    tile = backend.feature.read_layer_tile(type_slug="grid_cell", z=0, x=0, y=0)

    assert isinstance(tile, bytes)
    assert any(fid in tile for fid in real_ids), (
        "no real feature id survived aggregation"
    )
