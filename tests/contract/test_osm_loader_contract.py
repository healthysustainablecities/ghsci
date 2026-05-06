"""Tier 3 — ``OsmLoader`` slice 1 contract: ingests against both
backends through the LoaderRunner end-to-end.

Per ``docs/architecture/M8_PLAN.md`` slice 1 acceptance:
parameterized [memory, duckdb] backends; ``OsmLoader`` ingests a
synthetic PBF fixture against both backends end-to-end.

Slice 1 emits no curated rows (the Standardized GeoParquet is the
deliverable). The contract this suite locks in:

- The runner can drive the full ``fetch_raw → standardize →
  to_curated`` chain for OsmLoader on both backend variants.
- The ``ingestion_run`` row transitions running → succeeded.
- The standardized parquet is produced on disk in the role-scoped
  ``standardized_dir`` and is readable by pyarrow.
- Re-ingesting identical PBF content reuses the prior succeeded
  ingestion_run via the M6 deterministic-key contract.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import osmium
import pyarrow.parquet as pq
import pytest
from osmium import SimpleWriter
from osmium.osm.mutable import Node, Way

from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.osm import OsmLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId


def _write_tiny_pbf(path: Path) -> None:
    """Synthesize a small valid OSM PBF: 4 nodes (2 amenity-tagged),
    1 way (footway). ~280 bytes; enough for QuackOSM to land
    valid GeoParquet records."""
    with SimpleWriter(str(path)) as w:
        w.add_node(
            Node(
                id=1,
                location=(7.4200, 43.7300),
                tags={"amenity": "cafe", "name": "TestCafe"},
            )
        )
        w.add_node(
            Node(
                id=2,
                location=(7.4210, 43.7310),
                tags={"amenity": "school"},
            )
        )
        w.add_node(Node(id=3, location=(7.4205, 43.7305)))
        w.add_node(Node(id=4, location=(7.4215, 43.7315)))
        w.add_way(Way(id=10, nodes=[3, 4], tags={"highway": "footway"}))


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_apply(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path]]:
    """Spin up a project backend with an osm-source row pre-seeded.
    Returns the runner-ready (backend, project_id, snapshot_id,
    seeded sources, pbf_path) tuple."""
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        backend = MemoryBackend().open_project_backend(project_id)
        ddb = None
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
        ddb = DuckdbBackend(deployment)
        backend = ddb.open_project_backend(project_id)

    region_ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    region_src = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        integration_role="urban_region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    osm_src = backend.source_catalog.register_or_get_source(
        slot_name="osm",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader="osm",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "OpenStreetMap",
            "attribution": "© OpenStreetMap contributors",
            "license": "ODbL-1.0",
            "citations": ["https://www.openstreetmap.org"],
        },
    )
    pbf_path = tmp_path / "tiny.osm.pbf"
    _write_tiny_pbf(pbf_path)

    seeded = {
        "region_src": region_src.id,
        "region_ftype": region_ftype.id,
        "osm_src": osm_src.id,
    }
    try:
        yield backend, project_id, snapshot_id, seeded, pbf_path
    finally:
        if ddb is not None:
            ddb.close()


@pytest.mark.contract
def test_osm_loader_runs_end_to_end_on_both_backends(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path],
    tmp_path: Path,
) -> None:
    """Drive the runner with [OsmLoader] on both backends; assert
    the standardized parquet lands on disk and the ingestion_run
    transitions to succeeded."""
    backend, project_id, snapshot_id, seeded, pbf_path = project_apply

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    results = runner.run(
        [RegionLoader, OsmLoader],
        sources={
            "region": seeded["region_src"],
            "osm": seeded["osm_src"],
        },
        params_by_role={
            "region": {
                "bbox": (7.41, 43.72, 7.43, 43.74),
                "feature_type_id": str(seeded["region_ftype"]),
            },
            "osm": {
                "source_path": str(pbf_path),
                "aoi_bbox": (7.41, 43.72, 7.43, 43.74),
            },
        },
    )
    assert "osm" in results
    osm_result = results["osm"]
    assert osm_result.ingestion_run_id is not None

    # ingestion_run row transitions to succeeded.
    run_row = backend.ingestion_run.get(osm_result.ingestion_run_id)
    assert run_row.status == "succeeded"

    # Standardized parquet exists in the role-scoped standardized_dir
    # and is readable. The runner places it under
    # ``scratch_dir / <integration_role> / standardized``.
    std_root = tmp_path / "scratch" / "osm" / "standardized"
    parquets = list(std_root.glob("*.parquet"))
    assert len(parquets) == 1, f"expected 1 standardized parquet, got {parquets}"
    rows = pq.read_metadata(parquets[0]).num_rows
    assert rows >= 1


@pytest.mark.contract
def test_osm_loader_repeat_ingest_reuses_prior_run(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path],
    tmp_path: Path,
) -> None:
    """Re-ingesting the same PBF reuses the prior succeeded
    ingestion_run via the M6 deterministic-key contract on
    BOTH backends."""
    backend, project_id, snapshot_id, seeded, pbf_path = project_apply
    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )

    def _go() -> Any:
        results = runner.run(
            [RegionLoader, OsmLoader],
            sources={
                "region": seeded["region_src"],
                "osm": seeded["osm_src"],
            },
            params_by_role={
                "region": {
                    "bbox": (7.41, 43.72, 7.43, 43.74),
                    "feature_type_id": str(seeded["region_ftype"]),
                },
                "osm": {
                    "source_path": str(pbf_path),
                    "aoi_bbox": (7.41, 43.72, 7.43, 43.74),
                },
            },
        )
        return results["osm"].ingestion_run_id

    first = _go()
    second = _go()
    assert first == second, (
        "OsmLoader did not reuse the prior succeeded ingestion_run for "
        "identical PBF content"
    )


# Suppress unused-import lint: osmium symbols are used via
# SimpleWriter / Node / Way at module import time.
assert callable(SimpleWriter)
assert osmium is not None
