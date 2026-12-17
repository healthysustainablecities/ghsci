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
