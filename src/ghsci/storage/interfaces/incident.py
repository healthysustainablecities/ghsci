"""Transport-neutral failure model.

``FailureEnvelope`` lives here, in the storage interfaces, rather than in
``orchestration.worker_ipc`` — which already imports ``TaskStatus`` and
``TaskWrite`` from ``storage.interfaces.task``. Defining the envelope in the IPC
module and importing it back would be a cycle, and would make the storage
protocols depend on orchestration. Direction is: ``worker_ipc`` serializes this,
orchestration builds it, storage persists it.

The envelope carries **failure facts only** — no ``project_id`` / ``run_id`` /
``task_id`` and no ``code_version``. Those have exactly one owner each: the
backend ports derive associations and the code version from the durable rows
they are already writing. Duplicating them here would create two sources of
truth for the same field, which is how a "which one is authoritative?" bug gets
written.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["FailureEnvelope", "FailureSeverity"]

FailureSeverity = Literal["error", "fatal"]


class FailureEnvelope(BaseModel):
    """Everything known about one failure at the moment it was caught.

    Built by ``ghsci.diagnostics.FailureEnvelopeFactory`` at the ``except`` site,
    where the exception is still live. By the time a failure reaches
    ``_complete`` as ``str(exc)`` the type, the stable code, the chain and the
    traceback are all gone, so reconstructing this later is not possible.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    incident_id: str
    """Minted by whoever caught the failure — including in the apply worker, so a
    replayed IPC event deduplicates against the same UUID instead of writing a
    second incident."""

    error_code: str
    """Stable, client-facing code. Drives the UI's presentation mapping, so it
    must come from the ``StorageError`` taxonomy where one applies."""

    error_subtype: str | None = None
    """Known signature narrowing *why* a fatal happened (e.g. a geometry
    checkpoint). Diagnostic only — never used to decide *whether* one did."""

    severity: FailureSeverity = "error"
    retryable: bool = False
    database_invalidated: bool = False

    component: str
    """Where it happened, in domain terms: ``loader.sample_point``, ``worker``."""

    operation: str
    """What was being attempted: ``execute``, ``run``, ``open_project``."""

    user_message: str
    """One sentence a non-technical user can act on. No paths, no SQL."""

    technical_summary: str
    """Redacted operator-facing detail. Safe to persist and serve — the run and
    task endpoints are unauthenticated."""

    runtime_versions: dict[str, str] = Field(default_factory=dict)
    diagnostic_context: dict[str, Any] = Field(default_factory=dict)

    occurred_at: datetime
    """When the failure happened — not when the parent read it off the pipe."""

    log_artifact_uri: str | None = None
    """Diagnostics **directory** relative to ``data_dir``, never an absolute host
    path. A directory reference stays valid across log rotation; a filename would
    not."""
