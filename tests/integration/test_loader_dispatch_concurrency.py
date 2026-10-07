"""The loader dispatcher at ``loader_workers > 1``.

Everything else in the suite runs the dispatcher at its default of one worker,
where it degenerates to the old sequential loop. These tests are the only ones
that make loaders actually overlap, through the real orchestrator:

- two independent loaders must be running AT THE SAME TIME to get past a
  barrier (run one at a time, the barrier times out — the negative control);
- one sibling failing leaves the other, and the other's dependents, alone;
- a fatal database error stops scheduling but lets in-flight work drain;
- source prefetch starts with the run id under the concurrent scheduler.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders import loader_registry, source_loader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.orchestration import Orchestrator
from ghsci.storage.errors import DatabaseInvalidatedError
from ghsci.storage.ids import ProjectId
from tests._support.duckdb_backend import duckdb_backend
from tests._support.real_chain import seed_real_chain_backend
from tests.integration.test_orchestrator import _BBOX, _project_config

pytestmark = [pytest.mark.integration]

_BARRIER_TIMEOUT_S = 5.0


@pytest.fixture
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id


@pytest.fixture
def registry() -> Iterator[None]:
    saved = dict(loader_registry._loaders)  # noqa: SLF001
    try:
        yield
    finally:
        loader_registry._loaders.clear()  # noqa: SLF001
        loader_registry._loaders.update(saved)  # noqa: SLF001


def _loader(
    role: str,
    upstreams: list[str],
    derive: Callable[[], None] | None = None,
    prefetch: Callable[..., None] | None = None,
) -> type:
    """A throwaway loader whose ``derive`` runs ``derive()`` and writes nothing."""

    def step(self: Any, ctx: LoaderContext, up: dict[str, Any]) -> CuratedWriteBatch:
        if derive is not None:
            derive()
        return CuratedWriteBatch()

    members: dict[str, Any] = {"derive": step}
    if prefetch is not None:
        members["prefetch_source"] = staticmethod(prefetch)
    return source_loader(
        provider="derived",
        integration_role=role,
        upstream_loaders=upstreams,
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )(type(f"_Loader_{role}", (), members))


def _run(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    loaders: list[type],
    *,
    workers: int,
) -> tuple[Any, dict[str, str]]:
    global_backend, project_backend, project_id = backends
    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    sources: dict[str, Any] = {"region": seeded["region_src"]}
    for cls in loaders:
        role = cls.__loader_spec__.integration_role  # type: ignore[attr-defined]
        sources[role] = project_backend.source_catalog.register_or_get_source(
            slot_name=role,
            provider="custom",
            storage_type="vector",
            integration_role="custom",
            loader="custom",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "x",
                "attribution": "x",
                "license": "CC0-1.0",
                "citations": ["x"],
            },
        ).id
    final = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch",
        code_version="test",
        loader_classes=[RegionLoader, *loaders],
        indicator_slugs=[],
        sources=sources,
        params_by_role={
            "region": {
                "bounds": {"bbox": _BBOX},
                "feature_type_id": str(seeded["region_ftype"]),
            }
        },
        loader_max_workers=workers,
    ).run()
    statuses = {
        (t.node_ref.split(".")[1] if "." in t.node_ref else t.node_ref): t.status
        for t in global_backend.task.list_for_run(final.id)
    }
    return final, statuses


def _meet(barrier: threading.Barrier) -> Callable[[], None]:
    return lambda: barrier.wait(timeout=_BARRIER_TIMEOUT_S)


def test_independent_loaders_really_overlap(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    registry: None,
) -> None:
    barrier = threading.Barrier(2)
    loaders = [
        _loader("sib_a", ["region"], _meet(barrier)),
        _loader("sib_b", ["region"], _meet(barrier)),
    ]

    final, status = _run(backends, tmp_path, loaders, workers=3)

    assert (status["sib_a"], status["sib_b"]) == ("succeeded", "succeeded"), status
    assert final.status == "succeeded"


def test_one_worker_runs_them_one_at_a_time(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    registry: None,
) -> None:
    """The negative control for the test above: the same two loaders cannot meet
    at the barrier when only one runs at a time, so the barrier is a real probe
    of overlap and not something that always passes."""
    barrier = threading.Barrier(2)
    loaders = [
        _loader("sib_a", ["region"], _meet(barrier)),
        _loader("sib_b", ["region"], _meet(barrier)),
    ]

    final, status = _run(backends, tmp_path, loaders, workers=1)

    assert "failed" in (status["sib_a"], status["sib_b"]), status
    assert final.status == "failed"


def test_a_failing_sibling_leaves_the_other_and_its_dependents_alone(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    registry: None,
) -> None:
    barrier = threading.Barrier(2)

    def boom() -> None:
        barrier.wait(timeout=_BARRIER_TIMEOUT_S)
        raise RuntimeError("simulated loader failure")

    loaders = [
        _loader("sib_a", ["region"], boom),
        _loader("sib_b", ["region"], _meet(barrier)),
        _loader("after_a", ["sib_a"]),
        _loader("after_b", ["sib_b"]),
    ]

    final, status = _run(backends, tmp_path, loaders, workers=3)

    assert status["sib_a"] == "failed"
    assert status["sib_b"] == "succeeded"
    assert status["after_a"] == "skipped"
    assert status["after_b"] == "succeeded"
    assert final.status == "failed"


def test_a_fatal_database_error_stops_scheduling_but_lets_in_flight_work_drain(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    registry: None,
) -> None:
    barrier = threading.Barrier(2)

    def fatal() -> None:
        barrier.wait(timeout=_BARRIER_TIMEOUT_S)
        raise DatabaseInvalidatedError("simulated fatal error")

    loaders = [
        _loader("sib_a", ["region"], fatal),
        _loader("sib_b", ["region"], _meet(barrier)),
        _loader("after_b", ["sib_b"]),
    ]

    final, status = _run(backends, tmp_path, loaders, workers=3)

    assert status["sib_a"] == "failed"
    # In flight when the fatal landed: left to finish, not yanked mid-transaction.
    assert status["sib_b"] == "succeeded"
    # Would have become ready afterwards: never scheduled on a dead database.
    assert status["after_b"] == "skipped"
    assert final.status == "failed"


def test_source_prefetch_starts_under_the_concurrent_scheduler(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    registry: None,
) -> None:
    """The scheduler's own call to ``_start_source_prefetch`` — the one that must
    pass the run id since cancellation reaches prefetch threads through it."""
    prefetched: list[str] = []

    def hook(role: str) -> Callable[..., None]:
        return lambda params, upstreams, **kwargs: prefetched.append(role)

    loaders = [
        _loader("sib_a", ["region"], prefetch=hook("sib_a")),
        _loader("sib_b", ["region"], prefetch=hook("sib_b")),
    ]

    final, status = _run(backends, tmp_path, loaders, workers=3)

    assert final.status == "succeeded", status
    # Started once region settled, for the loaders still to run. The pool is shut
    # down with wait=True before the run returns, so both hooks have finished.
    assert sorted(prefetched) == ["sib_a", "sib_b"]
