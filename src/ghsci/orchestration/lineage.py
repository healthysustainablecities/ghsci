"""OpenLineage emission for the orchestrator.

Per ``12_ORCHESTRATION.md`` "OpenLineage at the run level":

- Run-level events fire by default (START on ``prepare``,
  COMPLETE/FAIL/ABORT on terminal).
- Per-task events are opt-in via
  ``DeploymentConfig.lineage.emit_per_task``.

OpenLineage spec is a vendor-neutral JSON schema (events with
``eventType``, ``eventTime``, ``run.runId``, ``job.namespace``,
``job.name``, ``inputs``, ``outputs``, ``facets``). Slice 5 ships
the run-level subset with the architecture's facet conventions:

- ``parent`` facet linking the orchestrator run to upstream traces
  (W3C ``traceparent`` from the originating request).
- ``ghsci_apply`` facet carrying project_id, config_snapshot_id,
  scenario_id for downstream catalog lookups.

Transport is pluggable via ``LineageEmitter`` Protocol — production
uses a JSONL file under ``DeploymentConfig.lineage.file_path``; the
test fixture uses ``InMemoryLineageEmitter`` for inspectable assertions.
HTTP transport (POST to a Marquez/etc. endpoint) is a v1.x slice.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    ConfigSnapshotId,
    ProjectId,
    RunId,
    ScenarioId,
)
from ghsci.storage.interfaces.run import RunStatus

OpenLineageEventType = Literal["START", "COMPLETE", "FAIL", "ABORT"]
"""Subset of OpenLineage event types relevant to v1 apply runs.
``ABORT`` maps to user-cancelled; ``FAIL`` maps to terminal failure;
``COMPLETE`` covers ``succeeded`` and ``partial_success``."""

_NAMESPACE = "ghsci"
"""Job namespace for every emitted event. Single-tenant v1; v2
multi-tenancy would parameterize this per project."""


class OpenLineageEvent(BaseModel):
    """Subset of the OpenLineage 1.0 schema sufficient for run-level
    tracking. Full ``inputs[]``/``outputs[]`` dataset arrays land
    when v1.x integrates with Marquez or a similar catalog."""

    model_config = ConfigDict(extra="forbid")

    eventType: OpenLineageEventType
    eventTime: datetime
    run: dict[str, Any]
    """``{"runId": "<uuid>", "facets": {...}}`` per the spec."""
    job: dict[str, Any]
    """``{"namespace": "...", "name": "...", "facets": {...}}`` per the spec."""
    producer: str
    """URI identifying the emitter — ``ghsci/<code_version>`` per
    OpenLineage convention."""
    schemaURL: str = (
        "https://openlineage.io/spec/1-0-5/OpenLineage.json#/definitions/RunEvent"
    )


class LineageEmitter(Protocol):
    """Pluggable emitter — production wires ``FileLineageEmitter``,
    tests wire ``InMemoryLineageEmitter``."""

    def emit(self, event: OpenLineageEvent) -> None: ...


class InMemoryLineageEmitter:
    """Test-only emitter that buffers events for inspection.

    Thread-safe so the orchestrator's dispatch thread can write
    without conflicting with the test thread that reads."""

    def __init__(self) -> None:
        self._events: list[OpenLineageEvent] = []
        self._lock = threading.Lock()

    def emit(self, event: OpenLineageEvent) -> None:
        with self._lock:
            self._events.append(event)

    @property
    def events(self) -> list[OpenLineageEvent]:
        with self._lock:
            return list(self._events)


class FileLineageEmitter:
    """Append-only JSONL emitter writing one event per line.

    Per-run isolation: each event lands in
    ``<file_path>/<run_id>.jsonl``. The directory is created lazily
    on first emit so a v1 deployment with no apply traffic doesn't
    pre-create empty trees."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._lock = threading.Lock()

    def emit(self, event: OpenLineageEvent) -> None:
        run_id = event.run.get("runId", "unknown")
        target = self._root / f"{run_id}.jsonl"
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a") as fp:
                fp.write(event.model_dump_json() + "\n")


class NullLineageEmitter:
    """No-op emitter. Used when lineage is disabled or no transport
    is configured. Keeps the orchestrator's emission code path
    branch-free at the call site."""

    def emit(self, event: OpenLineageEvent) -> None:
        return None


def make_run_event(
    *,
    event_type: OpenLineageEventType,
    run_id: RunId,
    project_id: ProjectId,
    config_snapshot_id: ConfigSnapshotId,
    scenario_id: ScenarioId | None,
    code_version: str,
    trace_context: str | None = None,
) -> OpenLineageEvent:
    """Build a run-level OpenLineage event with the architecture's
    standard facets (``parent`` for upstream trace linkage,
    ``ghsci_apply`` for project + snapshot + scenario context)."""
    facets: dict[str, Any] = {
        "ghsci_apply": {
            "_producer": f"{_NAMESPACE}/{code_version}",
            "_schemaURL": "https://docs.ghsci.org/lineage/ghsci_apply/v1",
            "project_id": str(project_id),
            "config_snapshot_id": str(config_snapshot_id),
            "scenario_id": str(scenario_id) if scenario_id is not None else None,
        }
    }
    if trace_context is not None:
        # W3C traceparent → OpenLineage parent facet (simplified;
        # full schema would parse traceparent into trace_id +
        # span_id). v1.x can refine.
        facets["parent"] = {
            "_producer": f"{_NAMESPACE}/{code_version}",
            "_schemaURL": "https://openlineage.io/spec/facets/1-0-0/ParentRunFacet.json",
            "trace_context": trace_context,
        }
    return OpenLineageEvent(
        eventType=event_type,
        eventTime=datetime.now(UTC),
        run={"runId": str(run_id), "facets": facets},
        job={
            "namespace": _NAMESPACE,
            "name": f"apply.{project_id}",
            "facets": {},
        },
        producer=f"{_NAMESPACE}/{code_version}",
    )


def event_type_for_status(status: RunStatus) -> OpenLineageEventType:
    """Map our run terminal status to OpenLineage's event type."""
    if status in ("succeeded", "partial_success"):
        return "COMPLETE"
    if status == "cancelled":
        return "ABORT"
    return "FAIL"


__all__ = [
    "FileLineageEmitter",
    "InMemoryLineageEmitter",
    "LineageEmitter",
    "NullLineageEmitter",
    "OpenLineageEvent",
    "OpenLineageEventType",
    "event_type_for_status",
    "make_run_event",
]
