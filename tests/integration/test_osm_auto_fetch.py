"""Tier 4 — ``OsmLoader`` Mode B against the real Geofabrik
download server (M8 slice 2).

Per ``docs/architecture/M8_PLAN.md`` slice 2 acceptance: against
a small real-world AOI (Andorra), the full Region → OsmLoader
chain auto-fetches a real PBF, verifies its MD5 against
Geofabrik's sidecar, lands content-addressed, standardizes via
QuackOSM, and persists the parquet.

Marked ``@pytest.mark.network`` so offline CI skips. Geofabrik
is the canonical source for the M8 plan; the Andorra extract is
a few MB so the test is fast on a real link.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyarrow.parquet as pq
import pytest

from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.osm import OsmLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from tests._support.duckdb_backend import duckdb_backend
from tests.fixtures.osm_fixtures import write_tiny_pbf


@pytest.fixture
def project_apply(
    tmp_path: Path,
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any]]]:
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    with duckdb_backend(tmp_path) as _db:
        backend = _db.open_project_backend(project_id)

        region_ftype = backend.feature_type.upsert_feature_type(
            type_slug="region", name="Region", geometry_family="polygon"
        )
        region_src = backend.source_catalog.register_or_get_source(
            slot_name="region",
            provider="custom",
            storage_type="vector",
            integration_role="region",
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

        seeded = {
            "region_src": region_src.id,
            "region_ftype": region_ftype.id,
            "osm_src": osm_src.id,
        }
        yield backend, project_id, snapshot_id, seeded


@pytest.mark.integration
@pytest.mark.network
def test_osm_auto_fetch_andorra_end_to_end(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any]],
    tmp_path: Path,
) -> None:
    """Full Region → OsmLoader (Mode B) chain against the real
    Geofabrik server. AOI = central Andorra; expects ~MB-scale PBF
    download, MD5 verification against the upstream sidecar,
    and standardized parquet on disk."""
    backend, project_id, snapshot_id, seeded = project_apply

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    # Well inside Andorra: an AOI that crosses the border is covered only by the
    # neighbouring region's extract, hundreds of MB (Monaco's did, 394 MB).
    andorra_bbox = (1.51, 42.50, 1.53, 42.52)
    results = runner.run(
        [RegionLoader, OsmLoader],
        sources={
            "region": seeded["region_src"],
            "osm": seeded["osm_src"],
        },
        params_by_role={
            "region": {
                "bounds": {"bbox": andorra_bbox},
                "feature_type_id": str(seeded["region_ftype"]),
            },
            "osm": {
                # No source_path → triggers Mode B auto-fetch.
                "aoi_bbox": andorra_bbox,
                "osm_extract_source": "Geofabrik",
            },
        },
    )

    osm_run = backend.ingestion_run.get(results["osm"].ingestion_run_id)
    assert osm_run.status == "succeeded"

    # The standardized parquet lands in a content-addressed subdir
    # (``<key16>/osm.parquet``) under the scratch standardized_dir
    # (no durable artifact_dir plumbed here), so re-applies reuse the
    # prior QuackOSM parse — glob recursively.
    std_root = tmp_path / "scratch" / "osm" / "standardized"
    parquets = list(std_root.glob("**/*.parquet"))
    assert len(parquets) == 1
    assert parquets[0].name == "osm.parquet"
    rows = pq.read_metadata(parquets[0]).num_rows
    # The PBF clipped to the AOI should produce a healthy
    # number of OSM features even at the smallest scale.
    assert rows >= 100, f"expected >=100 OSM records in the AOI, got {rows}"


@pytest.mark.integration
def test_osm_aoi_bbox_derived_from_region_at_runtime(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any]],
    tmp_path: Path,
) -> None:
    """End-to-end proof of the runner's ``resolve_runtime_params`` hook:
    OsmLoader is given NO ``aoi_bbox`` (Mode A, operator PBF), yet the
    standardized parquet is clipped to the resolved region's bounds — the
    runner injected ``aoi_bbox`` from the RegionLoader output before the OSM
    steps ran. Offline (local tiny PBF), so it exercises the wiring for every
    region kind without the networked Geofabrik path.
    """
    backend, project_id, snapshot_id, seeded = project_apply

    pbf = tmp_path / "tiny.osm.pbf"
    write_tiny_pbf(pbf)  # fixture nodes sit around (7.42, 43.73)
    region_bbox = (7.41, 43.72, 7.43, 43.74)

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    results = runner.run(
        [RegionLoader, OsmLoader],
        sources={"region": seeded["region_src"], "osm": seeded["osm_src"]},
        params_by_role={
            "region": {
                "bounds": {"bbox": region_bbox},
                "feature_type_id": str(seeded["region_ftype"]),
            },
            # Mode A: operator PBF, deliberately NO aoi_bbox — the hook must
            # supply it from the region so standardize clips to the region.
            "osm": {"source_path": str(pbf)},
        },
    )

    osm_run = backend.ingestion_run.get(results["osm"].ingestion_run_id)
    assert osm_run.status == "succeeded"
    # The standardized asset records the runtime-derived clip bbox. The OSM
    # ACQUISITION loader derives its AOI from the BUFFERED region plus OSMnx's
    # 500 m graph-construction guard, so fetch/clip cannot truncate ways needed
    # before the final graph is simplified and clipped back to the region.
    from ghsci.loaders.builtins._upstreams import region_aoi_bbox
    from ghsci.loaders.builtins.osm_network_extract import NETWORK_GUARD_M

    std_meta = results["osm"].standardized_asset.metadata_json
    expected_aoi = region_aoi_bbox(
        results["region"], prefer_buffered=True, margin_m=NETWORK_GUARD_M
    )
    assert expected_aoi is not None
    assert std_meta["aoi_bbox"] == pytest.approx(expected_aoi)
    # Sanity: the buffered acquisition AOI strictly contains the analysis region.
    assert std_meta["aoi_bbox"][0] < region_bbox[0]
    assert std_meta["aoi_bbox"][2] > region_bbox[2]
    assert std_meta["record_count"] >= 1
