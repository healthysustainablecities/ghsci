"""Tier 2 — build_apply_dag required flags and identity (ADR D6 + D5).

The ``required`` flag is what publication reads: a failed required task blocks
the phase output, a failed optional one becomes a warning on a succeeded
phase. Loaders invalidate everything downstream, so they are required;
indicators are optional until the ``is_critical`` slice lands.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest

from ghsci.loaders import source_loader
from ghsci.orchestration.dag import build_apply_dag
from ghsci.storage.ids import RunId

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_loaders() -> Iterator[None]:
    from ghsci.loaders import loader_registry

    saved = dict(loader_registry._loaders)  # noqa: SLF001
    loader_registry._loaders.clear()  # noqa: SLF001
    yield
    loader_registry._loaders.clear()  # noqa: SLF001
    loader_registry._loaders.update(saved)  # noqa: SLF001


def _loader(role: str, upstreams: list[str]) -> type:
    @source_loader(
        provider="derived",
        integration_role=role,
        upstream_loaders=upstreams,
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _L:
        def derive(self, ctx: object, upstreams: object) -> object:
            raise NotImplementedError

    _L.__name__ = f"L_{role}"
    return _L


def test_loaders_are_required_and_indicators_are_not() -> None:
    _loader("region", [])
    grid = _loader("grid_cells", ["region"])

    plan = build_apply_dag(
        run_id=RunId(uuid4()),
        loader_classes=[grid],  # the leaf only: the registry supplies ``region``
        indicator_slugs=["population_per_sqkm"],
    )

    by_kind = {
        kind: [t.required for t in plan.tasks if t.kind == kind]
        for kind in ("loader_step", "indicator_compute")
    }
    assert by_kind["loader_step"] == [True, True]
    assert by_kind["indicator_compute"] == [False]


def test_task_identity_is_deterministic_per_run() -> None:
    """Same run id → same task ids, so a relaunch adopts durable rows
    instead of planting a parallel DAG (ADR D5)."""
    region = _loader("region", [])
    run_id = RunId(uuid4())

    first = build_apply_dag(
        run_id=run_id, loader_classes=[region], indicator_slugs=["population_per_sqkm"]
    )
    replay = build_apply_dag(
        run_id=run_id, loader_classes=[region], indicator_slugs=["population_per_sqkm"]
    )
    other = build_apply_dag(
        run_id=RunId(uuid4()),
        loader_classes=[region],
        indicator_slugs=["population_per_sqkm"],
    )

    assert [t.id for t in first.tasks] == [t.id for t in replay.tasks]
    assert [t.id for t in first.tasks] != [t.id for t in other.tasks]


def test_a_loader_step_depends_on_its_upstreams_not_on_the_step_before_it() -> None:
    """An optional loader that fails or is skipped must not hold back the
    independent loader listed after it: a task is promoted only when every
    dependency succeeded, so an edge to the previous step left the later one
    without a start time, an attempt or a performance record."""
    region = _loader("region", [])
    optional = _loader("a_optional", ["region"])
    later = _loader("b_later", ["region"])
    last = _loader("c_last", ["b_later", "region"])

    plan = build_apply_dag(
        run_id=RunId(uuid4()),
        loader_classes=[region, optional, later, last],
        indicator_slugs=[],
    )

    by_ref = {task.node_ref: task for task in plan.tasks}
    region_id = by_ref["derived.region.derive"].id
    later_id = by_ref["derived.b_later.derive"].id
    assert by_ref["derived.region.derive"].depends_on_task_ids == []
    assert by_ref["derived.a_optional.derive"].depends_on_task_ids == [region_id]
    assert by_ref["derived.b_later.derive"].depends_on_task_ids == [region_id]
    assert set(by_ref["derived.c_last.derive"].depends_on_task_ids) == {
        later_id,
        region_id,
    }
