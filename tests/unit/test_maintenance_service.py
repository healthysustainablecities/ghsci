"""Tier 2 — ``api.maintenance_service`` filesystem ops + storage sizing.

Pure-filesystem behaviour: the storage-usage walk, the cross-project download
cache + scratch clears, and the ``deployment is None`` no-op guard (MemoryBackend
/ test apps have no on-disk roots).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.api import maintenance_service as svc
from ghsci.settings import DeploymentConfig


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
    # MemoryBackend / test apps: no deployment, no filesystem roots.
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
