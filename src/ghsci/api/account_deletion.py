"""Durable account deletion (21_MULTI_USER.md §7.2).

Deleting an account destroys projects, project databases, artifacts, uploads
and finally the identity — across three storage tiers and the filesystem. There
is no transaction spanning that, and there is no starting again: the identity
row is what an enumeration would key off, and the last stage deletes it.

So the captured project-id set is written down at freeze time, before anything
is destroyed:

    frozen → projects_deleted → uploads_removed → identity_deleted → done

**Uncancellable.** A half-deleted account cannot be un-deleted, so a cancel
affordance would be a lie. The ledger records progress, never intent to stop.

Two boundaries this module is careful not to blur:

**No cross-database atomicity.** The freeze enumerates the AUTHORITATIVE DuckDB
project ids while holding the exclusive maintenance lease, then writes one
``auth.sqlite`` transaction. Those are two stores and two moments; the lease is
what makes the snapshot trustworthy, not a shared transaction.

**No nested transactions.** Finalization reads the PERSISTED per-project state
from ``auth.sqlite`` rather than querying the control plane, because holding an
auth write transaction while taking a lock in another store is a lock-order
hazard.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from ghsci.api.deletion_service import (
    MAX_ATTEMPTS,
    backoff_delay,
    safe_message,
)
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import (
    UserDeletionOperation,
    UserDeletionStage,
)

#: A busy project polls slowly and does not consume the retry budget.
_BLOCKED_POLL_SECONDS = 60.0


class AccountDeletionService:
    """Freezes an account, then advances its deletion one stage at a time."""

    def __init__(
        self,
        *,
        backend: Any,
        control_plane: Any,
        auth_store: Any,
        deployment: Any,
        projects: Any,
        boot_id: str,
        now: Any = lambda: datetime.now(UTC),
    ) -> None:
        self._backend = backend
        self._control = control_plane
        self._auth = auth_store
        self._deployment = deployment
        #: The PROJECT deletion service. Account deletion delegates rather than
        #: reimplementing: the stage order, the sidecar two-step and the
        #: resumability all already live there.
        self._projects = projects
        self._boot_id = boot_id
        self._now = now

    # -- freeze ---------------------------------------------------------

    def owned_project_ids(self, owner_id: str) -> list[str]:
        """The AUTHORITATIVE set. Read from DuckDB, never from the lazy mirror:
        a project that never ran a workflow has no control-plane row, and
        missing one here means never deleting it."""

        return sorted(
            str(record.id)
            for record in self._backend.project_config.list_projects()
            if getattr(record, "owner_id", None) == owner_id
        )

    def freeze(
        self, user_id: AuthUserId, *, email_hint: str, actor_id: AuthUserId | None
    ) -> UserDeletionOperation:
        """Capture and disable. **Call while holding the exclusive lease.**

        The lease is what makes the enumeration a snapshot rather than a guess:
        it drains project mutations already admitted, so no new project can be
        created for this owner between the read and the write.

        It does NOT cover login, an OAuth callback or an invite acceptance —
        those are ``auth.sqlite`` operations. `is_user_deleting`, re-read inside
        each credential-finalizing transaction, is what covers those.
        """

        now = self._now()
        captured = self.owned_project_ids(str(user_id))
        with self._auth.repository() as repo:
            frozen: UserDeletionOperation = repo.freeze_user_for_deletion(
                UserDeletionOperation(
                    id=str(uuid.uuid4()),
                    target_user_id=user_id,
                    target_email_hint=email_hint,
                    actor_user_id=actor_id,
                    created_at=now,
                    updated_at=now,
                ),
                captured,
                at=now,
            )
        return frozen

    # -- one durable stage ----------------------------------------------

    def advance_once(self, operation: UserDeletionOperation, *, token: str) -> None:
        """Perform the next stage and record it. Never more than one."""

        try:
            stage = self._perform(operation)
        except _Blocked as blocked:
            self._park(operation, str(blocked))
            return
        except Exception as exc:  # noqa: BLE001 - categorized, never re-raised
            self._fail(operation, exc)
            return
        if stage is None:
            return
        at = self._now()
        with self._auth.repository() as repo:
            if stage == "done":
                # Finalization is its own transaction: identity + ledger, one
                # unit, no crash window between the two.
                repo.finalize_user_deletion(operation.id, token=token, at=at)
            else:
                repo.advance_user_deletion(operation.id, stage, token=token, at=at)

    def _perform(self, operation: UserDeletionOperation) -> UserDeletionStage | None:
        if operation.stage == "frozen":
            self._delete_projects(operation)
            return "projects_deleted"
        if operation.stage == "projects_deleted":
            self._remove_uploads(operation)
            return "uploads_removed"
        if operation.stage == "uploads_removed":
            # The identity itself, plus completion, in one auth transaction.
            return "identity_deleted"
        if operation.stage == "identity_deleted":
            return "done"
        return None

    def _delete_projects(self, operation: UserDeletionOperation) -> None:
        """Each captured project through the project service, then verified.

        A project whose workflow is still running BLOCKS the whole operation
        rather than being skipped: skipping would let finalization delete the
        identity while a project it owns is still being written.
        """

        with self._auth.repository() as repo:
            captured = repo.captured_projects(operation.id)
        for entry in captured:
            if entry.state == "deleted":
                continue
            child = self._projects.request_deletion(entry.project_id)
            result = self._projects.run_to_completion(entry.project_id)
            now = self._now()
            if result.error_category == "blocked":
                with self._auth.repository() as repo:
                    repo.record_captured_project(
                        operation.id,
                        entry.project_id,
                        state="pending",
                        at=now,
                        project_deletion_operation_id=child.id,
                    )
                raise _Blocked(result.error_message or "a workflow is running")
            remainder = self._backend.verify_project_absent(
                _project_id(entry.project_id)
            )
            with self._auth.repository() as repo:
                repo.record_captured_project(
                    operation.id,
                    entry.project_id,
                    state="deleted" if not remainder else "failed",
                    at=now,
                    project_deletion_operation_id=child.id,
                    remainder=", ".join(remainder) or None,
                )
            if remainder:
                raise RuntimeError(
                    f"project {entry.project_id} still holds {remainder}"
                )

    def _remove_uploads(self, operation: UserDeletionOperation) -> None:
        """The user's upload root, and only theirs.

        Pre-cutover files in the FLAT root are deliberately left: another
        user's immutable snapshot may reference the same file through
        ``legacy_upload_mapping``, and transfer copies rather than moves, so a
        project transferred away still points at one.
        """

        from ghsci.api.maintenance_service import remove_user_uploads_root

        problems = remove_user_uploads_root(
            self._deployment, str(operation.target_user_id)
        )
        if problems:
            raise RuntimeError("; ".join(problems))

    # -- error handling --------------------------------------------------

    def _park(self, operation: UserDeletionOperation, message: str) -> None:
        now = self._now()
        with self._auth.repository() as repo:
            repo.record_user_deletion_failure(
                operation.id,
                category="blocked",
                message=message,
                next_attempt_at=now + timedelta(seconds=_BLOCKED_POLL_SECONDS),
                at=now,
                # Waiting on somebody else's workflow is not a failing
                # deletion, and must not reach the terminal cap.
                bump_attempts=False,
            )

    def _fail(self, operation: UserDeletionOperation, exc: Exception) -> None:
        now = self._now()
        attempts = operation.attempts + 1
        terminal = attempts >= MAX_ATTEMPTS
        with self._auth.repository() as repo:
            repo.record_user_deletion_failure(
                operation.id,
                category="terminal" if terminal else "retryable",
                message=safe_message(exc),
                next_attempt_at=(
                    None
                    if terminal
                    else now + timedelta(seconds=backoff_delay(attempts))
                ),
                at=now,
            )


class _Blocked(RuntimeError):
    """Waiting on a workflow. Parks rather than failing."""


def _project_id(value: str) -> Any:
    from uuid import UUID

    from ghsci.storage.ids import ProjectId

    return ProjectId(UUID(value))


__all__ = ["AccountDeletionService"]
