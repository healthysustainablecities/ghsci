"""Cross-database phase publication.

The control plane and a project's analytical database cannot share a
transaction, so publishing a phase output is two commits with a recoverable gap
between them (ADR 0003 D12):

    1. commit a marker in the project database;
    2. commit phase_outputs + project_phase_state + invalidation in one
       control-plane transaction.

The ordering is fixed and asymmetric. The project database holds the canonical
analytical state, so a control-plane row claiming an output the project never
produced would be a lie the reconciler cannot detect, while a marker with no
control-plane row is merely unfinished work it can. Marker first, always.

``publication_status`` on the phase run is the breadcrumb that makes the gap
navigable: ``pending`` (about to write the marker), ``marker_committed`` (the
project database has it, the control plane does not yet), ``published`` (done).
:meth:`PhasePublisher.reconcile` is what turns a crash in the middle back into
one of those states.

This is the outbox + reconciliation pattern ``02_DATABASE_ARCHITECTURE.md``
already commits to, not two-phase commit. There is no coordinator, only a
durable breadcrumb and something that reads it later.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any, NamedTuple

from ghsci.storage.errors import ProjectDbUnavailableError
from ghsci.storage.ids import new_row_id
from ghsci.storage.interfaces.phase_output_marker import (
    PhaseOutputMarker,
    PhaseOutputMarkerRepository,
)
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRepository,
    PhaseOutputRow,
    PhaseRunRow,
    ProjectPhaseStateRow,
    WorkflowRepository,
    WorkflowRunRow,
)
from ghsci.workflow.registry import PhaseRegistry

_log = logging.getLogger("ghsci.workflow.publication")

# project_id -> the marker repository for that project's database.
MarkerRepositoryFor = Callable[[str], PhaseOutputMarkerRepository]

# Reconcile retries per marker_committed publication before it is abandoned as
# failed. At the 2s sweep cadence this gives a transient outage (a project
# database briefly locked by a finishing worker) ~16s to heal, while a
# deterministic failure becomes a visible failed workflow instead of a silent
# forever-loop.
MAX_PUBLICATION_ATTEMPTS = 8


def validate_required_tasks(
    workflows: WorkflowRepository, phase: PhaseRunRow, *, allow_empty: bool = False
) -> dict[str, Any]:
    """Minimum publication gate shared by the implemented phases (ADR D6).

    The legacy executor can report ``partial_success`` for failed indicators.
    Publication derives success from the durable task rows rather than
    trusting that aggregate status: every *required* task must have
    succeeded, and failed optional tasks are the phase's warnings, not vetoes.
    ``allow_empty`` admits a phase asked to do nothing (a project with no
    reports configured).
    """

    tasks = workflows.list_tasks(phase.id)
    incomplete = [
        task.task_key for task in tasks if task.required and task.status != "succeeded"
    ]
    if incomplete:
        raise RuntimeError(
            "required tasks did not succeed: " + ", ".join(sorted(incomplete))
        )
    if not tasks and not allow_empty:
        raise RuntimeError("phase produced no task execution record")
    return {
        "required_tasks": sum(1 for task in tasks if task.required),
        "succeeded_tasks": sum(1 for task in tasks if task.status == "succeeded"),
    }


class PhasePublisher:
    """Publishes phase outputs across the two databases, recoverably."""

    def __init__(
        self,
        *,
        workflows: WorkflowRepository,
        outputs: PhaseOutputRepository,
        registry: PhaseRegistry,
        markers_for: MarkerRepositoryFor,
        unit_of_work: Callable[[], Any] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._workflows = workflows
        self._outputs = outputs
        self._registry = registry
        self._markers_for = markers_for
        self._unit_of_work = unit_of_work
        self._now = now

    def publish(
        self,
        phase: PhaseRunRow,
        *,
        project_id: str,
        scenario_id: str | None,
        scenario_key: str,
        input_fingerprint: str,
        upstream_output_ids: list[str] | None = None,
        semantic_fingerprint: str | None = None,
        artifact_manifest: dict[str, Any] | None = None,
        validation_result: dict[str, Any] | None = None,
        invalidates: list[str] | None = None,
    ) -> PhaseOutputRow:
        """Publish ``phase``'s output. Idempotent at both commits.

        The output id is generated **before** either write so the same value
        lands on both sides and the reconciler can match them without a second
        lookup. Both stores deduplicate on the phase run, so a retry after a
        crash at any point returns the original rather than minting a second
        generation.
        """

        generation = self._outputs.next_generation(
            project_id, scenario_key, phase.phase_key
        )
        output_id = str(new_row_id())

        self._workflows.set_publication_status(phase.id, status="pending")

        marker = self._markers_for(project_id).commit_marker(
            PhaseOutputMarker(
                phase_output_id=output_id,
                workflow_run_id=phase.workflow_run_id,
                phase_run_id=phase.id,
                phase_key=phase.phase_key,
                input_fingerprint=input_fingerprint,
                scenario_id=scenario_id,
                scenario_key=scenario_key,
                generation=generation,
                semantic_fingerprint=semantic_fingerprint,
                upstream_output_ids_json=upstream_output_ids or [],
                artifact_manifest_json=artifact_manifest or {},
                validation_result_json=validation_result,
                invalidates_json=(
                    invalidates
                    if invalidates is not None
                    else list(self._registry.descendants(phase.phase_key))
                ),
            )
        )
        self._workflows.set_publication_status(phase.id, status="marker_committed")

        # The marker is authoritative for the id: on a retry it returns the one
        # already stored, and using the freshly generated value instead would
        # write a control-plane row that no marker points at.
        return self._commit_control_plane(
            phase,
            marker=marker,
            project_id=project_id,
        )

    def reconcile(self) -> int:
        """Finish or abandon publications a crash left mid-flight.

        Returns how many phases were resolved. Scans only phases whose
        publication_status says they are unresolved, so a healthy deployment
        pays nothing for this.

        Each phase is isolated: one project whose database is locked, deleted
        or corrupt must not abort the sweep for every other project — and on
        the startup path an uncaught raise here would keep the whole API from
        booting. A phase that keeps failing is retried up to
        ``MAX_PUBLICATION_ATTEMPTS`` (durable — this runs every 2 seconds and
        restarts must not reset the count) and then abandoned as
        ``failed``, which the engine reports as a failed workflow instead of
        an invisible forever-loop.
        """

        resolved = 0
        for phase in self._workflows.list_unresolved_publications():
            try:
                workflow = self._workflows.get_workflow(phase.workflow_run_id)
                project_id = workflow.project_id if workflow is not None else None
                if project_id is None:
                    _log.warning(
                        "cannot reconcile publication for phase %s: no project id",
                        phase.id,
                    )
                    continue
                marker = self._markers_for(project_id).get_marker(phase.id)
                if marker is None:
                    # The crash landed before the marker, so nothing was
                    # published. Back to not_required: the task frontier
                    # resumes and the phase publishes normally when it
                    # finishes.
                    #
                    # Compare-and-set on the status this sweep READ. Opening the
                    # project database to look for the marker takes as long as
                    # that database is busy, and a live publication can complete
                    # inside that window — resetting on the stale snapshot would
                    # record a published output as not_required and make the next
                    # advance republish it.
                    self._workflows.set_publication_status(
                        phase.id,
                        status="not_required",
                        expected=phase.publication_status,
                    )
                    resolved += 1
                    continue
                self._commit_control_plane(
                    phase,
                    marker=marker,
                    project_id=project_id,
                )
                resolved += 1
            except ProjectDbUnavailableError as exc:
                # A busy database is not a failed publication, and the attempt
                # counter is DURABLE — so counting this burned a phase's whole
                # allowance in ~16s of sweeps (8 attempts at 2s) and marked a
                # perfectly good output permanently `failed`. Nothing is wrong
                # here except the timing: an apply worker holds the file, and the
                # next sweep finds it free. Log and leave the row alone.
                _log.info(
                    "reconciling publication of phase %s deferred: %s",
                    phase.id,
                    exc,
                    extra={
                        "event": "publication_waiting_for_project_db",
                        "component": "workflow",
                        "retryable": True,
                    },
                )
                continue
            except Exception:
                attempts = self._workflows.increment_publication_attempts(phase.id)
                if attempts >= MAX_PUBLICATION_ATTEMPTS:
                    _log.exception(
                        "abandoning publication of phase %s after %d attempts",
                        phase.id,
                        attempts,
                    )
                    self._workflows.set_publication_status(phase.id, status="failed")
                else:
                    _log.exception(
                        "reconciling publication of phase %s failed (attempt %d of %d)",
                        phase.id,
                        attempts,
                        MAX_PUBLICATION_ATTEMPTS,
                    )
        return resolved

    # --- Internals --------------------------------------------------

    def _commit_control_plane(
        self,
        phase: PhaseRunRow,
        *,
        marker: PhaseOutputMarker,
        project_id: str,
    ) -> PhaseOutputRow:
        """The second commit: output, pointer and invalidation, all at once.

        Every recovery-sensitive value comes from the project marker. Passing
        a second copy from live code would allow the normal and recovery paths
        to disagree about lineage, scenario, validation, or invalidation.
        """

        now = self._now()
        generation = marker.generation or self._outputs.next_generation(
            project_id, marker.scenario_key, phase.phase_key
        )
        scope = (
            self._unit_of_work() if self._unit_of_work is not None else nullcontext()
        )
        with scope:
            output = self._outputs.publish(
                PhaseOutputRow(
                    id=marker.phase_output_id,
                    project_id=project_id,
                    scenario_id=marker.scenario_id,
                    scenario_key=marker.scenario_key,
                    phase_key=phase.phase_key,
                    phase_version=phase.phase_version,
                    generation=generation,
                    phase_run_id=phase.id,
                    input_fingerprint=marker.input_fingerprint,
                    semantic_fingerprint=marker.semantic_fingerprint,
                    upstream_output_ids_json=marker.upstream_output_ids_json,
                    artifact_manifest_json=marker.artifact_manifest_json,
                    validation_result_json=marker.validation_result_json,
                    created_at=now,
                ),
                invalidates=marker.invalidates_json,
                now=now,
            )
            self._workflows.set_publication_status(phase.id, status="published")
        return output


class CurrentPublication(NamedTuple):
    """The publication chain behind a project's current output of one phase:
    the pointer, the output it names, the phase run that produced it, and the
    workflow that ran it (whose ``config_snapshot_id`` pins the settings)."""

    state: ProjectPhaseStateRow
    output: PhaseOutputRow
    phase: PhaseRunRow
    workflow: WorkflowRunRow


def data_reset(state: ProjectPhaseStateRow) -> bool:
    """Whether what this phase published was deleted by a project reset."""
    return state.invalidation_reason == "project_reset"


def current_publication(
    outputs: PhaseOutputRepository,
    workflows: WorkflowRepository,
    project_id: str,
    phase_key: str,
    scenario_key: str = "",
) -> CurrentPublication | None:
    """Walk the publication chain for ``phase_key``; ``None`` when any link is
    missing (never published, or reset away).

    Reads the control plane only — never a project database — and leaves the
    pinned snapshot to the caller, whose read and error policy differ. A stale
    pointer is still returned: ``state.stale_since`` says whether it serves.
    """
    state = outputs.get_current(project_id, scenario_key, phase_key)
    if state is None:
        return None
    output = outputs.get_output(state.current_output_id)
    if output is None:
        return None
    phase = workflows.get_phase(output.phase_run_id)
    if phase is None:
        return None
    workflow = workflows.get_workflow(phase.workflow_run_id)
    if workflow is None:
        return None
    return CurrentPublication(state, output, phase, workflow)


__all__ = [
    "MAX_PUBLICATION_ATTEMPTS",
    "CurrentPublication",
    "MarkerRepositoryFor",
    "PhasePublisher",
    "current_publication",
    "data_reset",
    "validate_required_tasks",
]
