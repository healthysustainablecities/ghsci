"""PMTiles materialization overlaps the indicator phase instead of blocking it.

The Turin review measured 19 s of inline tile building between the loader
chain and the first indicator. These tests pin the replacement contract at
the orchestrator level (tile *content* is covered by
``test_pmtiles_materialization.py`` — the builder itself is unchanged):

- GEOMETRY layers build while indicators run (the build stub refuses to finish
  until it has watched the indicator task succeed, so the old inline ordering
  would deadlock-and-fail this test, not flake it);
- layers that BAKE indicator values do the opposite — they must not start until
  the indicator phase has committed, because the export reads ``is_current``
  results and would otherwise publish tiles holding the previous run's numbers;
- the run does not report terminal status until the build finished;
- a failing build never fails the analysis run.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

import ghsci.spatial.pmtiles as pmtiles_module
from ghsci.orchestration.publication import ServingArtifactConfig
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_population_source, make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.progress import phase_tasks, plane_progress
from tests._support.real_chain import (
    POPULATION_DENSITY_SLUGS,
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
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane], tmp_path: Path
) -> Any:
    global_backend, project_backend, project_id, plane = backends
    config = make_project_config(
        name="pmtiles overlap test",
        codename="pmtiles-overlap",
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
        scratch_dir=tmp_path / "scratch",
        bbox=_BBOX,
        serving=ServingArtifactConfig(pmtiles_enabled=True),
        artifact_dir=tmp_path / "artifacts",
    )


@pytest.mark.integration
def test_indicators_complete_while_tiles_build_and_run_waits_for_the_build(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, plane = backends
    build_finished_at: list[float] = []
    build_thread_name: list[str] = []
    # (pass, whether the indicator phase had already committed on ENTRY).
    entry_state: list[tuple[str, bool]] = []

    def overlap_stub(*, data_generation: str, specs: Any, **_kwargs: Any) -> list[Any]:
        """Geometry pass: finish ONLY after the indicator task of this run
        succeeded. Inline (pre-overlap) ordering runs it before indicators
        start, so the poll below would exhaust its deadline and raise —
        deterministic failure, not a timing flake.

        Baked pass: record whether indicators were already done on entry. An
        assertion here would be swallowed by the orchestrator's build-failure
        guard, so the check is made by the test body instead."""
        build_thread_name.append(threading.current_thread().name)
        run_id = RunId(UUID(data_generation))

        def indicators_committed() -> bool:
            tasks = phase_tasks(plane, run_id)
            indicator = [t for t in tasks if t.kind == "indicator_compute"]
            return bool(indicator) and all(t.status == "succeeded" for t in indicator)

        if any(spec.bake_indicators for spec in specs):
            entry_state.append(("baked", indicators_committed()))
            build_finished_at.append(time.monotonic())
            return []

        entry_state.append(("geometry", indicators_committed()))
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if indicators_committed():
                build_finished_at.append(time.monotonic())
                return []
            time.sleep(0.05)
        raise AssertionError(
            "indicator task never succeeded while the tile build was in "
            "flight — the phases are serialized again"
        )

    monkeypatch.setattr(pmtiles_module, "materialize_pmtiles", overlap_stub)

    orch = _orchestrator(backends, tmp_path)
    final = orch.run()
    run_returned_at = time.monotonic()

    assert final.status == "succeeded"
    assert build_thread_name == ["pmtiles-materialize", "pmtiles-materialize"]
    assert build_finished_at, "tile build never ran"
    # Geometry overlapped: it entered before the indicator phase had committed.
    assert entry_state[0] == ("geometry", False)
    # Baked did NOT overlap. This is the correctness contract: entering early
    # means exporting the PREVIOUS run's values into this generation's tiles,
    # which paints stale numbers under breaks computed from the new ones.
    assert entry_state[1] == ("baked", True)
    # Terminal status waited for the build to finish.
    assert run_returned_at >= max(build_finished_at)


@pytest.mark.integration
def test_a_failing_tile_build_does_not_fail_the_run(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_stub(**_kwargs: Any) -> list[Any]:
        raise RuntimeError("simulated tile build failure")

    monkeypatch.setattr(pmtiles_module, "materialize_pmtiles", broken_stub)

    orch = _orchestrator(backends, tmp_path)
    final = orch.run()

    assert final.status == "succeeded"


@pytest.mark.integration
def test_indicator_phase_run_builds_tiles_into_the_resolved_generation(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The workflow split: the data-preparation run gets no tile build
    (``pmtiles_enabled=False`` from the worker), the INDICATOR run builds the
    tiles — into the generation directory the workflow resolved (the current
    data-preparation phase run id the map client fetches), not its own run id."""
    from ghsci.orchestration import Orchestrator

    _, project_backend, project_id, plane = backends
    seen: list[dict[str, Any]] = []

    def recording_stub(**kwargs: Any) -> list[Any]:
        seen.append(
            {
                "data_generation": kwargs.get("data_generation"),
                "thread": threading.current_thread().name,
                "specs": kwargs.get("specs") or (),
            }
        )
        return []

    monkeypatch.setattr(pmtiles_module, "materialize_pmtiles", recording_stub)

    # Ingest phase, tiles disabled (workflow data-preparation semantics).
    ingest_orch = _orchestrator(backends, tmp_path)
    ingest_orch._serving = ServingArtifactConfig()  # tiles disabled
    assert ingest_orch.run().status == "succeeded"
    assert seen == []

    # Indicator phase run with the workflow-resolved generation key.
    orch = Orchestrator(
        global_backend=plane_progress(plane, project_id, "indicator_computation"),
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=ingest_orch._config_snapshot_id,
        scratch_dir=tmp_path / "scratch-indicators",
        code_version="test",
        loader_classes=[],
        indicator_slugs=list(POPULATION_DENSITY_SLUGS),
        sources={},
        params_by_role={},
        artifact_dir=tmp_path / "artifacts",
        serving=ServingArtifactConfig(
            pmtiles_enabled=True,
            data_generation="data-prep-phase-run-id",
        ),
    )
    final = orch.run()

    assert final.status == "succeeded"
    assert final.kind == "indicator_computation"
    # Two passes now — geometry (overlapping) then baked (after the join) — both
    # into the workflow-resolved generation, both on the build thread.
    assert [s["data_generation"] for s in seen] == [
        "data-prep-phase-run-id",
        "data-prep-phase-run-id",
    ]
    assert [s["thread"] for s in seen] == [
        "pmtiles-materialize",
        "pmtiles-materialize",
    ]
    assert [any(spec.bake_indicators for spec in s["specs"]) for s in seen] == [
        False,
        True,
    ]
