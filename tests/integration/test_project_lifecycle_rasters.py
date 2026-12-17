"""Delete and reset take the value rasters with the rest of the artifacts."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.project_lifecycle import ProjectLifecycle


def _project_with_raster(tmp_path: Path) -> tuple[ProjectLifecycle, ProjectId, Path]:
    deployment = DeploymentConfig.model_validate(
        {"storage": {"data_dir": str(tmp_path)}}
    )
    lifecycle = ProjectLifecycle(deployment)
    pid = ProjectId(uuid4())
    raster = lifecycle.artifacts_dir(pid) / "rasters" / f"{'a' * 64}.tif"
    raster.parent.mkdir(parents=True)
    raster.write_bytes(b"x")
    return lifecycle, pid, raster


def test_delete_removes_rasters(tmp_path: Path) -> None:
    lifecycle, pid, raster = _project_with_raster(tmp_path)

    lifecycle.remove_all(pid)

    assert not raster.exists()


def test_reset_removes_rasters(tmp_path: Path) -> None:
    lifecycle, pid, raster = _project_with_raster(tmp_path)

    lifecycle.remove_data_keeping_diagnostics(pid)

    assert not raster.exists()
