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
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "FailureEnvelope",
    "FailureSeverity",
    "IncidentRecord",
    "IncidentRepository",
    "IncidentWrite",
]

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


class IncidentWrite(BaseModel):
    """One incident, ready to persist.

    Built from a ``FailureEnvelope`` plus the associations and code version the
    *backend port* owns — the envelope deliberately carries neither, so each
    field has exactly one source of truth.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    project_id: str
    run_id: str | None = None
    task_id: str | None = None
    occurred_at: datetime
    severity: FailureSeverity
    error_code: str
    error_subtype: str | None = None
    component: str
    operation: str
    user_message: str
    technical_summary: str
    retryable: bool
    database_invalidated: bool
    code_version: str
    runtime_versions: dict[str, str] = Field(default_factory=dict)
    diagnostic_context: dict[str, Any] = Field(default_factory=dict)
    log_artifact_uri: str | None = None

    @classmethod
    def from_envelope(
        cls,
        envelope: FailureEnvelope,
        *,
        project_id: str,
        code_version: str,
        run_id: str | None = None,
        task_id: str | None = None,
    ) -> IncidentWrite:
        return cls(
            id=envelope.incident_id,
            project_id=project_id,
            run_id=run_id,
            task_id=task_id,
            occurred_at=envelope.occurred_at,
            severity=envelope.severity,
            error_code=envelope.error_code,
            error_subtype=envelope.error_subtype,
            component=envelope.component,
            operation=envelope.operation,
            user_message=envelope.user_message,
            technical_summary=envelope.technical_summary,
            retryable=envelope.retryable,
            database_invalidated=envelope.database_invalidated,
            code_version=code_version,
            runtime_versions=envelope.runtime_versions,
            diagnostic_context=envelope.diagnostic_context,
            log_artifact_uri=envelope.log_artifact_uri,
        )


class IncidentRecord(IncidentWrite):
    """A persisted incident (adds the storage-assigned ``created_at``)."""

    created_at: datetime


class IncidentRepository(Protocol):
    """Append-only incident store on the global database."""

    def record(self, incident: IncidentWrite) -> IncidentRecord:
        """Persist one incident, idempotently on its ``id``.

        The id is minted by whoever caught the failure — including inside the
        apply worker — so a replayed IPC event writes no second row. Note this
        makes the WRITE idempotent, not the whole event: the accompanying task
        or run completion still executes again, and SSE may be republished.
        """
        ...

    def get(self, incident_id: str) -> IncidentRecord: ...

    def list_for_run(self, run_id: str) -> list[IncidentRecord]:
        """Newest first."""
        ...

    def list_for_project(
        self, project_id: str, *, limit: int = 50, before: tuple[Any, ...] | None = None
    ) -> list[IncidentRecord]:
        """Newest first, keyset-paged on ``(occurred_at, created_at, id)``.

        Three fields because two are not enough to be total: timestamps collide,
        and a page boundary that cannot order its rows deterministically will
        either duplicate or skip one.
        """
        ...

    def root_for_run(self, run_id: str) -> IncidentRecord | None:
        """The incident that best explains why a run failed.

        Three tiers, because a failed run does not always contain a fatal —
        preparation failures, project-open errors and worker crashes can produce
        a run whose incidents are all ``error``:

        1. earliest ``fatal``;
        2. else earliest run-scoped (``task_id IS NULL``);
        3. else earliest task-scoped ``error``.

        Ordered ``(occurred_at, created_at, id)`` within each tier, ``id`` last
        so the answer stays total when timestamps tie.
        """
        ...

    def delete_for_project(self, project_id: str) -> int: ...
