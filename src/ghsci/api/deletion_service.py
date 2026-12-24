"""Resumable project deletion (§7.2) — durable, uncancellable, absent-is-done.

Deletion is not "DELETE FROM projects". It spans the global store (the layers
manifest; the Postgres edition's project data and anchor), the filesystem and
the SQLite control plane, which owns the project, so it cannot be one
transaction. A crash partway would leave a project database and its artifacts
with nothing pointing at them. The ledger is what makes that recoverable, and
while it is active the project is hidden from every read (spec D4):

    pending → global_records → storage → directory
            → control_records → verified → done

Two things about the order are load-bearing:

* ``directory`` runs with the project claim **released**.
  ``remove_project_storage_if_present`` deliberately leaves the two ``flock``
  sidecars because this caller is holding them, and unlinking a locked file
  leaves the holder locking an unnamed inode while the next acquirer creates a
  fresh one and excludes nobody.
* The plane row goes **last**. ``assert_not_busy`` reads control-plane rows, so
  dropping them early would make a project with files still on disk read as
  idle.

Every step treats an absent target as success, so a resume replays from
wherever it stopped rather than from the beginning. A busy project is
**parked**, not failed: an apply worker owns the project's database, and the
operation waits for it rather than burning its retry budget.
"""

from __future__ import annotations

import random
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from ghsci.api.city_snapshots import snapshots_dir
from ghsci.retrying import RetryPolicy, backoff_delay_seconds
from ghsci.storage.ids import ProjectId, new_row_id
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.deletion import (
    DeletionStage,
    ProjectDeletionOperation,
    ProjectDeletionRepository,
    next_stage,
)
from ghsci.storage.interfaces.project_config import ProjectInUseError
from ghsci.storage.sqlite.backend import SqliteControlPlane

#: Consecutive retryable failures before an operation gives up. A permanent
#: ``EACCES`` must not retry every two seconds forever; an operator resumes it
#: explicitly once the cause is fixed.
MAX_ATTEMPTS = 8

_BACKOFF = RetryPolicy(
    initial_delay_seconds=2.0, maximum_delay_seconds=300.0, jitter=False
)
#: A blocked operation is waiting on someone else's work, so it polls slowly
#: and — unlike a failure — does not consume its retry budget. Shared with
#: account deletion: two names for the same wait diverged silently once already.
BLOCKED_POLL_SECONDS = 30.0

#: Errors served to an admin UI, so a bounded summary, never a traceback.
_MAX_ERROR_CHARS = 500


class DeletionIncomplete(RuntimeError):
    """Verification still found something. Carries what, so the ledger can say."""

    def __init__(self, remainder: list[str]) -> None:
        super().__init__(", ".join(remainder))
        self.remainder = remainder


def _jittered_backoff(attempts: int) -> float:
    """Capped exponential backoff with jitter, in seconds."""

    raw = backoff_delay_seconds(_BACKOFF, attempt_number=attempts)
    # +/-25%: enough to stop a restarted fleet retrying in lockstep, not so much
    # that the cap stops meaning anything.
    return random.uniform(raw * 0.75, raw * 1.25)  # noqa: S311 - jitter only


def safe_message(exc: BaseException) -> str:
    """A bounded summary for the admin UI. Never a traceback.

    ``ProjectInUseError.reason`` is appended when present: ``str(exc)`` is only
    the project id, and the holder — "PID 4711, since 09:12" — is the whole
    difference between "an apply is running, wait" and "something wedged an hour
    ago, go look at it". A parked operation that omitted it would say nothing
    actionable.
    """

    reason = getattr(exc, "reason", None)
    detail = f"{exc} ({reason})" if reason else str(exc)
    return f"{type(exc).__name__}: {detail}"[:_MAX_ERROR_CHARS]


class ProjectDeletionService:
    """Drives one deletion to completion, or resumes one that stopped."""

    def __init__(
        self,
        *,
        backend: GlobalBackend,
        control_plane: SqliteControlPlane,
        boot_id: str,
    ) -> None:
        self._backend = backend
        self._control = control_plane
        self._boot_id = boot_id

    @property
    def _ledger(self) -> ProjectDeletionRepository:
        # Read at use, not construction: create_app builds this service for
        # every app, including the ones that never delete anything.
        return self._control.project_deletion

    # -- front doors ----------------------------------------------------

    def request_deletion(
        self, project_id: str, *, requested_by: str | None = None
    ) -> ProjectDeletionOperation:
        """Create or reuse the operation for ``project_id``. Returns immediately.

        The idempotency key is derived from the project, not supplied by the
        caller: there is only ever one meaningful deletion of a given project,
        so a retried ``DELETE`` must find that one rather than open a second
        ledger over the same files.

        ``requested_by`` is recorded so the status resource can still be
        authorized once the project it names is gone. A reused operation keeps
        the original requester — the second caller did not start this.
        """

        now = datetime.now(UTC)
        operation = self._ledger.start_deletion(
            ProjectDeletionOperation(
                id=str(new_row_id()),
                project_id=project_id,
                idempotency_key=f"project-deletion:{project_id}",
                requested_by=requested_by,
                created_at=now,
                updated_at=now,
            )
        )
        if operation.stage == "failed":
            # Asking again IS the explicit resume: a failed deletion left the
            # project listed, and this is the only request its owner can make.
            self._ledger.reopen_deletion(operation.id, at=now)
            operation = self._reload(operation)
        return operation

    def request_and_start(
        self, project_id: str, *, requested_by: str | None = None
    ) -> ProjectDeletionOperation:
        """Open the operation and advance it exactly ONE stage — the online path.

        The open operation already hides the project from every list and
        lookup (spec D4), which is what an interactive caller asked for; that
        one stage is ``global_records``, and the multi-gigabyte ``rmtree`` and
        the plane cleanup follow on the reconciler, where minutes of work
        belong.

        The same shape as the account freeze: synchronous, immediately
        effective, and destructive on its own — with the rest durable.
        """

        operation = self.request_deletion(project_id, requested_by=requested_by)
        if operation.is_terminal or operation.stage != "pending":
            # A repeat DELETE. The first one already opened this and moved it
            # on; advancing again here would race the reconciler for no gain.
            return operation
        token = str(uuid.uuid4())
        if not self._ledger.claim(
            operation.id, token=token, boot_id=self._boot_id, now=datetime.now(UTC)
        ):
            # The reconciler got there first. Nothing to do but report it.
            return self._reload(operation)
        self._advance_claimed(operation, token)
        return self._reload(operation)

    def _advance_claimed(self, operation: ProjectDeletionOperation, token: str) -> None:
        """One stage under the claim ``token`` holds, releasing it however the
        stage ends: a crash must leave the operation claimable, never held."""
        try:
            self.advance_once(operation, token=token)
        finally:
            self._ledger.release(operation.id, token=token)

    def get_operation(self, operation_id: str) -> ProjectDeletionOperation | None:
        return self._ledger.get_deletion(operation_id)

    def reopen(self, operation_id: str) -> bool:
        """Clear a terminal failure. Safe to replay from the first stage
        because every primitive treats an absent target as success."""

        return self._ledger.reopen_deletion(operation_id, at=datetime.now(UTC))

    def run_to_completion(
        self, project_id: str, *, max_passes: int = 100
    ) -> ProjectDeletionOperation:
        """Advance synchronously until terminal — the offline path.

        The legacy-cleanup command runs with the API stopped, so it can never
        enqueue and wait for a reconciler that is not running. Same stage
        engine, driven by this loop instead.

        ``max_passes`` bounds a parked operation: offline there is no worker to
        wait for, so blocking that does not clear is a failure to report, not a
        wait to keep.
        """

        operation = self.request_deletion(project_id)
        for _ in range(max_passes):
            if operation.is_terminal:
                return operation
            token = str(uuid.uuid4())
            if not self._ledger.claim(
                operation.id, token=token, boot_id=self._boot_id, now=datetime.now(UTC)
            ):
                # Someone else holds it. Offline that means a stale claim from a
                # crashed process; the sweep below is the same one startup runs.
                self._ledger.clear_stale_claims(current_boot_id=self._boot_id)
                if not self._ledger.claim(
                    operation.id,
                    token=token,
                    boot_id=self._boot_id,
                    now=datetime.now(UTC),
                ):
                    return self._reload(operation)
            self._advance_claimed(operation, token)
            operation = self._reload(operation)
            if operation.error_category == "blocked":
                # Nothing here will clear it: this loop is the only thing
                # running. Return the parked operation so the caller can say
                # WHO holds the project, rather than spinning out `max_passes`.
                return operation
        return operation

    # -- one durable stage ----------------------------------------------

    def advance_once(self, operation: ProjectDeletionOperation, *, token: str) -> None:
        """Perform the next stage and record it. Never more than one.

        One stage per pass is what keeps the ledger honest: whatever happens
        next — a crash, a kill, a shutdown — the recorded stage is one that
        actually completed.
        """

        target = next_stage(operation.stage)
        if target == operation.stage:
            return
        project_id = ProjectId(UUID(operation.project_id))
        now = datetime.now(UTC)
        self._ledger.record_stage(operation.id, target, at=now, completed=False)
        try:
            self._perform(target, project_id)
        except Exception as exc:  # noqa: BLE001 - categorized, never re-raised
            self._record_error(operation, target, exc)
            return
        at = datetime.now(UTC)
        self._ledger.record_stage(operation.id, target, at=at, completed=True)
        self._ledger.advance(operation.id, target, token=token, at=at)

    def _perform(self, stage: DeletionStage, project_id: ProjectId) -> None:
        if stage == "global_records":
            self._refuse_while_a_workflow_runs(project_id)
            with self._backend.exclusive_project_files(project_id):
                self._backend.delete_project_records_if_present(project_id)
        elif stage == "storage":
            with self._backend.exclusive_project_files(project_id):
                self._backend.remove_project_storage_if_present(project_id)
                if (files := self._backend.project_lifecycle) is not None:
                    shutil.rmtree(
                        snapshots_dir(files.artifacts_dir(project_id)),
                        ignore_errors=True,
                    )
        elif stage == "directory":
            # No claim, deliberately: the release is also the proof nobody else
            # held the sidecars this now removes.
            self._backend.remove_project_directory_if_present(project_id)
        elif stage == "control_records":
            self._control.delete_project_records(str(project_id))
        elif stage == "verified":
            # Again, idempotently: a plane write committed before the deletion
            # may run its `anchor.ensure` after `global_records`, re-creating
            # the Postgres anchor. Without this a retry would find it forever.
            self._backend.delete_project_records_if_present(project_id)
            remainder = self._backend.verify_project_absent(project_id)
            # Unfiltered: the project reads below hide a project whose
            # deletion is active, which this one is (spec D4).
            if self._control.project_config.exists_unfiltered(project_id):
                remainder.append("control-plane projects row")
            files = self._backend.project_lifecycle
            if files and snapshots_dir(files.artifacts_dir(project_id)).exists():
                remainder.append("saved snapshots")
            if remainder:
                raise DeletionIncomplete(remainder)
        # `done` carries no work: it is the transition itself.

    def _refuse_while_a_workflow_runs(self, project_id: ProjectId) -> None:
        """Park while the plane still runs a workflow for the project.

        The plane is the only record of in-flight work on both editions; the
        DuckDB file claim below catches a worker that holds the database, but
        not a workflow between phases, and Postgres has no file to claim.
        """

        for workflow in self._control.workflow.list_non_terminal_workflows():
            if workflow.project_id == str(project_id):
                raise ProjectInUseError(
                    str(project_id),
                    reason=f"workflow {workflow.id} is {workflow.status}",
                )

    # -- error handling --------------------------------------------------

    def _record_error(
        self,
        operation: ProjectDeletionOperation,
        stage: DeletionStage,
        exc: Exception,
    ) -> None:
        now = datetime.now(UTC)
        message = safe_message(exc)
        remainder = getattr(exc, "remainder", None)
        self._ledger.record_stage(
            operation.id,
            stage,
            at=now,
            completed=False,
            remainder=", ".join(remainder) if remainder else None,
            error_message=message,
        )
        if isinstance(exc, ProjectInUseError):
            # Park. An apply worker owns the project's database (evidence from
            # the file claim, not a ledger row); waiting for it
            # is not a failure, and must not consume the retry budget.
            self._ledger.park(
                operation.id,
                message=message,
                next_attempt_at=now + timedelta(seconds=BLOCKED_POLL_SECONDS),
                at=now,
            )
            return
        attempts = operation.attempts + 1
        if attempts >= MAX_ATTEMPTS:
            self._ledger.record_failure(
                operation.id,
                category="terminal",
                message=message,
                next_attempt_at=None,
                at=now,
            )
            return
        self._ledger.record_failure(
            operation.id,
            category="retryable",
            message=message,
            next_attempt_at=now + timedelta(seconds=_jittered_backoff(attempts)),
            at=now,
        )

    def _reload(self, operation: ProjectDeletionOperation) -> ProjectDeletionOperation:
        return self._ledger.get_deletion(operation.id) or operation


class DeletionReconciler:
    """Advances durable deletion operations, one stage per pass.

    Deliberately **not** part of ``_reconcile_workflows``: that loop awaits
    workflow reconciliation, cache maintenance and the auth sweep in sequence,
    and a multi-gigabyte ``rmtree`` in it would delay workflow recovery and
    every other slow-lane task behind it.

    One runner owns **both** operation kinds. PR 4's account deletion extends
    this with a second ledger rather than forking a second lifespan task — one
    claim, backoff and stale-recovery implementation instead of two. The cost is
    stated rather than hidden: a user operation waits behind a project stage on
    the same pass. Deletion is background work with no latency contract, so
    split this only if a measurement says otherwise.
    """

    def __init__(
        self,
        *,
        projects: ProjectDeletionService,
        ledger: ProjectDeletionRepository,
        boot_id: str,
        accounts: Any = None,
        auth_store: Any = None,
    ) -> None:
        self._projects = projects
        self._ledger = ledger
        #: ``None`` on a deployment with no identity store — the account kind
        #: then simply has no work, rather than the runner needing a mode.
        self._accounts = accounts
        self._auth = auth_store
        self._boot_id = boot_id

    def on_startup(self) -> int:
        """Release claims left by a dead process — one would wedge its
        operation forever. Both ledgers, one sweep."""

        recovered = int(self._ledger.clear_stale_claims(current_boot_id=self._boot_id))
        if self._auth is not None:
            with self._auth.repository() as repo:
                recovered += int(
                    repo.clear_stale_user_deletion_claims(current_boot_id=self._boot_id)
                )
        return recovered

    def run_once(self) -> bool:
        """Claim one operation and advance it one stage. ``False`` if idle.

        Projects first, then accounts. The order is not arbitrary: an account
        deletion's own first stage drives project deletions, so draining the
        project queue first is the shorter path to a finished account.

        The claim is released at the end of every pass, so a crash leaves the
        operation claimable by the next boot rather than held by a dead process.
        """

        return self._run_project() or self._run_account()

    def _run_project(self) -> bool:
        token = str(uuid.uuid4())
        operation = self._ledger.claim_next(
            token=token, boot_id=self._boot_id, now=datetime.now(UTC)
        )
        if operation is None:
            return False
        try:
            self._projects.advance_once(operation, token=token)
        finally:
            self._ledger.release(operation.id, token=token)
        return True

    def _run_account(self) -> bool:
        """The second operation kind. One runner owns both, so there is one
        claim, backoff and stale-recovery implementation rather than two."""

        if self._accounts is None or self._auth is None:
            return False
        token = str(uuid.uuid4())
        with self._auth.repository() as repo:
            operation = repo.claim_user_deletion(
                token=token, boot_id=self._boot_id, now=datetime.now(UTC)
            )
        if operation is None:
            return False
        try:
            self._accounts.advance_once(operation, token=token)
        finally:
            with self._auth.repository() as repo:
                repo.release_user_deletion(operation.id, token=token)
        return True
