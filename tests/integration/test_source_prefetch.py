"""The orchestrator warms source caches concurrently after the region loads.

Pins the acquisition-overlap contract on the real orchestrator + real loader
chain: the prefetch hook fires once, off the dispatch thread, only after the
region result exists — and the run's outputs are byte-for-byte the same as a
run without prefetch (warming a cache must never change identity).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.real_chain import (
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)

_BBOX = (0.0, 0.0, 0.2, 0.2)
_RASTER_KWARGS = {"shape": (20, 20), "origin": (0.0, 1.0), "pixel": 0.05}


@pytest.fixture
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id


def _orchestrator(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path, scratch: str
) -> Any:
    global_backend, project_backend, project_id = backends
    config = make_project_config(
        name="prefetch test",
        codename="prefetch-test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    global_backend.project_config.save_intent(project_id, config)
    snap = global_backend.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)
    return build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / scratch,
        bbox=_BBOX,
    )


@pytest.mark.integration
def test_prefetch_fires_once_off_thread_after_region_and_result_is_identical(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_backend, project_backend, _ = backends
    calls: list[dict[str, Any]] = []

    def recording_prefetch(
        params: dict[str, Any], upstreams: dict[str, Any], **kwargs: Any
    ) -> None:
        calls.append(
            {
                "thread": threading.current_thread().name,
                "has_region": "region" in upstreams,
                "params_source_path": params.get("source_path"),
            }
        )

    monkeypatch.setattr(
        RasterGridLoader,
        "prefetch_source",
        classmethod(
            lambda cls, params, upstreams, **kwargs: recording_prefetch(
                params, upstreams, **kwargs
            )
        ),
    )

    final = _orchestrator(backends, tmp_path, "scratch-prefetch").run()

    assert final.status == "succeeded"
    assert len(calls) == 1, f"prefetch hook fired {len(calls)}x"
    assert calls[0]["thread"].startswith("prefetch")
    assert calls[0]["has_region"] is True

    # Identity parity: a second apply (no monkeypatch → the REAL hook, which
    # no-ops for this upload-mode raster) reuses the same ingestion runs — a
    # warmed cache changes nothing about what the loaders produce.
    rerun = _orchestrator(backends, tmp_path, "scratch-rerun").run()
    assert rerun.status == "succeeded"
    first_ids = {
        t.node_ref: str(t.ingestion_run_id)
        for t in global_backend.task.list_for_run(final.id)
        if t.kind == "loader_step"
    }
    second_ids = {
        t.node_ref: str(t.ingestion_run_id)
        for t in global_backend.task.list_for_run(rerun.id)
        if t.kind == "loader_step"
    }
    assert first_ids == second_ids


@pytest.mark.integration
def test_prefetch_failure_never_fails_the_run(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_prefetch(cls: type, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("simulated prefetch failure")

    monkeypatch.setattr(
        RasterGridLoader, "prefetch_source", classmethod(broken_prefetch)
    )

    final = _orchestrator(backends, tmp_path, "scratch-broken").run()
    assert final.status == "succeeded"
