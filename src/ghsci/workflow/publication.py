"""Cross-database phase publication.

The control plane and a project's analytical database cannot share a
transaction, so publishing a phase output is two commits with a recoverable gap
between them (ADR 0003 D12):

    1. commit a marker in the project database;
    2. commit phase_outputs + project_phase_state + invalidation + events in one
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
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.interfaces.phase_output_marker import (
    PhaseOutputMarker,
    PhaseOutputMarkerRepository,
)
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRepository,
    PhaseOutputRow,
    PhaseRunRow,
    WorkflowEventRepository,
    WorkflowRepository,
)
from ghsci.workflow.registry import PhaseRegistry

_log = logging.getLogger("ghsci.workflow.publication")

# project_id -> the marker repository for that project's database.
MarkerRepositoryFor = Callable[[str], PhaseOutputMarkerRepository]


class PhasePublisher:
    """Publishes phase outputs across the two databases, recoverably."""

    def __init__(
        self,
        *,
        workflows: WorkflowRepository,
        outputs: PhaseOutputRepository,
        events: WorkflowEventRepository,
        registry: PhaseRegistry,
        markers_for: MarkerRepositoryFor,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._workflows = workflows
        self._outputs = outputs
        self._events = events
        self._registry = registry
        self._markers_for = markers_for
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
        output_id = str(uuid4())

        self._workflows.set_publication_status(phase.id, status="pending")

        marker = self._markers_for(project_id).commit_marker(
            PhaseOutputMarker(
                phase_output_id=output_id,
                workflow_run_id=phase.workflow_run_id,
                phase_run_id=phase.id,
                phase_key=phase.phase_key,
                input_fingerprint=input_fingerprint,
                semantic_fingerprint=semantic_fingerprint,
                artifact_manifest_json=artifact_manifest or {},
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
            scenario_id=scenario_id,
            scenario_key=scenario_key,
            generation=generation,
            upstream_output_ids=upstream_output_ids or [],
            validation_result=validation_result,
        )

    def reconcile(self, *, project_ids: dict[str, str] | None = None) -> int:
        """Finish or abandon publications a crash left mid-flight.

        ``project_ids`` maps workflow id to project id; the phase row does not
        carry one, and looking it up is the caller's job because only they know
        how workflows relate to projects.

        Returns how many phases were resolved. Scans only phases whose
        publication_status says they are unresolved, so a healthy deployment
        pays nothing for this.
        """

        resolved = 0
        for phase in self._workflows.list_unresolved_publications():
            project_id = (project_ids or {}).get(phase.workflow_run_id)
            if project_id is None:
                _log.warning(
                    "cannot reconcile publication for phase %s: no project id",
                    phase.id,
                )
                continue
            marker = self._markers_for(project_id).get_marker(phase.id)
            if marker is None:
                # The crash landed before the marker, so nothing was published.
                # Back to not_required: the task frontier resumes and the phase
                # publishes normally when it finishes.
                self._workflows.set_publication_status(phase.id, status="not_required")
                resolved += 1
                continue
            self._commit_control_plane(
                phase,
                marker=marker,
                project_id=project_id,
                scenario_id=None,
                scenario_key="",
                generation=self._outputs.next_generation(
                    project_id, "", phase.phase_key
                ),
                upstream_output_ids=[],
                validation_result=None,
            )
            resolved += 1
        return resolved

    # --- Internals --------------------------------------------------

    def _commit_control_plane(
        self,
        phase: PhaseRunRow,
        *,
        marker: PhaseOutputMarker,
        project_id: str,
        scenario_id: str | None,
        scenario_key: str,
        generation: int,
        upstream_output_ids: list[str],
        validation_result: dict[str, Any] | None,
    ) -> PhaseOutputRow:
        """The second commit: output, pointer, invalidation, events, all at once.

        Descendants come from the registry rather than from a stored list — the
        repository does not know the phase graph, and the graph is exactly what
        the registry is for.
        """

        now = self._now()
        output = self._outputs.publish(
            PhaseOutputRow(
                id=marker.phase_output_id,
                project_id=project_id,
                scenario_id=scenario_id,
                scenario_key=scenario_key,
                phase_key=phase.phase_key,
                phase_version=phase.phase_version,
                generation=generation,
                phase_run_id=phase.id,
                input_fingerprint=marker.input_fingerprint,
                semantic_fingerprint=marker.semantic_fingerprint,
                upstream_output_ids_json=upstream_output_ids,
                artifact_manifest_json=marker.artifact_manifest_json,
                validation_result_json=validation_result,
                created_at=now,
            ),
            invalidates=list(self._registry.descendants(phase.phase_key)),
            now=now,
        )
        self._workflows.set_publication_status(phase.id, status="published")
        self._event(phase, "output_published")
        return output

    def _event(self, phase: PhaseRunRow, event_type: str) -> None:
        try:
            self._events.append(
                phase.workflow_run_id,
                event_type=event_type,
                payload={"phase_key": phase.phase_key},
                now=self._now(),
                phase_run_id=phase.id,
            )
        except Exception:
            # A published output that failed to announce itself is still
            # published. The durable state is the record, not the event.
            _log.debug("publication event failed for %s", phase.id, exc_info=True)


__all__ = ["MarkerRepositoryFor", "PhasePublisher"]
