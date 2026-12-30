"""One metric CRS per run: the region loader picks it, the network reads it, and the grid
picks the same one from the same plain region.

A region on the edge of two UTM zones, whose own centroid is in one zone and whose
buffer's is in the other, applied twice: the second apply reuses the stored region.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from shapely.geometry import mapping

from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins._grid_registry import GridDefinition
from ghsci.loaders.builtins.network import NetworkLoader
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.feature_seed import ZONE_EDGE_REGION
from tests._support.real_chain import write_population_raster
from tests.unit.test_network_loader import (
    _make_osm_upstream,
    patched_loader,  # noqa: F401  (fixture: the network build is synthetic)
)


@pytest.mark.integration
@pytest.mark.usefixtures("patched_loader")
def test_region_network_and_grid_use_the_plain_regions_zone_on_both_runs(
    tmp_path: Path,
) -> None:
    project_id = ProjectId(uuid4())
    raster = write_population_raster(
        tmp_path / "pop.tif", shape=(20, 20), origin=(-0.1, 50.15), pixel=0.01
    )
    osm = _make_osm_upstream(tmp_path / "fake.pbf")
    chain = [RegionLoader, NetworkLoader, RasterGridLoader]

    with duckdb_backend(tmp_path) as global_backend:
        backend = global_backend.open_project_backend(project_id)
        provisioned = provision_apply(make_project_config(), backend)
        types = {k: str(v) for k, v in provisioned.feature_type_ids.items()}
        buffered = {"region_record_ref": "project_region_buffered"}
        params: dict[str, dict[str, Any]] = {
            "region": {
                "kind": "geojson",
                "geojson": {"geojson": mapping(ZONE_EDGE_REGION)},
                "feature_type_id": types["region"],
                "buffer_m": 1600.0,
            },
            "network": {**buffered, "feature_type_id": types["network"]},
            "raster_grid": {
                **buffered,
                "analysis_region_record_ref": "project_region",
                "feature_type_id": types["grid_cell"],
                "source_path": str(raster),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
                "value_semantics": "count",
                "grid_method": "metric_regular",
                "grid_size_m": 1000.0,
            },
        }

        def apply(scratch: str) -> dict[str, Any]:
            runner = LoaderRunner(
                project_backend=backend,
                project_id=project_id,
                config_snapshot_id=ConfigSnapshotId(uuid4()),
                phase_run_id=RunId(uuid4()),
                scratch_dir=tmp_path / scratch,
                artifact_dir=tmp_path / "artifacts",
                registry=loader_registry,
            )
            results: dict[str, Any] = {"osm": osm}
            for loader in chain:
                results = runner.run_one(
                    loader,
                    results=results,
                    sources=dict(provisioned.sources),
                    params_by_role=params,
                )
            return results

        runs = [apply("first"), apply("second")]
        # the second apply did reuse the stored region
        assert runs[0]["region"].ingestion_run_id == runs[1]["region"].ingestion_run_id
        for results in runs:
            region = {
                f.source_record_ref: f for f in results["region"].applied["features"]
            }["project_region"]
            [network] = results["network"].applied["features"]
            cells = results["raster_grid"].applied["features"]
            assert region.attributes_json["metric_crs"] == "EPSG:32630"
            assert network.attributes_json["target_crs"] == "EPSG:32630"
            # a cell's ``grid_id`` is the digest of its grid's CRS and cell size
            fishnet = GridDefinition(crs="EPSG:32630", cell_size_m=1000.0)
            assert {c.attributes_json["grid_id"] for c in cells} == {fishnet.grid_id}
