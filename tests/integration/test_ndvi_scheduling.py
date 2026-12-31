"""Exercise the actual writer, imagery cache and task rows with an offline image."""

from pathlib import Path
from threading import Event, get_ident
from typing import Any
from unittest.mock import MagicMock

import pytest

from ghsci.cache.sources import source_catalog_for
from ghsci.imagery import earth_engine_client as client
from ghsci.imagery import green_ee
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.storage.errors import DatabaseInvalidatedError
from ghsci.testing import make_project_config
from tests._support.backends import CONTRACT_BACKENDS, open_backend, open_project
from tests._support.control_plane import seed_project
from tests._support.progress import phase_tasks, plane_progress
from tests._support.real_chain import write_population_raster


@pytest.mark.integration
@pytest.mark.parametrize("kind", CONTRACT_BACKENDS)
@pytest.mark.parametrize("fault", ["timeout", "truncated", "fatal", "cancel"])
def test_ndvi_failure_isolation(
    fault: str, kind: str, plane: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = get_ident()
    grid_started = Event()
    requests: list[int] = []
    cancelled = Event()
    bus = MagicMock()
    bus.is_cancelled.side_effect = lambda _: cancelled.is_set()
    original = RasterGridLoader.derive_columnar

    def derive(*args: Any, **kwargs: Any) -> Any:
        assert get_ident() == writer
        grid_started.set()
        if fault == "fatal":
            raise DatabaseInvalidatedError("fatal during local task")
        return original(*args, **kwargs)

    def fetch(*args: Any) -> bytes:
        requests.append(get_ident())
        assert grid_started.wait(5)
        if fault == "cancel":
            cancelled.set()
        if fault != "timeout":
            return b"truncated"
        raise client.EarthEngineUnavailable("image timed out")

    monkeypatch.setattr(RasterGridLoader, "derive_columnar", derive)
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
        path = write_population_raster(
            tmp_path / "pop.tif", shape=(10, 10), origin=(7.6, 45.1), pixel=0.001
        )
        catalog = tmp_path / "control.sqlite"
        run = Orchestrator(
            event_bus=bus,
            global_backend=plane_progress(plane, pid),
            project_backend=project,
            project_id=pid,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            artifact_dir=tmp_path / "artifacts",
            cache_catalog_path=catalog,
            code_version="test",
            loader_classes=[RegionLoader, NdviYearLoader, RasterGridLoader],
            indicator_slugs=[],
            sources=provision.sources,
            params_by_role={
                "region": {
                    "bounds": {"bbox": (7.6, 45.09, 7.61, 45.1)},
                    "feature_type_id": str(ft["region"]),
                },
                "raster_grid": {
                    "feature_type_id": str(ft["grid_cell"]),
                    "source_path": str(path),
                    "attribute_key": "population_total",
                    "unit": "people",
                    "validate_as_cog": False,
                },
                "ndvi_year": {
                    "feature_type_id": str(ft["ndvi_year"]),
                    "method": "legacy_ee",
                    "year": 2025,
                },
            },
        ).run()
        tasks = {t.node_ref.split(".")[1]: t for t in phase_tasks(plane, run.id)}
        assert len(requests) == 1 and requests[0] != writer, tasks
        if fault == "fatal":
            assert tasks["raster_grid"].status == "failed"
            assert tasks["ndvi_year"].status == "skipped"
            assert run.status == "failed"
        elif fault == "cancel":
            assert tasks["ndvi_year"].status == "cancelled"
            assert run.status == "cancelled"
        else:
            assert tasks["raster_grid"].status == "succeeded"
            assert tasks["ndvi_year"].status == "failed"
            if fault == "timeout":
                assert "image timed out" in str(tasks["ndvi_year"].error)
        assert not source_catalog_for(str(catalog)).list_project_sources(
            str(pid), "ndvi_year"
        )
