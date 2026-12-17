"""A relaunched executor adopts completed indicator outputs from durable progress."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.orchestration import Orchestrator
from ghsci.storage.ids import TaskId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.progress import WorkflowProgressBackend
from tests._support.backends import CONTRACT_BACKENDS, open_backend, open_project
from tests._support.grid import LATTICE, write_layer
from tests._support.workflow_plane import open_running_phase
from tests.contract.test_layer_transport_contract import _seed
from tests.integration.test_ephemeral_sample_grain import _seed as _seed_intermediate

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("backend_kind", CONTRACT_BACKENDS)
@pytest.mark.parametrize("case", ["grid", "intermediate", "lost"])
def test_indicator_resume_adopts_a_completed_result_without_a_new_attempt(
    backend_kind: str,
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A grid result whose file is lost since (``lost``) is computed again, still
    without a new attempt of its task."""
    intermediate = case == "intermediate"
    monkeypatch.delenv("GHSCI_PERSIST_SAMPLE_GRAIN", raising=False)
    monkeypatch.setattr(
        indicator_registry, "_kernels", dict(indicator_registry._kernels)
    )
    with open_backend(backend_kind, tmp_path / "backend") as backend:
        project, project_id, snapshot_id = open_project(backend)
        if intermediate:
            _seed_intermediate(project)
            producer, consumer = "eph_sp_metric", "eph_grid_mean"
            siblings: list[str] = []
        else:
            _seed(project)
            producer, consumer = "grid_area_sqkm", "population_per_sqkm"
            # The density divides the cell's population too, computed fresh on resume.
            siblings = ["grid_population"]
        cells = project.feature.list_current_features(feature_type_slug="grid_cell")
        project.grid_layers.record_grid(LATTICE)
        people = dict.fromkeys((cell.id for cell in cells), 500.0)
        write_layer(project, "population_total", people)
        project.indicator_catalog.sync(indicator_registry.to_manifest())
        path = tmp_path / "control.sqlite"
        plane = SqliteControlPlane(path)
        try:
            phase = open_running_phase(plane, project_id, "indicator_computation")

            def progress(control: SqliteControlPlane) -> WorkflowProgressBackend:
                return WorkflowProgressBackend(
                    workflows=control.workflow,
                    phase=phase,
                    project_id=str(project_id),
                    config_snapshot_id=str(snapshot_id),
                    code_version="test",
                )

            def executor(
                port: WorkflowProgressBackend, *, resumed: bool
            ) -> Orchestrator:
                return Orchestrator(
                    global_backend=port,
                    project_backend=project,
                    project_id=project_id,
                    config_snapshot_id=snapshot_id,
                    scratch_dir=tmp_path / "scratch",
                    code_version="test",
                    loader_classes=[],
                    indicator_slugs=[producer, *siblings, consumer],
                    sources={},
                    completed_task_keys={producer} if resumed else set(),
                )

            port = progress(plane)
            executor(port, resumed=False).prepare()
            task = next(
                t for t in plane.workflow.list_tasks(phase.id) if t.task_key == producer
            )
            task_id = TaskId(UUID(task.id))
            port.task.transition_ready([task_id])
            port.task.mark_task_running(task_id, started_at=datetime.now(UTC))
            result = IndicatorWorker(
                project_backend=project,
                project_id=project_id,
                config_snapshot_id=snapshot_id,
                registry=indicator_registry,
                scratch_dir=tmp_path / "first-attempt",
                code_version="test",
            ).run_indicator(producer, task_id=task_id)
            if intermediate:
                assert project.indicator_result.list_results(result.id) == []
            port.task.complete_task(
                task_id,
                status="succeeded",
                completed_at=datetime.now(UTC),
                indicator_result_set_id=result.id,
            )
        finally:
            plane.close()

        layers = project.grid_layers
        if case == "lost":
            lost = f"{result.grid_layer_digest}.tif"
            (file,) = (tmp_path / "backend").rglob(lost)
            file.unlink()

        # A fresh control-plane connection has no completion-call arguments
        # or in-memory task state to rescue a broken read projection.
        reopened = SqliteControlPlane(path)
        try:
            run = executor(progress(reopened), resumed=True).run()
            assert run.status == "succeeded"
            tasks = {t.task_key: t for t in reopened.workflow.list_tasks(phase.id)}
            adopted = tasks[producer]
            assert adopted.status == "succeeded"
            assert adopted.current_attempt_number == 1
            assert adopted.canonical_output_reference == str(result.id)
            if case != "lost":
                assert project.indicator_result.get_result_set(result.id) == result
            computed = tasks[consumer]
            assert computed.status == "succeeded"
            assert computed.current_attempt_number == 1
            reference = (
                progress(reopened)
                .task.get(TaskId(UUID(computed.id)))
                .indicator_result_set_id
            )
            assert reference is not None
            values = layers.result_values(
                project.indicator_result.get_result_set(reference)
            )
            assert len(values) == len(cells)
            if intermediate:
                assert sorted(values.values()) == pytest.approx([5.4, 15.6])
                assert project.indicator_result.list_results(result.id) == []
        finally:
            reopened.close()
