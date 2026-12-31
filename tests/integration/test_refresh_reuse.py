"""Refreshing the same recipe supersedes its landing without another download."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from ghsci.imagery import earth_engine_client as client
from ghsci.imagery import green_ee
from ghsci.imagery.grid import Grid
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.testing import make_project_config
from tests._support.backends import CONTRACT_BACKENDS, open_backend, open_project
from tests._support.control_plane import seed_project
from tests._support.geotiff import geotiff_bytes
from tests._support.progress import phase_tasks, plane_progress


@pytest.mark.integration
@pytest.mark.parametrize("kind", CONTRACT_BACKENDS)
def test_refresh_reuses_verified_replacement(
    kind: str, plane: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = 0

    def fetch(image: Any, grid: Grid) -> bytes:
        nonlocal requests
        requests += 1
        return geotiff_bytes(np.full((2, *grid.shape), requests, "float32"), grid)

    monkeypatch.setattr(green_ee, "ee", MagicMock())
    monkeypatch.setattr(client, "connect", lambda: None)
    monkeypatch.setattr(client, "info", lambda obj: ["scene"])
    monkeypatch.setattr(client, "computed", fetch)

    with open_backend(kind, tmp_path) as backend:
        project, pid, _ = open_project(backend)
        config = make_project_config()
        seed_project(plane.project_config, pid, config)
        snap = plane.project_config.create_snapshot(
            pid, config, source="api", code_version="test"
        )
        provision = provision_apply(config, project)
        ft = provision.feature_type_ids
        catalog = tmp_path / "control.sqlite"

        def launch(*, refresh: bool = False) -> Path:
            run = Orchestrator(
                cache_dir=tmp_path / "cache",
                force_refresh=refresh,
                source_update_mode="force_redownload" if refresh else "use_available",
                global_backend=plane_progress(plane, pid),
                project_backend=project,
                project_id=pid,
                config_snapshot_id=snap.id,
                scratch_dir=tmp_path / "scratch",
                artifact_dir=tmp_path / "artifacts",
                cache_catalog_path=catalog,
                code_version="test",
                loader_classes=[RegionLoader, NdviYearLoader],
                indicator_slugs=[],
                sources=provision.sources,
                params_by_role={
                    "region": {
                        "bounds": {"bbox": (7.6, 45.09, 7.61, 45.1)},
                        "feature_type_id": str(ft["region"]),
                    },
                    "ndvi_year": {
                        "feature_type_id": str(ft["ndvi_year"]),
                        "method": "legacy_ee",
                        "year": 2025,
                    },
                },
            ).run()

            tasks = phase_tasks(plane, run.id)
            assert len(tasks) == 2 and all(t.status == "succeeded" for t in tasks)

            task = next(t for t in tasks if ".ndvi_year." in t.node_ref)
            manifest = project.loader_manifest.get_manifest(str(task.ingestion_run_id))
            (artifact,) = manifest.required_artifacts
            return Path(artifact.root_path) / "ndvi.tif"

        original = launch()
        refreshed = launch(refresh=True)
        assert original != refreshed
        assert requests == 2

        # The old ingestion must adopt the replacement, even when the bytes
        # changed. A subsequent no-op must still reference the refreshed file.
        assert launch() == refreshed
        assert launch() == refreshed
        assert requests == 2
        refreshed.unlink()
        repaired = launch()
        assert repaired.is_file() and repaired != refreshed
        assert requests == 3
