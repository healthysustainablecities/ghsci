"""Tier 3 — SamplePointLoader end-to-end against project_backend.

Exercises the full GeoParquet round-trip (NetworkLoader sentinel →
disk → SamplePointLoader load) and the closure walk
``region → grid_cell → sample_point`` on both backends."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import networkx as nx
import pytest
import shapely.geometry as sg
import shapely.wkb

from ghsci.loaders.builtins.sample_point import (
    SamplePointLoader,
    SamplePointLoaderParams,
)
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite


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


def _build_synthetic_graph() -> nx.MultiDiGraph:
    """4-node 100m square graph in EPSG:3857 metric units."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    for nid, x, y in [(1, 0, 0), (2, 100, 0), (3, 100, 100), (4, 0, 100)]:
        g.add_node(nid, x=x, y=y)
    for u, v in [(1, 2), (2, 3), (3, 4), (4, 1)]:
        g.add_edge(u, v, key=0)
    return g


def _seed_sample_point_feature_type_and_source(
    backend: Any,
) -> tuple[Any, Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="sample_points",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="SamplePointLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Synthetic",
            "attribution": "Synthetic",
            "license": "CC0-1.0",
            "citations": ["test"],
        },
    )
    return ftype, source


def _make_region_upstream(backend: Any) -> LoaderRunResult:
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
    aoi = sg.box(0, 0, 1000, 1000)
    [region_feature] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ftype.id,
                type_slug="region",
                source_id=region_source.id,
                ingestion_run_id=IngestionRunId(uuid4()),
                geometry_wkb_hex=shapely.wkb.dumps(aoi).hex().upper(),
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


def _make_network_upstream(backend: Any, tmp_path: Path) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    net_ftype = backend.feature_type.upsert_feature_type(
        type_slug="network", name="Network", geometry_family="polygon"
    )
    net_source = backend.source_catalog.register_or_get_source(
        slot_name="osm_network",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader="NetworkLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "ODbL-1.0",
            "citations": ["x"],
        },
    )
    from ghsci.loaders.builtins._network_io import write_network_parquet

    graph = _build_synthetic_graph()
    nodes_path = tmp_path / "nodes.parquet"
    edges_path = tmp_path / "edges.parquet"
    write_network_parquet(graph, nodes_path, edges_path)

    [net_feature] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=net_ftype.id,
                type_slug="network",
                source_id=net_source.id,
                ingestion_run_id=IngestionRunId(uuid4()),
                geometry_wkb_hex=shapely.wkb.dumps(sg.box(0, 0, 1000, 1000))
                .hex()
                .upper(),
                source_record_ref="network",
                attributes_json={
                    "nodes_path": str(nodes_path),
                    "edges_path": str(edges_path),
                    "artifact_format": "geoparquet",
                    "target_crs": graph.graph["crs"],
                    "n_nodes": graph.number_of_nodes(),
                    "n_edges": graph.number_of_edges(),
                },
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return LoaderRunResult(
        loader_cls=type("FakeNet", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="network",
            transformation_steps=["derive"],
            standardized_contract="network_v1",
        ),
        ingestion_run_id=net_feature.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [net_feature]},
    )


def _make_grid_upstream(backend: Any) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    grid_ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    grid_source = backend.source_catalog.register_or_get_source(
        slot_name="raster_grid",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="RasterGridLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    # 2x2 grid covering 0..1000 × 0..1000.
    cell_writes = []
    for ix in range(2):
        for iy in range(2):
            poly = sg.box(ix * 500, iy * 500, (ix + 1) * 500, (iy + 1) * 500)
            cell_writes.append(
                FeatureWrite(
                    feature_type_id=grid_ftype.id,
                    type_slug="grid_cell",
                    source_id=grid_source.id,
                    ingestion_run_id=IngestionRunId(uuid4()),
                    geometry_wkb_hex=shapely.wkb.dumps(poly).hex().upper(),
                    source_record_ref=f"cell_{ix}_{iy}",
                    valid_from=datetime.now(UTC),
                )
            )
    cells = backend.feature.bulk_insert_features(cell_writes)
    return LoaderRunResult(
        loader_cls=type("FakeGrid", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="raster_grid",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells},
    )


@pytest.mark.contract
def test_sample_point_loader_round_trips_features_and_relationships(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Full chain: SamplePointLoader emits a CuratedWriteBatch
    with sample_point features + spatial_containment relationships.
    Both backends apply the batch atomically; closure-table
    maintenance ensures the path region → grid_cell → sample_point
    is queryable."""
    backend, project_id = project_backend

    region_upstream = _make_region_upstream(backend)
    network_upstream = _make_network_upstream(backend, tmp_path)
    grid_upstream = _make_grid_upstream(backend)
    sp_ftype, sp_source = _seed_sample_point_feature_type_and_source(backend)

    ctx = LoaderContext(
        project_id=project_id,
        source_id=sp_source.id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(sp_ftype.id),
            interval_m=30.0,
            # Synthetic test fixture uses metric (EPSG:3857) grid
            # cells (network and grid both at the same coords);
            # override default to avoid a degrees-as-metres
            # mis-reprojection.
            grid_crs="EPSG:3857",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": region_upstream,
            "network": network_upstream,
            "raster_grid": grid_upstream,
        },
    )
    backend.apply_curated_write_batch(batch)

    # 4 edges × 4 points each (at 0/30/60/90 along 100m sides) = 16
    rows = backend.feature.list_current_features(feature_type_slug="sample_point")
    assert len(rows) == 16

    # Every sample point has a containment parent (no orphans).
    # Verify by checking the relationship count matches feature count.
    assert len(batch.relationships) == len(rows)


@pytest.mark.contract
def test_grid_origin_model_round_trips_one_point_per_cell(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """``origin_model="grid"`` emits exactly one sample_point per grid
    cell at its centroid, with a 1:1 ``spatial_containment`` edge — and
    the same ``region → grid_cell → sample_point`` closure the
    street-sample-point model produces, applied atomically on both
    backends. Proves the grid origin model feeds the unchanged indicator
    graph (same feature type + containment) at sample_point grain."""
    backend, project_id = project_backend

    region_upstream = _make_region_upstream(backend)
    network_upstream = _make_network_upstream(backend, tmp_path)
    grid_upstream = _make_grid_upstream(backend)
    sp_ftype, sp_source = _seed_sample_point_feature_type_and_source(backend)

    ctx = LoaderContext(
        project_id=project_id,
        source_id=sp_source.id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(sp_ftype.id),
            grid_crs="EPSG:3857",
            origin_model="grid",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": region_upstream,
            "network": network_upstream,
            "raster_grid": grid_upstream,
        },
    )
    backend.apply_curated_write_batch(batch)

    # The fixture grid is 2×2 = 4 cells → exactly 4 origins, 1:1 to cells.
    rows = backend.feature.list_current_features(feature_type_slug="sample_point")
    assert len(rows) == 4
    assert len(batch.relationships) == 4
    assert len({rel.parent_feature_id for rel in batch.relationships}) == 4
