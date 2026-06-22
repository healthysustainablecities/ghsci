"""Tier 2 — ``api.maintenance_service`` filesystem ops + storage sizing.

Pure-filesystem behaviour: the storage-usage walk, the cross-project download
cache + scratch clears, and the ``deployment is None`` no-op guard (a test app
with no bound deployment has no on-disk roots).
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.api import maintenance_service as svc
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.duckdb_backend import duckdb_backend


def _deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


@pytest.fixture
def seeded(tmp_path: Path) -> DeploymentConfig:
    """A deployment whose data tree has one file in each category."""
    deployment = _deployment(tmp_path)
    _write(Path(deployment.cache.dir) / "osm" / "extract.bin", 100)
    _write(tmp_path / "artifacts" / "pid" / "graph.bin", 40)
    _write(Path(deployment.storage.project_db_dir) / "pid" / "project.duckdb", 30)
    _write(Path(deployment.storage.global_db_path), 20)
    _write(tmp_path / "scratch" / "run1" / "worker.log", 50)
    _write(tmp_path / "uploads" / "pop.tif", 10)
    return deployment


@pytest.mark.unit
def test_storage_usage_sums_each_category(seeded: DeploymentConfig) -> None:
    usage = svc.storage_usage(seeded)
    by_key = {c.key: c.bytes for c in usage.categories}
    assert by_key == {
        "downloads": 100,
        "artifacts": 40,
        "project_dbs": 30,
        "global_db": 20,
        "scratch": 50,
        "uploads": 10,
    }
    assert usage.total_bytes == 250


@pytest.mark.unit
def test_clear_downloads_empties_only_the_cache(seeded: DeploymentConfig) -> None:
    svc.clear_downloads(seeded)
    cache_dir = Path(seeded.cache.dir)
    assert cache_dir.exists()  # root preserved, contents gone
    assert list(cache_dir.iterdir()) == []
    # Other categories untouched.
    usage = {c.key: c.bytes for c in svc.storage_usage(seeded).categories}
    assert usage["downloads"] == 0
    assert usage["project_dbs"] == 30
    assert usage["scratch"] == 50


@pytest.mark.unit
def test_clear_scratch_empties_only_scratch(seeded: DeploymentConfig) -> None:
    svc.clear_scratch(seeded)
    scratch = Path(seeded.storage.data_dir) / "scratch"
    assert scratch.exists()
    assert list(scratch.iterdir()) == []
    usage = {c.key: c.bytes for c in svc.storage_usage(seeded).categories}
    assert usage["scratch"] == 0
    assert usage["downloads"] == 100  # untouched


@pytest.mark.unit
def test_none_deployment_is_a_safe_noop() -> None:
    # A test app with no bound deployment: no deployment, no filesystem roots.
    usage = svc.storage_usage(None)
    assert usage.categories == []
    assert usage.total_bytes == 0
    svc.clear_downloads(None)  # must not raise
    svc.clear_scratch(None)


@pytest.mark.unit
def test_clears_are_idempotent_on_missing_roots(tmp_path: Path) -> None:
    # No data tree created — clearing must create the empty root, not crash.
    deployment = _deployment(tmp_path)
    svc.clear_downloads(deployment)
    svc.clear_scratch(deployment)
    assert Path(deployment.cache.dir).exists()
    assert (tmp_path / "scratch").exists()


@pytest.mark.unit
def test_curated_integrity_audit_and_repair_retire_stale_observations(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    with duckdb_backend(tmp_path) as _db:
        backend = _db.open_project_backend(ProjectId(uuid4()))
        ftype = backend.feature_type.upsert_feature_type(
            type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
        )
        source = backend.source_catalog.register_or_get_source(
            slot_name="population",
            provider="test",
            storage_type="raster",
            integration_role="population",
            loader="raster_grid_loader",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "Test",
                "attribution": "Test",
                "license": "CC0-1.0",
                "citations": ["Test"],
            },
        )
        poly_wkb = (
            "0103000000010000000500000000000000000000000000000000000000"
            "000000000000F03F00000000000000000000000000000000000000000000F03F"
            "000000000000F03F0000000000000000000000000000F03F0000000000000000"
        )
        run1 = IngestionRunId(uuid4())
        [old_feature] = backend.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=ftype.id,
                    type_slug="grid_cell",
                    source_id=source.id,
                    ingestion_run_id=run1,
                    geometry_wkb_hex=poly_wkb,
                    source_record_ref="old",
                    valid_from=datetime.now(UTC),
                )
            ]
        )
        backend.observation.bulk_upsert_current_observations(
            [
                ObservationWrite(
                    feature_id=old_feature.id,
                    source_id=source.id,
                    ingestion_run_id=run1,
                    attribute_key="population_total",
                    value_type="numeric",
                    value_numeric=10.0,
                    valid_from=datetime.now(UTC),
                )
            ]
        )

        run2 = IngestionRunId(uuid4())
        backend.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=ftype.id,
                    type_slug="grid_cell",
                    source_id=source.id,
                    ingestion_run_id=run2,
                    geometry_wkb_hex=poly_wkb,
                    source_record_ref="new",
                    valid_from=datetime.now(UTC),
                )
            ]
        )

        audit = svc.audit_curated_integrity(backend)
        assert audit.current_observations_on_retired_features == 1
        assert audit.choropleth_coverage[0].features_missing_current_value == 1

        repaired = svc.repair_curated_integrity(backend)
        assert repaired.current_observations_on_retired_features == 0
        assert repaired.choropleth_coverage[0].features_missing_current_value == 1
