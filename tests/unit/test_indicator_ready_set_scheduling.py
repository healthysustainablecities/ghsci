"""Tier 2 — the ready-set scheduler must drain the whole indicator graph.

The scheduling loop resolves some slugs without dispatching them: a slug the
previous attempt already completed (``completed_task_keys``, the relaunch
path) and a slug blocked by a failed upstream are both settled inline. When a
whole generation resolves that way, nothing is in flight and the ready deque
is empty — a state the loop must not mistake for "the graph is finished",
because the sorter has just released that generation's dependents.

Getting this wrong is silent: the dependents are never scheduled, their task
rows never reach a terminal status, and the run still aggregates to
``succeeded``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration.dag import ApplyDagPlan
from ghsci.orchestration.orchestrator import Orchestrator
from ghsci.storage.ids import IndicatorResultSetId, RunId, TaskId
from ghsci.storage.interfaces.task import TaskRow, TaskWrite

pytestmark = pytest.mark.unit

RUN = RunId(uuid4())


def _task(node_ref: str, *, depends_on: list[TaskId] | None = None) -> TaskWrite:
    return TaskWrite(
        id=TaskId(uuid4()),
        run_id=RUN,
        kind="indicator_compute",
        node_ref=node_ref,
        depends_on_task_ids=depends_on or [],
    )


def _plan(tasks: list[TaskWrite]) -> ApplyDagPlan:
    return ApplyDagPlan(
        tasks=tasks,
        loader_classes=[],
        indicator_slugs=[t.node_ref for t in tasks],
        indicator_task_ids=[t.id for t in tasks],
        loader_task_ids=[],
    )


class _FakeTaskRepo:
    """Records terminal statuses by node_ref; returns rows the orchestrator
    can publish."""

    def __init__(
        self,
        tasks: list[TaskWrite],
        resumed: dict[TaskId, IndicatorResultSetId] | None = None,
    ) -> None:
        self._by_id = {t.id: t for t in tasks}
        self._resumed = resumed or {}
        self.statuses: dict[str, str] = {}

    def _row(self, tid: TaskId, status: str, **kwargs: Any) -> TaskRow:
        write = self._by_id[tid]
        return TaskRow(
            id=write.id,
            run_id=write.run_id,
            kind=write.kind,
            node_ref=write.node_ref,
            depends_on_task_ids=list(write.depends_on_task_ids),
            status=status,  # type: ignore[arg-type]
            created_at=datetime.now(UTC),
            **kwargs,
        )

    def transition_ready(self, task_ids: list[TaskId]) -> None:
        for tid in task_ids:
            self.statuses[self._by_id[tid].node_ref] = "ready"

    def get(self, tid: TaskId) -> TaskRow:
        if tid in self._resumed:
            return self._row(
                tid,
                "succeeded",
                indicator_result_set_id=self._resumed[tid],
            )
        return self._row(tid, "ready")

    def mark_task_running(self, tid: TaskId, *, started_at: Any) -> TaskRow:
        self.statuses[self._by_id[tid].node_ref] = "running"
        return self._row(tid, "running")

    def complete_task(self, tid: TaskId, *, status: str, **kwargs: Any) -> TaskRow:
        self.statuses[self._by_id[tid].node_ref] = status
        return self._row(tid, status)


class _FakeGlobal:
    def __init__(self, task: _FakeTaskRepo) -> None:
        self.task = task

    def complete_task_with_incident(
        self, tid: TaskId, *, failure: Any, status: str, **kwargs: Any
    ) -> TaskRow:
        return self.task.complete_task(tid, status=status, **kwargs)


class _FakeWorker:
    """Records the slugs actually dispatched; returns a result-set stub."""

    def __init__(self) -> None:
        self.ran: list[str] = []
        self.adopted: list[tuple[Any, dict[str, Any]]] = []

    def adopt_completed_result(self, result: Any, **kwargs: Any) -> None:
        self.adopted.append((result, kwargs))

    def run_indicator(self, slug: str, **kwargs: Any) -> Any:
        self.ran.append(slug)
        return type("_ResultSet", (), {"id": IndicatorResultSetId(uuid4())})()


class _FakeIndicatorResultRepo:
    def __init__(
        self,
        resumed: dict[TaskId, IndicatorResultSetId],
        tasks: list[TaskWrite],
    ) -> None:
        slug_by_task = {task.id: task.node_ref for task in tasks}
        self._slug_by_result = {
            result_set_id: slug_by_task[task_id]
            for task_id, result_set_id in resumed.items()
        }

    def get_result_set(self, result_set_id: IndicatorResultSetId) -> Any:
        return type(
            "_ResultSet",
            (),
            {
                "id": result_set_id,
                "status": "succeeded",
                "indicator_slug": self._slug_by_result[result_set_id],
                "scenario_id": None,
                "network_mode": None,
            },
        )()


class _FakeProject:
    def __init__(
        self, resumed: dict[TaskId, IndicatorResultSetId], tasks: list[TaskWrite]
    ) -> None:
        self.indicator_result = _FakeIndicatorResultRepo(resumed, tasks)
        self.grid_layers = SimpleNamespace(readable=list, holds=lambda _: True)


def _orchestrator(plan: ApplyDagPlan, **kwargs: Any) -> tuple[Orchestrator, Any]:
    completed = set(kwargs.get("completed_task_keys", ()))
    resumed = {
        task.id: IndicatorResultSetId(uuid4())
        for task in plan.tasks
        if task.node_ref in completed
    }
    repo = _FakeTaskRepo(list(plan.tasks), resumed)
    orch = Orchestrator(
        global_backend=_FakeGlobal(repo),  # type: ignore[arg-type]
        project_backend=_FakeProject(resumed, list(plan.tasks)),  # type: ignore[arg-type]
        project_id=uuid4(),  # type: ignore[arg-type]
        config_snapshot_id=uuid4(),  # type: ignore[arg-type]
        scratch_dir=Path("/nonexistent-scratch"),
        code_version="test",
        loader_classes=[],
        indicator_slugs=list(plan.indicator_slugs),
        sources={},
        **kwargs,
    )
    return orch, repo


def test_a_fully_resumed_generation_still_releases_its_dependents() -> None:
    """Relaunch where the producer already succeeded.

    The producer resolves inline (no dispatch), leaving nothing in flight —
    the consumer must still be scheduled.
    """
    producer = _task("sp_distance_x_m")
    consumer = _task("sp_access_x_score", depends_on=[producer.id])
    plan = _plan([producer, consumer])
    orch, repo = _orchestrator(plan, completed_task_keys={"sp_distance_x_m"})
    worker = _FakeWorker()

    succeeded, any_failed, cancelled = orch._dispatch_indicators(RUN, plan, worker)

    assert worker.ran == ["sp_access_x_score"]
    [(adopted, context)] = worker.adopted
    assert adopted.id == succeeded["sp_distance_x_m"]
    assert context["task_id"] == producer.id
    assert context["upstream_result_sets"] == {}
    assert context["unavailable_upstreams"] == set()
    assert repo.statuses["sp_access_x_score"] == "succeeded"
    assert (len(succeeded), any_failed, cancelled) == (2, False, False)


def test_a_generation_skipped_by_a_failed_upstream_still_releases_its_dependents() -> (
    None
):
    """Three levels: a fails, b skips inline, c must still reach a terminal
    status rather than being stranded ``pending``."""
    a = _task("a")
    b = _task("b", depends_on=[a.id])
    c = _task("c", depends_on=[b.id])
    plan = _plan([a, b, c])
    orch, repo = _orchestrator(plan)

    class _FailingWorker(_FakeWorker):
        def run_indicator(self, slug: str, **kwargs: Any) -> Any:
            self.ran.append(slug)
            raise RuntimeError("boom")

    succeeded, any_failed, cancelled = orch._dispatch_indicators(
        RUN, plan, _FailingWorker()
    )

    assert repo.statuses == {"a": "failed", "b": "skipped", "c": "skipped"}
    assert (len(succeeded), any_failed, cancelled) == (0, True, False)


def test_an_indicator_that_failed_before_the_restart_is_not_tried_again() -> None:
    """Its dependents are skipped, as when it failed; the others still run."""
    failed = _task("a")
    dependent = _task("b", depends_on=[failed.id])
    plan = _plan([failed, dependent, _task("c")])
    orch, repo = _orchestrator(plan, failed_indicators={"a": "a bug"})
    worker = _FakeWorker()

    succeeded, any_failed, cancelled = orch._dispatch_indicators(RUN, plan, worker)

    assert worker.ran == ["c"]
    assert repo.statuses == {"b": "skipped", "c": "succeeded"}
    assert (set(succeeded), any_failed, cancelled) == ({"c"}, True, False)
    assert orch._failure_summary() == "a: a bug"
