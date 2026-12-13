"""``ProjectDeletionRepository`` port — the resumable deletion ledger.

Backs 21_MULTI_USER.md §7.2, over the control-plane table added in
``migrations/v1/control_sqlite/0006_project_deletion.sql``.

The ledger deliberately holds no foreign key to ``projects``: deletion destroys
the authoritative row early, so an operation that referenced it would be
cascaded away at the exact moment it became the only record of what still
needed cleaning up.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

DeletionStage = Literal[
    "pending",
    "global_records",
    "storage",
    "directory",
    "control_records",
    "verified",
    "done",
    "failed",
]

#: Advancement order. ``directory`` runs with the project claim RELEASED (the
#: lock sidecars survive ``storage`` precisely because the caller holds them),
#: and the control-plane rows go last so a project reads as busy for as long as its files
#: exist.
DELETION_STAGES: tuple[DeletionStage, ...] = (
    "pending",
    "global_records",
    "storage",
    "directory",
    "control_records",
    "verified",
    "done",
)

#: Operations the reconciler will still pick up.
ACTIVE_DELETION_STAGES: tuple[DeletionStage, ...] = DELETION_STAGES[:-1]

#: ``retryable`` backs off, ``blocked`` (a workflow is running) polls slowly,
#: ``terminal`` stops — a permanent ``EACCES`` must not spin forever.
ErrorCategory = Literal["retryable", "terminal", "blocked"]


def next_stage(stage: DeletionStage) -> DeletionStage:
    """The stage that follows ``stage``. ``done`` and ``failed`` are terminal."""

    if stage not in DELETION_STAGES or stage == "done":
        return stage
    return DELETION_STAGES[DELETION_STAGES.index(stage) + 1]


class ProjectDeletionOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    project_id: str
    idempotency_key: str
    #: The session that asked, so the status resource stays authorizable after
    #: the project is gone. ``None`` for the offline cleanup command.
    requested_by: str | None = None
    stage: DeletionStage = "pending"
    attempts: int = 0
    next_attempt_at: datetime | None = None
    error_category: ErrorCategory | None = None
    error_message: str | None = None
    claim_token: str | None = None
    boot_id: str | None = None
    claimed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None

    @property
    def is_terminal(self) -> bool:
        return self.stage in ("done", "failed")


class ProjectDeletionRepository(Protocol):
    """The durable ledger a deletion resumes from."""

    def start_deletion(
        self, operation: ProjectDeletionOperation
    ) -> ProjectDeletionOperation:
        """Insert, or return the existing operation for this idempotency key.

        A second ``DELETE`` while one is active must return the SAME operation:
        two ledgers over one project would each believe they owned it.
        """
        ...

    def get_deletion(self, operation_id: str) -> ProjectDeletionOperation | None: ...

    def reopen_deletion(self, operation_id: str, *, at: datetime) -> bool:
        """Clear a terminal failure so the reconciler picks it up again.

        Explicit, because ``terminal`` stopped retrying for a reason: a
        permanent ``EACCES`` does not fix itself, and retrying it forever hides
        it from the person who could. Never reopens a completed deletion.
        """
        ...

    def active_deletion_for_project(
        self, project_id: str
    ) -> ProjectDeletionOperation | None:
        """A non-terminal operation, if any — what makes a repeated request
        resume rather than race."""
        ...

    def claim_next(
        self, *, token: str, boot_id: str, now: datetime
    ) -> ProjectDeletionOperation | None:
        """Claim one eligible operation, oldest first, or return ``None``.

        Compare-and-set on ``claim_token``, so two runners cannot advance one
        operation even across processes.
        """
        ...

    def claim(
        self, operation_id: str, *, token: str, boot_id: str, now: datetime
    ) -> bool:
        """Claim one specific operation — the offline path, which knows which."""
        ...

    def release(self, operation_id: str, *, token: str) -> bool: ...

    def clear_stale_claims(self, *, current_boot_id: str) -> int:
        """Release claims left by a dead process; a claim held by one would
        wedge its operation forever."""
        ...

    def advance(
        self,
        operation_id: str,
        stage: DeletionStage,
        *,
        token: str,
        at: datetime,
    ) -> bool:
        """Record one durable stage transition. Clears any prior error."""
        ...

    def record_failure(
        self,
        operation_id: str,
        *,
        category: ErrorCategory,
        message: str,
        next_attempt_at: datetime | None,
        at: datetime,
    ) -> None:
        """Bump the attempt count and schedule (or refuse) a retry. A
        ``terminal`` category moves the operation to ``failed``."""
        ...

    def park(
        self,
        operation_id: str,
        *,
        message: str,
        next_attempt_at: datetime,
        at: datetime,
    ) -> None:
        """Waiting on a running workflow. Polls slowly and does NOT consume the
        retry budget — a busy project is not a failing deletion."""
        ...

    def record_stage(
        self,
        operation_id: str,
        stage: DeletionStage,
        *,
        at: datetime,
        completed: bool,
        remainder: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """Per-stage observability row, so a stuck operation says WHICH step."""
        ...
