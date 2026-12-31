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

from ghsci.api.layers_service import (
    build_layers_manifest,
    choropleth_values,
    feature_collection,
    served_manifest,
)
from ghsci.api.map_generation import MapGeneration
from ghsci.orchestration.rasters import composite_raster_key, rasters_dir
from ghsci.spatial.layer_registry import LAYER_REGISTRY, MAX_TILE_ZOOM
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.feature_seed import (
    POLY_WKB_HEX,
    feature_write,
    register_source,
    register_type,
    seed_raster_layer,
    seed_region_and_cells,
)
from tests._support.grid import LATTICE, write_layer


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _unit_square_wkb_hex(x0: float) -> str:
    """A unit square with its lower-left corner at ``(x0, 0)`` — adjacent
    squares share an edge without overlapping, which is what a real grid is
    and what the coincident `POLY_WKB_HEX` seeds deliberately are not."""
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
    grid_ft = register_type(backend, slug="grid_cell")
    grid_src = register_source(backend, slot="population", role="population")
    return grid_ft, grid_src, ingestion_run(backend)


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
    seed_region_and_cells(backend)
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
    assert all(r.type_slug == "grid_cell" for r in baseline)
    # The geometry round-trips back to the unit square.
    coords = baseline[0].geometry["coordinates"][0]
    assert [0.0, 0.0] in [list(c) for c in coords]


@pytest.mark.contract
def test_geojson_carries_the_choropleth_value(project_backend: Any) -> None:
    """The layer's value of each cell is a property of its feature; a cell with none
    omits it, as the frontend reads a missing value as "no data", not zero."""
    backend = project_backend
    style = LAYER_REGISTRY["population"]
    seed_region_and_cells(backend)
    rows = backend.feature.list_current_features_geojson(feature_type_slug="grid_cell")
    assert choropleth_values(backend, style) is None
    first, second = (r.id for r in rows)
    backend.grid_layers.record_grid(LATTICE)
    write_layer(backend, "population_total", {first: 1234.0, second: None})

    values = choropleth_values(backend, style)
    features = {
        f["id"]: f["properties"]
        for f in feature_collection(
            rows, cap=2, values={"population_total": values}
        ).features
    }
    assert features[str(first)]["population_total"] == 1234.0
    assert "population_total" not in features[str(second)]
    assert choropleth_values(backend, LAYER_REGISTRY["region"]) is None


@pytest.mark.contract
def test_build_layers_manifest_parity(project_backend: Any, tmp_path: Path) -> None:
    backend = project_backend
    seed_region_and_cells(backend)
    manifest = build_layers_manifest(backend, project_id=ProjectId(uuid4()))
    by_id = {entry.id: entry for entry in manifest.layers}
    assert set(by_id) == {"region", "population"}
    assert by_id["population"].transport == "raster"
    assert by_id["population"].count == 2
    # Choropleth is a registry FACT (which attribute), not a server-computed scale:
    # population flags population_total regardless of seeded values; region is flat.
    # Classification (breaks/class-count/ramp) is owned by the frontend.
    assert by_id["population"].choropleth_attribute == "population_total"
    assert by_id["region"].choropleth_attribute is None
    # region present but does not by itself constitute "data".
    assert manifest.has_data is True
    # z-order: region (10) before population (20).
    assert [e.id for e in manifest.layers] == ["region", "population"]


@pytest.mark.contract
def test_manifest_lists_a_raster_layer_only_when_it_has_a_file(
    project_backend: Any, tmp_path: Path
) -> None:
    backend = project_backend
    seed_region_and_cells(backend)
    project_id = ProjectId(uuid4())
    seed_raster_layer(
        backend,
        slug="ndvi_year",
        facts={
            "path": "/layers/ab/ndvi.tif",
            "layer_key": "ab" * 32,
            "bands": ["ndvi_count", "ndvi"],
        },
    )
    linked = rasters_dir(tmp_path) / f"{composite_raster_key('ab' * 32, 2)}.tif"
    linked.parent.mkdir(parents=True)
    linked.write_bytes(b"")
    # built, but its band never linked: still nothing to draw
    seed_raster_layer(
        backend,
        slug="s2_hot_season",
        facts={"path": "/layers/cd/s2.tif", "layer_key": "cd" * 32, "bands": ["ndbi"]},
    )
    # found no scene: a feature, and nothing to draw
    seed_raster_layer(
        backend,
        slug="landsat_hot_season",
        facts={"path": None, "layer_key": None, "reason": "no_scenes"},
    )
    manifest = served_manifest(
        build_layers_manifest(backend, project_id=project_id), artifact_root=tmp_path
    )
    by_id = {entry.id: entry for entry in manifest.layers}
    assert set(by_id) == {"region", "population", "ndvi_year"}
    ndvi = by_id["ndvi_year"]
    assert (ndvi.transport, ndvi.render_as) == ("raster", "raster")
    assert (ndvi.theme, ndvi.surface, ndvi.value_unit) == ("green_space", True, "ndvi")
    assert ndvi.default_visible is False
    # the TileJSON of the shown band's file: a rebuilt layer is a new address
    assert ndvi.raster_url == (
        f"/api/v1/projects/{project_id}/rasters/{composite_raster_key('ab' * 32, 2)}.json"
    )
    assert ndvi.geojson_url is None and ndvi.tile_url_template is None
    # drawn under the cells, the lines and the points
    assert [e.id for e in manifest.layers] == [
        "region",
        "ndvi_year",
        "population",
    ]
    assert (by_id["population"].theme, by_id["population"].surface) == (
        "population",
        True,
    )
    assert by_id["region"].theme == "reference" and not by_id["region"].surface


def _seed_sample_point(backend: Any) -> None:
    """One ``sample_point`` — an ``mvt``-transport layer, so its zoom range comes
    from a tile source rather than a GeoJSON fetch."""
    feature_type = register_type(backend, slug="sample_point")
    source = register_source(backend, slot="sample_points", role="custom")
    run = ingestion_run(backend)
    backend.feature.bulk_insert_features(
        [
            feature_write(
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
def test_manifest_minzoom_is_the_archives_when_built_from_deeper(
    project_backend: Any,
) -> None:
    """An archive built from z9 has no tiles below it, so the manifest must not
    let the map draw the layer at z0-8 (the style's own minzoom is 0)."""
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
            "minzoom": 9,
            "maxzoom": 14,
            "detail_minzoom": 14,
        },
    )

    manifest = build_layers_manifest(
        backend, project_id=ProjectId(uuid4()), generation=generation
    )
    [layer] = manifest.layers
    assert layer.pmtiles_url is not None
    assert (layer.minzoom, layer.maxzoom) == (9, 14)
    # Where the map switches from density shading to dots travels with it.
    assert layer.detail_minzoom == 14


@pytest.mark.contract
def test_manifest_advertises_the_archive_revision_published_on_disk(
    project_backend: Any, tmp_path: Path
) -> None:
    """A layer has one registered archive per revision, each describing what
    IT carries; the manifest advertises the one the disk says is current.
    (The registry is first-write-wins on the URI, so a single row rewritten in
    place kept describing its first build.)"""
    backend = project_backend
    _seed_sample_point(backend)
    generation = MapGeneration(
        config_hash="a" * 64, apply_run_id=uuid4(), schema_version="b" * 12
    )
    first, second = "1" * 12, "2" * 12
    for revision in (first, second):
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
                "maxzoom": 14,
            },
        )

    def advertised(tile_revisions: dict[str, str | None] | None) -> Any:
        manifest = build_layers_manifest(
            backend,
            project_id=ProjectId(uuid4()),
            generation=generation,
            tile_revisions=tile_revisions,
        )
        [layer] = manifest.layers
        return layer

    for revision in (first, second):
        layer = advertised({"sample_point": revision})
        assert layer.pmtiles_url is not None
        assert layer.pmtiles_url.endswith(f"?v={generation.version}&r={revision}")

    # Neither is a plain archive, and a manifest built without disk knowledge
    # does not guess a revision.
    assert advertised(None).pmtiles_url is None
    assert advertised({"sample_point": None}).pmtiles_url is None


@pytest.mark.contract
def test_grid_cell_has_no_vector_tile_url(
    project_backend: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    """Population is a value raster at every size: no GeoJSON and no vector
    tiles, even with enough cells to promote a GeoJSON layer to tiles (ADR
    0027)."""
    from ghsci.api import layers_service

    backend = project_backend
    seed_region_and_cells(backend)
    monkeypatch.setattr(layers_service, "GEOJSON_MAX_FEATURES", 1)

    manifest = build_layers_manifest(backend, project_id=ProjectId(uuid4()))
    grid = {entry.id: entry for entry in manifest.layers}["population"]
    assert grid.transport == "raster"
    assert grid.geojson_url is None
    assert grid.tile_url_template is None
    assert grid.pmtiles_url is None
    assert grid.maxzoom is None


@pytest.mark.contract
def test_an_archive_the_build_does_not_make_is_never_advertised(
    project_backend: Any, tmp_path: Path
) -> None:
    """An indicator-only rerun reuses its generation directory, so a grid archive
    an older build left there is still published on disk. The map reads archives
    only for the layers the build makes; anything else would hand out a tile URL
    that 404s."""
    backend = project_backend
    seed_region_and_cells(backend)
    generation = MapGeneration(
        config_hash="a" * 64, apply_run_id=uuid4(), schema_version="b" * 12
    )
    revision = "1" * 12
    backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="serving",
        storage_uri=(Path("/tmp") / f"grid_cell.{revision}.pmtiles").as_uri(),
        format="pmtiles",
        metadata_json={
            "type_slug": "grid_cell",
            "data_generation": generation.data_generation,
            "revision": revision,
            "maxzoom": 14,
        },
    )

    manifest = build_layers_manifest(
        backend,
        project_id=ProjectId(uuid4()),
        generation=generation,
        tile_revisions={"grid_cell": revision},
    )
    grid = {entry.id: entry for entry in manifest.layers}["population"]
    assert grid.pmtiles_url is None
    assert grid.tile_url_template is None


@pytest.mark.contract
def test_manifest_zoom_ceiling_without_an_archive(
    project_backend: Any, tmp_path: Path
) -> None:
    """Layers served dynamically advertise the tile ROUTE's maximum, and a layer
    that is not tiled at all advertises none."""
    backend = project_backend
    seed_region_and_cells(backend)
    _seed_sample_point(backend)

    manifest = build_layers_manifest(backend, project_id=ProjectId(uuid4()))
    by_id = {entry.id: entry for entry in manifest.layers}
    assert by_id["sample_point"].transport == "mvt"
    assert by_id["sample_point"].maxzoom == MAX_TILE_ZOOM
    assert by_id["region"].transport == "geojson"
    assert by_id["region"].maxzoom is None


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
    )
    [layer] = manifest.layers
    assert layer.pmtiles_url is not None
    assert layer.maxzoom is None


@pytest.mark.contract
def test_read_layer_tile(project_backend: Any) -> None:
    backend = project_backend
    seed_region_and_cells(backend)
    # z0/0/0 is the whole world → covers the seeded unit-square cells.
    tile = backend.feature.read_layer_tile(type_slug="grid_cell", z=0, x=0, y=0)
    assert isinstance(tile, bytes)
    assert len(tile) > 0
    # A far NW tile contains no feature → None (HTTP 204).
    empty = backend.feature.read_layer_tile(type_slug="grid_cell", z=5, x=0, y=0)
    assert empty is None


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

    ftype = register_type(backend, slug="network")
    src = register_source(backend, slot="osm", role="osm")
    backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype,
                type_slug="network",
                source_id=src,
                ingestion_run_id=ingestion_run(project_backend),
                geometry_wkb_hex=POLY_WKB_HEX,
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
def test_a_network_without_target_crs_is_an_error(
    project_backend: Any, tmp_path: Path
) -> None:
    """Edges are in the region's metric CRS. A guess puts them elsewhere on the
    map and reports nothing, so tile and export both refuse."""
    import geopandas as gpd
    from shapely.geometry import LineString

    backend = project_backend
    edges = tmp_path / "edges.parquet"
    gpd.GeoDataFrame(
        {"u": [1], "v": [2], "key": [0]},
        geometry=[LineString([(-15.43, 28.10), (-15.42, 28.11)])],
        crs="EPSG:4326",
    ).to_parquet(edges, geometry_encoding="geoarrow", index=False)
    backend.feature.bulk_insert_features(
        [
            feature_write(
                ftype_id=register_type(backend, slug="network"),
                slug="network",
                src_id=register_source(backend, slot="osm", role="osm"),
                ref="network",
                run_id=ingestion_run(backend),
            ).model_copy(update={"attributes_json": {"edges_path": str(edges)}})
        ]
    )

    with pytest.raises(NotFoundError, match="Re-apply the project"):
        backend.feature.read_layer_tile(type_slug="network", z=12, x=1872, y=1714)
    with pytest.raises(NotFoundError, match="Re-apply the project"):
        backend.feature.export_layer_flatgeobuf(
            type_slug="network", output_path=tmp_path / "network.fgb"
        )


#: The east edge of tile 12/1872/1714, and one of its 4,096 units, in degrees.
_EAST, _UNIT = 1873 / 4096 * 360 - 180, 360 / 4096 / 4096


@pytest.mark.contract
@pytest.mark.parametrize(("units_out", "drawn"), [(20, True), (100, False)])
def test_a_tile_draws_what_is_in_its_buffer_alone(
    project_backend: Any, tmp_path: Path, units_out: int, drawn: bool
) -> None:
    """A circle or a line just past the edge still reaches into the tile: left
    out, it is cut at the seam."""
    import geopandas as gpd
    from shapely.geometry import LineString, Point

    backend = project_backend
    point = Point(_EAST + units_out * _UNIT, 28.11)
    edges = tmp_path / "edges.parquet"
    gpd.GeoDataFrame(
        {"u": [1], "v": [2], "key": [0]},
        geometry=[LineString([point, (point.x + 0.01, point.y)])],
        crs="EPSG:4326",
    ).to_parquet(edges, geometry_encoding="geoarrow", index=False)
    run = ingestion_run(backend)
    sentinel = {"edges_path": str(edges), "target_crs": "EPSG:4326", "n_edges": 1}
    for slug, role, update in (
        ("poi", "custom", {"geometry_wkb_hex": point.wkb_hex}),
        ("network", "osm", {"attributes_json": sentinel}),
    ):
        backend.feature.bulk_insert_features(
            [
                feature_write(
                    ftype_id=register_type(backend, slug=slug),
                    slug=slug,
                    src_id=register_source(backend, slot=slug, role=role),
                    ref="one",
                    run_id=run,
                ).model_copy(update=update)
            ]
        )

        tile = backend.feature.read_layer_tile(type_slug=slug, z=12, x=1872, y=1714)
        assert (tile is not None) is drawn, slug


@pytest.mark.contract
def test_poi_tile_carries_category_id(project_backend: Any) -> None:
    """The map colours and filters POIs by ``category_id``, so a vector tile must
    carry it, as the GeoJSON path does (key and value are raw bytes in the MVT)."""
    backend = project_backend
    ftype = register_type(backend, slug="poi")
    source = register_source(backend, slot="poi", role="custom")
    run = ingestion_run(backend)
    backend.feature.bulk_insert_features(
        [
            feature_write(
                ftype_id=ftype, slug="poi", src_id=source, ref="p1", run_id=run
            ).model_copy(update={"attributes_json": {"category_id": "bar_zzz"}})
        ]
    )
    tile = backend.feature.read_layer_tile(type_slug="poi", z=0, x=0, y=0)
    assert tile is not None
    assert b"category_id" in tile and b"bar_zzz" in tile
    # Other layers keep id + name only.
    seed_region_and_cells(backend)
    plain = backend.feature.read_layer_tile(type_slug="grid_cell", z=0, x=0, y=0)
    assert plain is not None and b"category_id" not in plain
