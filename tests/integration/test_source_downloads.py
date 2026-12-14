"""A source download is its own step, started as soon as the region loads.

Pins the acquisition-overlap contract on the real orchestrator + real loader
chain: a planned download runs once, off the dispatch thread, only after the
region result exists, as a task the loader depends on — and the run's outputs
are the same as a run that downloads nothing (warming a cache must never change
identity). A failed download fails its own step and skips only its loader.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.orchestration import orchestrator as orchestrator_module
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_population_source, make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.progress import phase_tasks, plane_progress
from tests._support.real_chain import (
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)

_BBOX = (0.0, 0.0, 0.2, 0.2)
_RASTER_KWARGS = {"shape": (20, 20), "origin": (0.0, 1.0), "pixel": 0.05}


@pytest.fixture
def backends(
    tmp_path: Path, plane: SqliteControlPlane
) -> Iterator[tuple[Any, Any, ProjectId, SqliteControlPlane]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id, plane


def _orchestrator(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    scratch: str,
) -> Any:
    global_backend, project_backend, project_id, plane = backends
    config = make_project_config(
        name="download test",
        codename="download-test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    seed_project(plane.project_config, project_id, config)
    snap = plane.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)
    return build_real_orchestrator(
        global_backend=plane_progress(plane, project_id),
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / scratch,
        bbox=_BBOX,
    )


@pytest.fixture
def population_downloads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plan a population download although the chain reads a local raster: the
    rule is what decides, and the real hook no-ops for a file it was given."""
    monkeypatch.setitem(
        orchestrator_module._DOWNLOAD_RULES,  # noqa: SLF001
        "raster_grid",
        lambda _params, _cached: True,
    )


def _loader_tasks(plane: SqliteControlPlane, run_id: Any) -> dict[str, Any]:
    return {
        t.node_ref.split(".")[1]
        + (".download" if t.node_ref.endswith(".download") else ""): t
        for t in phase_tasks(plane, run_id)
        if t.kind == "loader_step"
    }


@pytest.mark.integration
@pytest.mark.usefixtures("population_downloads")
def test_a_download_runs_once_as_its_own_step_after_the_region(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, plane = backends
    calls: list[dict[str, Any]] = []

    def recording_download(
        params: dict[str, Any], upstreams: dict[str, Any], **kwargs: Any
    ) -> None:
        calls.append(
            {
                "thread": threading.current_thread().name,
                "has_region": "region" in upstreams,
            }
        )

    monkeypatch.setattr(
        RasterGridLoader,
        "prefetch_source",
        classmethod(
            lambda cls, params, upstreams, **kwargs: recording_download(
                params, upstreams, **kwargs
            )
        ),
    )

    final = _orchestrator(backends, tmp_path, "scratch-download").run()

    assert final.status == "succeeded"
    assert len(calls) == 1, f"download ran {len(calls)}x"
    assert calls[0]["thread"].startswith("download")
    assert calls[0]["has_region"] is True
    tasks = _loader_tasks(plane, final.id)
    download, loader = tasks["raster_grid.download"], tasks["raster_grid"]
    assert download.status == "succeeded"
    assert download.id in loader.depends_on_task_ids

    # Identity parity: a second apply reuses the same ingestion runs — a
    # warmed cache changes nothing about what the loaders produce.
    rerun = _orchestrator(backends, tmp_path, "scratch-rerun").run()
    assert rerun.status == "succeeded"
    first_ids = {
        ref: str(t.ingestion_run_id)
        for ref, t in tasks.items()
        if not ref.endswith(".download")
    }
    second_ids = {
        ref: str(t.ingestion_run_id)
        for ref, t in _loader_tasks(plane, rerun.id).items()
        if not ref.endswith(".download")
    }
    assert first_ids == second_ids


@pytest.mark.integration
@pytest.mark.usefixtures("population_downloads")
def test_a_failed_download_fails_its_step_and_skips_its_loader(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, plane = backends

    def broken_download(cls: type, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("simulated download failure")

    monkeypatch.setattr(
        RasterGridLoader, "prefetch_source", classmethod(broken_download)
    )

    final = _orchestrator(backends, tmp_path, "scratch-broken").run()

    assert final.status == "failed"
    tasks = _loader_tasks(plane, final.id)
    assert tasks["raster_grid.download"].status == "failed"
    assert "simulated download failure" in (tasks["raster_grid.download"].error or "")
    assert tasks["raster_grid"].status == "skipped"
    assert tasks["region"].status == "succeeded"
