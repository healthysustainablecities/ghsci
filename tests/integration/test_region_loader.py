"""Tier 4 — RegionLoader end-to-end through LoaderRunner.

Per ``19_POPULATION_VERTICAL_SLICE.md`` "Curated features": the
region is one of the spatial-unit options the population workflow
uses. This test exercises the simplest concrete loader against both
backends.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.registry import LoaderRegistryError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId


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
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(project_id), project_id
        finally:
            backend.close()


def _seed(backend: Any) -> tuple[Any, Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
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
    return ftype, source


@pytest.mark.integration
def test_region_loader_writes_one_feature(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    ftype, source = _seed(backend)

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    results = runner.run(
        [RegionLoader],
        sources={"region": source.id},
        params_by_role={
            "region": {
                "kind": "bounds",
                "bounds": {"bbox": [0.0, 0.0, 1.0, 1.0]},
                "feature_type_id": str(ftype.id),
                # buffer off → a single (analysis) region. This suite tests the
                # analysis-region round-trip; the buffered acquisition region
                # RegionLoader emits when buffer_m > 0 is covered by the unit
                # tests (test_region_loader_unit.py / test_roi.py).
                "buffer_m": 0.0,
            }
        },
    )

    assert "region" in results
    region_features = backend.feature.list_current_features(feature_type_slug="region")
    assert len(region_features) == 1
    feat = region_features[0]
    assert feat.source_record_ref == "project_region"
    assert feat.attributes_json == {
        "kind": "bounds",
        "bbox": [0.0, 0.0, 1.0, 1.0],
        "crs": "EPSG:4326",
    }
    # WKB starts with little-endian polygon header (0103) — slice 4
    # repeats this assertion for grid_cell features so the runner's
    # geometry round-trip stays solid as more loaders land.
    assert feat.geometry_wkb_hex.upper().startswith("0103")


@pytest.mark.integration
def test_region_loader_place_mode_end_to_end(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``kind="place"`` resolves a polygon via the (faked) geocoder and
    writes one region feature with OSM provenance + ODbL attribution; a
    re-apply reuses the same succeeded ingestion_run (stable identity)."""
    from ghsci.loaders.builtins import region as region_module
    from ghsci.testing import FakeGeocodingService, make_geocode_result

    backend, project_id = project_backend
    ftype, source = _seed(backend)
    monkeypatch.setattr(
        region_module,
        "_make_geocoder",
        lambda: FakeGeocodingService(make_geocode_result(display_name="Las Palmas")),
    )

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    params_by_role = {
        "region": {
            "kind": "place",
            "place": {"query": "Las Palmas de Gran Canaria", "country_code": "ES"},
            "feature_type_id": str(ftype.id),
            # buffer off → a single (analysis) region (see writes_one_feature).
            "buffer_m": 0.0,
        }
    }
    results = runner.run(
        [RegionLoader], sources={"region": source.id}, params_by_role=params_by_role
    )
    first_ingestion_id = results["region"].ingestion_run_id

    region_features = backend.feature.list_current_features(feature_type_slug="region")
    assert len(region_features) == 1
    feat = region_features[0]
    assert feat.source_record_ref == "project_region"
    assert feat.attributes_json["kind"] == "place"
    assert feat.attributes_json["query"] == "Las Palmas de Gran Canaria"
    assert feat.attributes_json["attribution"] == "OpenStreetMap via Nominatim"
    assert feat.attributes_json["license"] == "ODbL"
    assert feat.geometry_wkb_hex.upper().startswith("0103")  # polygon header

    # Re-apply with identical place params → same idempotency key → the
    # succeeded ingestion_run is reused (request-identity fingerprint).
    results2 = runner.run(
        [RegionLoader], sources={"region": source.id}, params_by_role=params_by_role
    )
    assert results2["region"].ingestion_run_id == first_ingestion_id


@pytest.mark.integration
def test_region_loader_reapply_creates_new_current_row(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Re-running with a different bbox retires the prior region row
    (current-row uniqueness on ``(feature_type_id, source_id,
    source_record_ref)``)."""
    backend, project_id = project_backend
    ftype, source = _seed(backend)
    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )

    runner.run(
        [RegionLoader],
        sources={"region": source.id},
        params_by_role={
            "region": {
                "bounds": {"bbox": [0.0, 0.0, 1.0, 1.0]},
                "feature_type_id": str(ftype.id),
                # buffer off → a single (analysis) region (see writes_one_feature).
                "buffer_m": 0.0,
            }
        },
    )
    runner.run(
        [RegionLoader],
        sources={"region": source.id},
        params_by_role={
            "region": {
                "bounds": {"bbox": [5.0, 5.0, 6.0, 6.0]},
                "feature_type_id": str(ftype.id),
                "buffer_m": 0.0,
            }
        },
    )

    listed = backend.feature.list_current_features(feature_type_slug="region")
    assert len(listed) == 1
    assert listed[0].attributes_json["bbox"] == [5.0, 5.0, 6.0, 6.0]


@pytest.mark.integration
def test_region_loader_validates_bbox(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Bad bbox is rejected by the runner's params-validation step
    *before* opening any ingestion_run, so no orphan ``running`` row
    is left behind."""
    backend, project_id = project_backend
    ftype, source = _seed(backend)
    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )

    with pytest.raises(LoaderRegistryError, match="params failed validation"):
        runner.run(
            [RegionLoader],
            sources={"region": source.id},
            params_by_role={
                "region": {
                    "bounds": {"bbox": [1.0, 1.0, 0.0, 0.0]},  # inverted
                    "feature_type_id": str(ftype.id),
                }
            },
        )

    # No region feature landed.
    assert backend.feature.list_current_features(feature_type_slug="region") == []
    # And no orphan ingestion_run row was opened — params validate
    # before _open_ingestion_run, fail-fast.
    runs = backend.ingestion_run.list_by_source(source.id)
    assert runs == [], f"orphan ingestion_run rows: {runs}"


@pytest.mark.integration
def test_region_loader_unsupported_kind_raises(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """An unknown ``kind`` must surface a clear ValidationError."""
    backend, project_id = project_backend
    ftype, source = _seed(backend)
    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    # The Pydantic model's validator raises ValueError; Pydantic v2
    # wraps it as ValidationError; the runner re-raises as
    # LoaderRegistryError with the original message preserved.
    with pytest.raises(LoaderRegistryError, match="bounds.*file.*place"):
        runner.run(
            [RegionLoader],
            sources={"region": source.id},
            params_by_role={
                "region": {
                    "kind": "hexgrid",
                    "bounds": {"bbox": [0.0, 0.0, 1.0, 1.0]},
                    "feature_type_id": str(ftype.id),
                }
            },
        )
