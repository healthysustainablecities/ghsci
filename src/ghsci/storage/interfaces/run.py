"""Run progress types — the run half of the orchestrator's progress port.

The orchestrator writes run lifecycle through :class:`RunProgressWriter`; the
workflow progress backend (``workflow/progress.py``) lands those writes on the
phase run that owns the execution, and the worker's event replay satisfies the
same protocol. The global ``runs`` table these types once described has no
reader or writer since the workflow cutover (ADR 0003); it stays frozen until
the follow-up release drops it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId, ScenarioId

# The kinds a code path produces: the three workflow phases (a phase run is
# projected as a run). "analysis" and "partial_data_preparation" never shipped
# a producer and left with the 2026-09 baseline trim.
RunKind = Literal[
    "data_preparation",
    "indicator_computation",
    "report_generation",
]
RunStatus = Literal[
    "pending",
    "running",
    "succeeded",
    "partial_success",
    "failed",
    "cancelled",
]


class RunRow(BaseModel):
    """One row from ``runs``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: RunId
    project_id: ProjectId
    config_snapshot_id: ConfigSnapshotId
    kind: RunKind
    intent_json: dict[str, Any] = {}
    scenario_id: ScenarioId | None = None
    status: RunStatus
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    created_by: str
    code_version: str
    trace_context: str | None = None
    created_at: datetime


class RunProgressWriter(Protocol):
    """The run-lifecycle write/read surface the orchestrator drives. The
    workflow progress backend and the worker's in-process ``_RunNamespace``
    stand-in (which mirrors run rows while emitting IPC events) satisfy it
    structurally."""

    def open_run(
        self,
        *,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        kind: RunKind,
        intent_json: dict[str, Any],
        scenario_id: ScenarioId | None,
        created_by: str,
        code_version: str,
        trace_context: str | None = None,
    ) -> RunRow:
        """Create a ``pending`` run row and return it."""
        ...

    def mark_run_running(self, run_id: RunId, *, started_at: datetime) -> RunRow: ...

    def complete_run(
        self,
        run_id: RunId,
        *,
        status: RunStatus,
        completed_at: datetime,
        error: str | None = None,
    ) -> RunRow: ...

    def get(self, run_id: RunId) -> RunRow:
        """Return one row; raise ``NotFoundError`` on miss."""
        ...
