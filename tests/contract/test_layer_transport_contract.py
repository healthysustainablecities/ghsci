"""Tier 3 — Explore-map layer read surface, parametrized over [memory, duckdb].

Covers the new ``FeatureRepository`` read methods that power the Explore view:

* ``count_current_features_by_type`` — backend-agnostic (full parity).
* ``list_current_features_geojson`` — DuckDB-native (``ST_AsGeoJSON``); the
  in-memory test double raises ``NotImplementedError`` (documented backend
  asymmetry, precedent in ``test_atomicity_contract.py``).
* ``build_layers_manifest`` — joins counts with the layer registry (parity).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.layers_service import build_layers_manifest
from ghsci.storage.ids import (
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite

# A VALID unit-square polygon in EPSG:4326 — POLYGON((0 0,1 0,1 1,0 1,0 0)).
# (The shared fixture constant elsewhere is a self-crossing ring that
# ST_AsMVTGeom rejects; MVT validates rings, so this layer suite needs a
# geometrically valid polygon.)
_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(ProjectId(uuid4())), kind
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(ProjectId(uuid4())), kind
        finally:
            backend.close()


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
    *, ftype_id: FeatureTypeId, slug: str, src_id: DataSourceId, ref: str
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype_id,
        type_slug=slug,
        source_id=src_id,
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=_POLY_WKB_HEX,
        source_record_ref=ref,
        valid_from=datetime.now(UTC),
    )


def _seed(backend: Any) -> None:
    """One region feature + two grid_cell features."""
    region_ft = _register_type(backend, slug="region")
    grid_ft = _register_type(backend, slug="grid_cell")
    region_src = _source(backend, slot="region", role="region")
    grid_src = _source(backend, slot="population", role="population")
    backend.feature.bulk_insert_features(
        [
            _write(
                ftype_id=region_ft, slug="region", src_id=region_src, ref="region_1"
            ),
            _write(ftype_id=grid_ft, slug="grid_cell", src_id=grid_src, ref="cell_1"),
            _write(ftype_id=grid_ft, slug="grid_cell", src_id=grid_src, ref="cell_2"),
        ]
    )


@pytest.mark.contract
def test_count_current_features_by_type_parity(project_backend: Any) -> None:
    backend, _kind = project_backend
    _seed(backend)
    counts = {
        row.type_slug: row.count
        for row in backend.feature.count_current_features_by_type()
    }
    assert counts == {"region": 1, "grid_cell": 2}


@pytest.mark.contract
def test_list_current_features_geojson(project_backend: Any) -> None:
    backend, kind = project_backend
    _seed(backend)
    if kind == "memory":
        # GeoJSON serialization is DuckDB-native; the in-memory test double
        # stores opaque WKB-hex and does not serialize geometry.
        with pytest.raises(NotImplementedError):
            backend.feature.list_current_features_geojson(feature_type_slug="grid_cell")
        return
    rows = backend.feature.list_current_features_geojson(feature_type_slug="grid_cell")
    assert len(rows) == 2
    assert all(r.type_slug == "grid_cell" for r in rows)
    assert all(r.geometry["type"] == "Polygon" for r in rows)
    # The geometry round-trips back to the unit square.
    coords = rows[0].geometry["coordinates"][0]
    assert [0.0, 0.0] in [list(c) for c in coords]


@pytest.mark.contract
def test_geojson_include_observations_merges_choropleth_value(
    project_backend: Any,
) -> None:
    """``include_observations`` joins each named observation's current numeric
    value into the feature's ``properties`` (the choropleth data path). Cells
    with no observation simply omit the key. DuckDB-only (geojson is native)."""
    backend, kind = project_backend
    if kind == "memory":
        pytest.skip("geojson is DuckDB-only")
    _seed(backend)
    grid = backend.feature.list_current_features(feature_type_slug="grid_cell")
    src = _source(backend, slot="population", role="population")
    # One cell gets a population value; the other deliberately gets none.
    backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=grid[0].id,
                source_id=src,
                ingestion_run_id=IngestionRunId(uuid4()),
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
def test_build_layers_manifest_parity(project_backend: Any) -> None:
    backend, _kind = project_backend
    _seed(backend)
    manifest = build_layers_manifest(backend, project_id=ProjectId(uuid4()))
    by_slug = {entry.type_slug: entry for entry in manifest.layers}
    assert set(by_slug) == {"region", "grid_cell"}
    assert by_slug["grid_cell"].transport == "geojson"
    assert by_slug["grid_cell"].count == 2
    assert by_slug["grid_cell"].geojson_url is not None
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


@pytest.mark.contract
def test_manifest_choropleth_stats(project_backend: Any) -> None:
    """With population observations, a choropleth layer carries a DATA distribution
    summary (attribute + min/max + a monotonic percentile array) so the client can
    classify globally — no server-side breaks. Backend-agnostic (list_current_values)."""
    backend, _kind = project_backend
    _seed(backend)
    grid = backend.feature.list_current_features(feature_type_slug="grid_cell")
    src = _source(backend, slot="population", role="population")
    backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=grid[i].id,
                source_id=src,
                ingestion_run_id=IngestionRunId(uuid4()),
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=value,
                unit="people",
                valid_from=datetime.now(UTC),
            )
            for i, value in enumerate((10.0, 200.0))
        ]
    )
    manifest = build_layers_manifest(backend, project_id=ProjectId(uuid4()))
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
    backend, kind = project_backend
    _seed(backend)
    if kind == "memory":
        # MVT generation is DuckDB-native; the in-memory double has no engine.
        with pytest.raises(NotImplementedError):
            backend.feature.read_layer_tile(type_slug="grid_cell", z=0, x=0, y=0)
        return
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
    backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=grid[0].id,
                source_id=_source(backend, slot="population", role="population"),
                ingestion_run_id=IngestionRunId(uuid4()),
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

    backend, kind = project_backend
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
                ingestion_run_id=IngestionRunId(uuid4()),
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

    if kind == "memory":
        with pytest.raises(NotImplementedError):
            backend.feature.read_layer_tile(type_slug="network", z=12, x=1872, y=1714)
        return
    # z12/1872/1714 covers Las Palmas → the edge LINESTRING.
    tile = backend.feature.read_layer_tile(type_slug="network", z=12, x=1872, y=1714)
    assert isinstance(tile, bytes)
    assert len(tile) > 0
    empty = backend.feature.read_layer_tile(type_slug="network", z=12, x=0, y=0)
    assert empty is None
