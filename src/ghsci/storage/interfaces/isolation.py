"""``IsolationRepository`` port — legacy upload catalog + transfer ledger.

Backs 21_MULTI_USER.md §6.1a and §6.5, over the control-plane tables added in
``migrations/v1/control_sqlite/0005_project_isolation.sql``. Project
operational records, deliberately not identity records: they follow project
lifecycle (delete/reset), which is exactly why they must not live in the
identity database.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

TransferState = Literal[
    "pending",
    "uploads_copied",
    "config_updated",
    "duck_updated",
    "mirrored",
    "verified",
    "done",
    "failed",
    "compensated",
]
"""An ownership transfer's step. The names are the persisted values the
ledger's CHECK lists, kept because a transfer may be in flight across the
deploy that made the control plane own projects (spec D8). Their meaning since:
``duck_updated`` is "owner and draft written to the control plane",
``mirrored`` is "the project's anchor ensured"."""


class LegacyUploadMapping(BaseModel):
    """One pre-cutover path, bound to the owner AND project allowed to use it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    project_id: str
    owner_id: str
    canonical_path: str
    resolved_path: str
    content_sha256: str | None = None
    created_at: datetime


class TransferOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    project_id: str
    src_owner_id: str | None
    dst_owner_id: str
    state: TransferState
    idempotency_key: str
    error: str | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class TransferAsset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_id: str
    src_path: str
    dst_path: str
    content_sha256: str | None = None
    copied_at: datetime | None = None


class IsolationRepository(Protocol):
    """Legacy upload mappings + the durable transfer ledger."""

    # -- legacy upload catalog (§6.1a) ----------------------------------

    def record_legacy_mapping(self, mapping: LegacyUploadMapping) -> None:
        """Idempotent by ``(project_id, canonical_path)`` so the cutover
        migration can be re-run without duplicating rows."""
        ...

    def legacy_mappings_for_project(
        self, project_id: str, owner_id: str
    ) -> list[LegacyUploadMapping]:
        """The catalog entries a resolver may honour for this owner+project.

        Scoped by BOTH: a mapping is never valid merely because the path sits
        under the old root, and never valid for a different owner (§6.1a).
        """
        ...

    def delete_isolation_records_for_project(self, project_id: str) -> int:
        """Project delete cleanup: mappings AND transfer operations.

        Called only after the project delete succeeds, so a failed delete
        cannot orphan the catalog. The ``ON DELETE CASCADE`` on these tables
        keys off the control plane's *mirror* ``projects`` row, and project
        deletion removes the authoritative DuckDB row — never the mirror — so
        the cascade does not fire on the real path. Explicit, therefore, rather
        than trusted."""
        ...

    def reassign_legacy_mappings(
        self, project_id: str, *, dst_owner_id: str, resolved_paths: dict[str, str]
    ) -> None:
        """Re-point this project's mappings at the destination owner during a
        transfer (§6.5), keyed by canonical path."""
        ...

    # -- transfer ledger (§6.5) -----------------------------------------

    def start_transfer(self, operation: TransferOperation) -> TransferOperation:
        """Insert, or return the existing operation for this idempotency key —
        retrying a transfer must never start a second one."""
        ...

    def get_transfer(self, operation_id: str) -> TransferOperation | None: ...

    def active_transfer_for_project(self, project_id: str) -> TransferOperation | None:
        """A non-terminal operation, if any — what makes a concurrent transfer
        request resume rather than race."""
        ...

    def active_transfer_for_owner(self, owner_id: str) -> TransferOperation | None:
        """A non-terminal operation in EITHER direction for this owner.

        Its own query rather than a scan of every project asking
        ``active_transfer_for_project``: account deletion asks this question
        once per request, and the scan cost grows with the whole installation
        rather than with the transfers there actually are.
        """
        ...

    def advance_transfer(
        self, operation_id: str, state: TransferState, *, at: datetime
    ) -> None: ...

    def fail_transfer(self, operation_id: str, error: str, *, at: datetime) -> None: ...

    def record_asset(self, asset: TransferAsset) -> None:
        """Idempotent by ``(operation_id, src_path)``: a resume re-records
        rather than duplicating, and never re-copies a completed asset."""
        ...

    def assets_for_transfer(self, operation_id: str) -> list[TransferAsset]: ...
