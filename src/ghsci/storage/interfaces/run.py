"""``RunRepository`` — orchestration ``runs`` lifecycle.

Owns the global-tier ``runs`` table per
``docs/architecture/12_ORCHESTRATION.md`` "Run model". One row per
``POST /api/v1/projects/{id}/data-preparation/run`` invocation; status aggregates
from child task statuses.

Surfaces ``open_run`` (creates a ``pending`` row), ``mark_run_running`` /
``complete_run``, and single-row reads. Cross-DB writes that *also* touch
per-project tables (e.g., ``ingestion_run``) live in their own
repositories — this one only mutates the orchestration DB.

**Historical rows only.** ADR 0003 moved execution to the SQLite control
plane, and no live path writes here any more: the workflow executor's
progress backend shadows ``backend.run`` and records phase runs instead. What
remains is the read surface ``GET /runs/{id}/diagnostics`` needs to explain
pre-cutover failures, plus ``open_run`` for the tests that build those
fixtures. The in-flight *guards* that used to live here were deleted — a
ledger nothing writes can only answer that question wrongly, and it did:
a stale pre-cutover row refused every project delete until the next restart.
Ask ``api.project_db.assert_not_busy`` instead.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId, ScenarioId

# "analysis" is a legacy run kind, no longer produced (the combined ingest+
# indicator run was retired for the reconcile-over-two-runs model). It is kept
# in the Literal + the current database CHECK constraint only so existing rows
# from before the split still read. No code path creates it; the analysis-state
# read-model ignores it. See routes/analysis.py for the current model.
RunKind = Literal[
    "data_preparation",
    "partial_data_preparation",
    "indicator_computation",
    "report_generation",
    "analysis",
]
RunStatus = Literal[
    "pending",
    "running",
    "succeeded",
    "partial_success",
    "failed",
    "cancelled",
]

TERMINAL_RUN_STATUSES: frozenset[RunStatus] = frozenset(
    {"succeeded", "partial_success", "failed", "cancelled"}
)
"""The run statuses that are terminal (no further transitions) — the single source
for "is this run done": the API (``Prefer: wait`` honored-check, SSE close, cancel
already-terminal short-circuit) and the frontend's ``RUN_TERMINAL`` mirror it."""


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
    """The run-lifecycle write/read surface the orchestrator drives — a narrow
    subset of :class:`RunRepository`. Both the real repository and the worker's
    in-process ``_RunNamespace`` stand-in (which mirrors run rows while emitting
    IPC events) satisfy it structurally, so the orchestrator depends on this
    minimal contract, not the full global repository (Interface Segregation).
    ``RunRepository`` inherits it, so these signatures live in one place."""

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


class RunRepository(RunProgressWriter, Protocol):
    """Lifecycle for the global ``runs`` table."""

    def list_for_project(
        self, project_id: ProjectId, *, limit: int = 50, kind: RunKind | None = None
    ) -> list[RunRow]:
        """Newest-first. ``kind`` filters to one run kind (``None`` = all)."""
        ...

    def latest_succeeded(
        self, project_id: ProjectId, *, kind: RunKind | None = None
    ) -> RunRow | None:
        """The newest run that produced data — status ``succeeded`` or
        ``partial_success`` (a partial still writes region/grid before a
        later failure). ``None`` when the project has no such run. Its
        ``config_snapshot_id`` identifies the config that built the live
        data, which the Explore manifest uses to decide freshness.
        ``kind`` filters to one run kind (``kind="data_preparation"`` = the newest
        successful **ingest**, ignoring indicator/report runs)."""
        ...

    def reconcile_orphaned(self) -> int:
        """Flip every ``pending``/``running`` run to ``failed`` with
        ``error='orphaned'``. Called on app startup to clean up
        runs whose dispatch thread died with the process. Returns
        the count of rows touched. Idempotent."""
        ...

    def delete_for_project(self, project_id: ProjectId) -> None:
        """Delete every ``runs`` row for ``project_id`` (project deletion
        cascade). Idempotent — no error when the project has no runs. The
        caller deletes the project's tasks first (``TaskRepository`` owns that
        table) and its snapshots after (FK order)."""
        ...
