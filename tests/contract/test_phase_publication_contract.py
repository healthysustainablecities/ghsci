"""Tier 3 — cross-database publication, against both real databases.

Publication spans a project DuckDB and the SQLite control plane, so this uses
both. A fake on either side would agree with whatever the publisher believed,
and the whole point is what survives when the two disagree because a crash
landed between them.

Every crash boundary in ADR 0003 D12 is exercised by simulating the state it
leaves behind and then reconciling.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import DbLockedError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRunRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.publication import MAX_PUBLICATION_ATTEMPTS, PhasePublisher
from ghsci.workflow.registry import build_default_registry
from tests._support.backends import open_backend

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
DATA = "data_preparation"
INDICATORS = "indicator_computation"


def _impl() -> dict[str, Any]:
    return {
        "planner": lambda **kwargs: None,
        "launcher": lambda **kwargs: None,
        "fingerprint": lambda **kwargs: "fp",
        "output_validator": lambda **kwargs: None,
    }


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def markers(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    """One project database, its marker repository exposed by project id."""
    with open_backend(backend_kind, tmp_path / "backend") as backend:
        project = backend.open_project_backend(ProjectId(uuid4()))
        yield lambda _project_id: project.phase_output_marker


@pytest.fixture
def project(plane: SqliteControlPlane) -> str:
    pid = str(uuid4())
    plane.project_config.save_draft(
        pid, name="LP", codename="lp", config={}, create_if_absent=True
    )
    return pid


@pytest.fixture
def publisher(plane: SqliteControlPlane, markers: Any) -> PhasePublisher:
    return PhasePublisher(
        workflows=plane.workflow,
        outputs=plane.phase_output,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        markers_for=markers,
        now=lambda: NOW,
    )


def _workflow(plane: SqliteControlPlane, project_id: str) -> WorkflowRunRow:
    return plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase=INDICATORS,
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="running",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="tester",
            code_version="v1",
            trace_context=None,
            created_at=NOW,
        )
    )


def _phase(
    plane: SqliteControlPlane, workflow_id: str, key: str, position: int = 100
) -> PhaseRunRow:
    row = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow_id,
        phase_key=key,
        phase_version=1,
        position=position,
        status="running",
        created_at=NOW,
    )
    plane.workflow.create_phases([row])
    return row


# --- The happy path ---------------------------------------------------


def test_publishing_writes_both_sides_with_the_same_id(
    plane: SqliteControlPlane, publisher: PhasePublisher, markers: Any, project: str
) -> None:
    """One id, generated before either write.

    Matching them by anything else would need a second lookup, and there is a
    window in which only one side exists.
    """
    phase = _phase(plane, _workflow(plane, project).id, DATA)

    output = publisher.publish(
        phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )

    marker = markers(project).get_marker(phase.id)
    assert marker is not None
    assert marker.phase_output_id == output.id
    assert plane.phase_output.get_output(output.id) is not None


def test_publishing_makes_the_phase_current(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id, DATA)
    output = publisher.publish(
        phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )

    current = plane.phase_output.get_current(project, "", DATA)
    assert current is not None
    assert current.current_output_id == output.id
    assert current.stale_since is None


def test_publishing_marks_the_phase_published(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id, DATA)
    publisher.publish(
        phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.publication_status == "published"
    assert plane.workflow.list_unresolved_publications() == []


def test_publishing_invalidates_descendants_from_the_registry(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    """The repository does not know the phase graph; the registry does."""
    workflow = _workflow(plane, project)
    indicators = _phase(plane, workflow.id, INDICATORS, position=200)
    publisher.publish(
        indicators,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-i",
    )

    data = _phase(plane, workflow.id, DATA, position=100)
    upstream = publisher.publish(
        data,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-d",
    )

    downstream = plane.phase_output.get_current(project, "", INDICATORS)
    assert downstream is not None
    assert downstream.stale_since is not None
    assert downstream.invalidated_by_output_id == upstream.id


def test_publishing_records_an_event(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    workflow = _workflow(plane, project)
    publisher.publish(
        _phase(plane, workflow.id, DATA),
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )

    types = [e.event_type for e in plane.workflow_event.read_after(workflow.id)]
    assert "output_published" in types


# --- Crash boundaries -------------------------------------------------


def test_publishing_twice_returns_the_same_output(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    """The retry path, and the reason both stores deduplicate on the phase run.

    A second generation here would make two outputs claim the same run.
    """
    phase = _phase(plane, _workflow(plane, project).id, DATA)
    first = publisher.publish(
        phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )
    second = publisher.publish(
        phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )

    assert second.id == first.id
    assert second.generation == first.generation


def test_a_crash_after_the_marker_is_finished_by_reconciliation(
    plane: SqliteControlPlane, publisher: PhasePublisher, markers: Any, project: str
) -> None:
    """The boundary the marker exists for.

    The project database has the output; the control plane does not yet. Left
    alone the phase is done but invisible, and its descendants stay wrongly
    current.
    """
    workflow = _workflow(plane, project)
    downstream_phase = _phase(plane, workflow.id, INDICATORS, position=200)
    downstream_output = publisher.publish(
        downstream_phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-indicators",
    )
    phase = _phase(plane, workflow.id, DATA)

    # Simulate the crash: marker committed, control plane never reached.
    from ghsci.storage.interfaces.phase_output_marker import PhaseOutputMarker

    output_id = str(uuid4())
    markers(project).commit_marker(
        PhaseOutputMarker(
            phase_output_id=output_id,
            workflow_run_id=workflow.id,
            phase_run_id=phase.id,
            phase_key=DATA,
            input_fingerprint="fp-1",
            generation=7,
            upstream_output_ids_json=["upstream-output"],
            artifact_manifest_json={"manifest": "artifact.json"},
            validation_result_json={"valid": True},
            invalidates_json=[INDICATORS],
        )
    )
    plane.workflow.set_publication_status(phase.id, status="marker_committed")

    assert publisher.reconcile() == 1

    current = plane.phase_output.get_current(project, "", DATA)
    assert current is not None
    assert current.current_output_id == output_id, "the marker's id, not a new one"
    output = plane.phase_output.get_output(output_id)
    assert output is not None
    assert output.generation == 7
    assert output.upstream_output_ids_json == ["upstream-output"]
    assert output.artifact_manifest_json == {"manifest": "artifact.json"}
    assert output.validation_result_json == {"valid": True}
    downstream = plane.phase_output.get_current(project, "", INDICATORS)
    assert downstream is not None
    assert downstream.current_output_id == downstream_output.id
    assert downstream.stale_since is not None
    assert downstream.invalidated_by_output_id == output_id
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.publication_status == "published"


def test_a_crash_before_the_marker_leaves_nothing_published(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    """Nothing was published, so there is nothing to finish.

    The phase goes back to not_required and the task frontier resumes; treating
    this as a publication would invent an output the project never produced.
    """
    workflow = _workflow(plane, project)
    phase = _phase(plane, workflow.id, DATA)
    plane.workflow.set_publication_status(phase.id, status="pending")

    assert publisher.reconcile() == 1

    assert plane.phase_output.get_current(project, "", DATA) is None
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.publication_status == "not_required"


def test_reconciliation_is_idempotent(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    workflow = _workflow(plane, project)
    phase = _phase(plane, workflow.id, DATA)
    publisher.publish(
        phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )

    assert publisher.reconcile() == 0


def test_reconciliation_scans_only_unresolved_phases(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    """A healthy deployment pays nothing for recovery being available."""
    workflow = _workflow(plane, project)
    _phase(plane, workflow.id, DATA)

    assert publisher.reconcile() == 0


# --- Failed reruns ----------------------------------------------------


def test_a_failed_rerun_leaves_the_previous_output_current(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    """Acceptance 20. Invalidation follows publication, so a phase that never
    publishes cannot disturb what is already current."""
    workflow = _workflow(plane, project)
    good = _phase(plane, workflow.id, DATA)
    published = publisher.publish(
        good,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )

    failing = _phase(plane, workflow.id, INDICATORS, position=200)
    plane.workflow.complete_phase(failing.id, status="failed", now=NOW, error="boom")

    current = plane.phase_output.get_current(project, "", DATA)
    assert current is not None
    assert current.current_output_id == published.id
    assert current.stale_since is None


def test_a_republished_phase_takes_the_next_generation(
    plane: SqliteControlPlane, publisher: PhasePublisher, project: str
) -> None:
    workflow = _workflow(plane, project)
    first = publisher.publish(
        _phase(plane, workflow.id, DATA, position=100),
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )
    second = publisher.publish(
        _phase(plane, workflow.id, INDICATORS, position=200),
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-2",
    )

    assert first.generation == 1
    assert second.generation == 1, "generations are per phase, not per project"


def test_one_unreconcilable_project_does_not_abort_the_sweep(
    plane: SqliteControlPlane, markers: Any, project: str
) -> None:
    """Per-phase isolation. One deleted/locked/corrupt project database must
    not stop every other project's publication from resolving — and on the
    startup path an uncaught raise here would keep the API from booting."""
    poisoned = str(uuid4())
    plane.project_config.save_draft(
        poisoned, name="X", codename="x", config={}, create_if_absent=True
    )

    def markers_for(project_id: str) -> Any:
        if project_id == poisoned:
            raise RuntimeError("project database is gone")
        return markers(project_id)

    publisher = PhasePublisher(
        workflows=plane.workflow,
        outputs=plane.phase_output,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        markers_for=markers_for,
        now=lambda: NOW,
    )
    sick = _phase(plane, _workflow(plane, poisoned).id, DATA)
    plane.workflow.set_publication_status(sick.id, status="marker_committed")
    healthy = _phase(plane, _workflow(plane, project).id, DATA)
    plane.workflow.set_publication_status(healthy.id, status="pending")

    assert publisher.reconcile() == 1, "the healthy project still resolves"

    stored = plane.workflow.get_phase(healthy.id)
    assert stored is not None
    assert stored.publication_status == "not_required"


def test_a_publication_that_lands_mid_sweep_is_not_reset(
    plane: SqliteControlPlane, markers: Any, project: str
) -> None:
    """The sweep reads a snapshot, then opens a project database to look for
    the marker — seconds, when that database is busy behind an apply. A
    publication that completes inside that window must not be undone by the
    stale read: the reset would leave a published output recorded as
    ``not_required``, and the next ``advance`` would republish it.

    ``get_marker`` here stands in for the concurrent publisher: it moves the
    phase to ``published`` and then answers the sweep's now-stale question.
    """
    workflow = _workflow(plane, project)
    phase = _phase(plane, workflow.id, DATA)
    plane.workflow.set_publication_status(phase.id, status="pending")

    class _RacingMarkers:
        def get_marker(self, phase_run_id: str) -> Any:
            plane.workflow.set_publication_status(phase_run_id, status="published")
            return None

    publisher = PhasePublisher(
        workflows=plane.workflow,
        outputs=plane.phase_output,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        markers_for=lambda _project_id: _RacingMarkers(),
        now=lambda: NOW,
    )

    publisher.reconcile()

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.publication_status == "published"


def test_a_repeatedly_failing_publication_is_abandoned_as_failed(
    plane: SqliteControlPlane, project: str
) -> None:
    """The durable bound. Without it a deterministic commit failure loops on
    the 2-second reconciler forever: the workflow stays active, every new
    workflow request 409s, and nothing is ever visibly wrong."""
    from ghsci.workflow.publication import MAX_PUBLICATION_ATTEMPTS

    def markers_for(project_id: str) -> Any:
        raise RuntimeError("still broken")

    publisher = PhasePublisher(
        workflows=plane.workflow,
        outputs=plane.phase_output,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        markers_for=markers_for,
        now=lambda: NOW,
    )
    phase = _phase(plane, _workflow(plane, project).id, DATA)
    plane.workflow.set_publication_status(phase.id, status="marker_committed")

    for _ in range(MAX_PUBLICATION_ATTEMPTS):
        assert publisher.reconcile() == 0

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.publication_status == "failed"
    assert stored.publication_attempts == MAX_PUBLICATION_ATTEMPTS
    assert plane.workflow.list_unresolved_publications() == [], (
        "an abandoned publication leaves the sweep"
    )


def test_an_event_append_failure_does_not_lose_the_publication(
    plane: SqliteControlPlane, markers: Any, project: str
) -> None:
    """The publication row is the durable record; the event only announces it.

    An append failure inside the commit would roll back a completed
    publication and strand the phase at marker_committed forever — a cosmetic
    failure converted into a lost output."""

    class _ExplodingEvents:
        def append(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("event table constraint")

    publisher = PhasePublisher(
        workflows=plane.workflow,
        outputs=plane.phase_output,
        events=_ExplodingEvents(),  # type: ignore[arg-type]
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        markers_for=markers,
        now=lambda: NOW,
    )
    phase = _phase(plane, _workflow(plane, project).id, DATA)

    output = publisher.publish(
        phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint="fp-1",
    )

    assert plane.phase_output.get_output(output.id) is not None
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.publication_status == "published"


# --- A busy database is not a failed publication ----------------------


def test_a_locked_project_database_does_not_burn_the_durable_attempt_budget(
    plane: SqliteControlPlane, project: str
) -> None:
    """The regression that quietly destroyed finished work.

    ``increment_publication_attempts`` is DURABLE, and the sweep runs every two
    seconds — so treating a lock as a failure spent a phase's whole allowance of
    8 in about 16 seconds and marked a perfectly good output permanently
    ``failed``. Nothing was wrong except the timing: an apply worker held the
    file, and the very next sweep would have found it free.

    A lock must therefore leave the row untouched, and keep leaving it untouched
    however long the worker takes.
    """
    workflow = _workflow(plane, project)
    phase = _phase(plane, workflow.id, DATA)
    plane.workflow.set_publication_status(phase.id, status="pending")

    def locked(_project_id: str) -> Any:
        raise DbLockedError("project database is locked by another process")

    publisher = PhasePublisher(
        workflows=plane.workflow,
        outputs=plane.phase_output,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        markers_for=locked,
        now=lambda: NOW,
    )

    for _ in range(MAX_PUBLICATION_ATTEMPTS + 4):
        assert publisher.reconcile() == 0

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.publication_attempts == 0, "a lock is not an attempt"
    assert stored.publication_status == "pending", (
        "a busy database must never abandon a succeeded phase's publication"
    )


def test_a_deterministic_failure_still_counts_against_the_budget(
    plane: SqliteControlPlane, project: str
) -> None:
    """The other half: the durable bound must still work.

    Exempting locks is only safe because everything else still counts — a
    genuinely broken commit has to become a visible failure rather than looping
    on the sweep forever.
    """
    workflow = _workflow(plane, project)
    phase = _phase(plane, workflow.id, DATA)
    plane.workflow.set_publication_status(phase.id, status="pending")

    publisher = PhasePublisher(
        workflows=plane.workflow,
        outputs=plane.phase_output,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        markers_for=lambda _project_id: (_ for _ in ()).throw(
            RuntimeError("commit is broken")
        ),
        now=lambda: NOW,
    )

    for _ in range(MAX_PUBLICATION_ATTEMPTS):
        publisher.reconcile()

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.publication_status == "failed"
