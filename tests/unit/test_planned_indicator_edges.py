"""Tier 2 — the indicator graph comes from the plan, not the live registry.

ADR 0003 D5. The scheduler used to answer "what depends on what" by calling
``result_dependency_slugs(slug)`` — a lookup against the registry as it is
*right now* — while ``depends_on_task_ids``, written at plan time and
persisted, was never read back.

That is invisible until the registry changes underneath a run, at which point
the run schedules against a graph it was not planned with. These tests pin the
source of truth by constructing a plan whose edges deliberately disagree with
any registry.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from ghsci.orchestration.dag import ApplyDagPlan
from ghsci.orchestration.orchestrator import Orchestrator
from ghsci.storage.ids import RunId, TaskId
from ghsci.storage.interfaces.task import TaskWrite

pytestmark = pytest.mark.unit

RUN = RunId(uuid4())


def _task(
    kind: str, node_ref: str, *, depends_on: list[TaskId] | None = None
) -> TaskWrite:
    return TaskWrite(
        id=TaskId(uuid4()),
        run_id=RUN,
        kind=kind,  # type: ignore[arg-type]
        node_ref=node_ref,
        depends_on_task_ids=depends_on or [],
    )


def _plan(tasks: list[TaskWrite]) -> ApplyDagPlan:
    return ApplyDagPlan(
        tasks=tasks,
        loader_classes=[],
        indicator_slugs=[t.node_ref for t in tasks if t.kind == "indicator_compute"],
        indicator_task_ids=[t.id for t in tasks if t.kind == "indicator_compute"],
        loader_task_ids=[t.id for t in tasks if t.kind == "loader_step"],
    )


def test_edges_come_from_the_planned_task_dependencies() -> None:
    producer = _task("indicator_compute", "sp_distance_x_m")
    consumer = _task("indicator_compute", "sp_access_x_score", depends_on=[producer.id])

    edges = Orchestrator._planned_indicator_edges(_plan([producer, consumer]))

    assert edges == {
        "sp_distance_x_m": [],
        "sp_access_x_score": ["sp_distance_x_m"],
    }


def test_loader_dependencies_are_not_returned() -> None:
    """Every indicator depends on the whole loader chain.

    Those edges are real, but the loader phase has finished by the time the
    indicator sorter runs — feeding them in would name nodes the sorter does
    not contain.
    """
    loader = _task("loader_step", "region")
    indicator = _task(
        "indicator_compute", "population_per_sqkm", depends_on=[loader.id]
    )

    edges = Orchestrator._planned_indicator_edges(_plan([loader, indicator]))

    assert edges == {"population_per_sqkm": []}
    assert "region" not in edges


def test_an_edge_the_registry_would_not_produce_is_still_honoured() -> None:
    """The plan wins.

    Two slugs with no registry relationship at all: a registry lookup would
    return no edge between them, so an ordering constraint appearing here can
    only have come from the persisted plan.
    """
    first = _task("indicator_compute", "unrelated_a")
    second = _task("indicator_compute", "unrelated_b", depends_on=[first.id])

    edges = Orchestrator._planned_indicator_edges(_plan([first, second]))

    assert edges["unrelated_b"] == ["unrelated_a"]


def test_a_dependency_outside_the_run_is_dropped() -> None:
    """A slug not scheduled in this run cannot gate one that is.

    Otherwise the sorter would wait on a node that never becomes terminal, and
    the phase would hang rather than fail.
    """
    stranger = TaskId(uuid4())
    indicator = _task("indicator_compute", "solo", depends_on=[stranger])

    assert Orchestrator._planned_indicator_edges(_plan([indicator])) == {"solo": []}


def test_dependencies_are_ordered_for_a_stable_graph() -> None:
    """Same plan, same iteration order — so a scheduling bug reproduces."""
    a = _task("indicator_compute", "a")
    b = _task("indicator_compute", "b")
    consumer = _task("indicator_compute", "c", depends_on=[b.id, a.id])

    edges = Orchestrator._planned_indicator_edges(_plan([a, b, consumer]))

    assert edges["c"] == ["a", "b"]


def test_an_empty_indicator_phase_yields_an_empty_graph() -> None:
    assert (
        Orchestrator._planned_indicator_edges(_plan([_task("loader_step", "r")])) == {}
    )
