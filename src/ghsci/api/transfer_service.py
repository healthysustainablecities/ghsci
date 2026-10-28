"""Ownership transfer (§6.5) — durable, resumable, uploads-aware.

Transfer is not "UPDATE projects SET owner_id". A project's uploads live under
its **owner's** root, so moving the project without moving the files leaves
every referenced path outside the new owner's sandbox: the project opens, and
every operation that touches a boundary file fails with a path error nobody can
act on. And the two databases that record ownership (DuckDB, authoritative; the
SQLite mirror) are updated separately, so a crash between them leaves one
surface showing the project and the other 404-ing it.

So it is a state machine over ``ownership_transfer_operation``, advanced one
step at a time and re-entrant at every step:

    pending → uploads_copied → config_updated → duck_updated
            → mirrored → verified → done

Each step is idempotent, so a resume replays from wherever it stopped rather
than from the beginning. Files are **copied, never moved** — a crash after the
delete and before the config rewrite would destroy data that nothing else
holds — and the source copy is left in place: reclaiming it is a separate
sweep, deliberately, because the alternative is deleting a user's file inside
the operation most likely to be retried.

Refused rather than queued while a workflow is running: an apply worker has the
project's uploads path baked into a live subprocess, and moving files under it
mid-run produces a half-ingested project.
"""

from __future__ import annotations

import copy
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from ghsci._hashing import sha256_file
from ghsci.auth.audit import audit
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.ids import ProjectId, new_row_id
from ghsci.storage.interfaces.isolation import (
    IsolationRepository,
    TransferAsset,
    TransferOperation,
    TransferState,
)
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.uploads import iter_config_paths, user_uploads_root


class TransferRefused(RuntimeError):
    """Preconditions not met. ``code`` is the stable slug the route maps."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class OwnershipTransferService:
    """Drives one transfer to completion, or resumes one that stopped."""

    def __init__(
        self,
        *,
        backend: Any,
        isolation: IsolationRepository,
        mirror: Any,
        workflows: Any,
        uploads_dir: Path | str | None,
        now: Any = lambda: datetime.now(UTC),
    ) -> None:
        self._backend = backend
        self._isolation = isolation
        self._mirror = mirror
        self._workflows = workflows
        self._uploads_dir = uploads_dir
        self._now = now

    # -- preconditions -------------------------------------------------

    def _project(self, project_id: str) -> Any:
        try:
            return self._backend.project_config.get_project(ProjectId(UUID(project_id)))
        except (UnknownProjectError, ValueError) as exc:
            raise TransferRefused(
                "project_not_found", f"no project {project_id}"
            ) from exc

    def _assert_quiescent(self, project_id: str) -> None:
        active = [
            w
            for w in self._workflows.list_non_terminal_workflows()
            if w.project_id == project_id
        ]
        if active:
            raise TransferRefused(
                "workflow_active",
                f"project {project_id} has {len(active)} non-terminal workflow(s); "
                "wait for them to finish or cancel them first",
            )

    def _assert_destination_available(self, record: Any, dst_owner_id: str) -> None:
        for catalog in (self._backend.project_config, self._mirror):
            for candidate in catalog.list_projects_for_owner(dst_owner_id):
                if candidate.id != record.id and candidate.codename == record.codename:
                    raise TransferRefused(
                        "destination_codename_conflict",
                        f"the destination already owns project codename "
                        f"{record.codename!r}",
                    )

    # -- the operation --------------------------------------------------

    def transfer(
        self, project_id: str, *, dst_owner_id: str, idempotency_key: str
    ) -> TransferOperation:
        """Start or resume the transfer of ``project_id`` to ``dst_owner_id``.

        Returns the operation in its final state. Retrying with the same
        ``idempotency_key`` resumes rather than starting a second operation —
        which is what makes a client retry after a timeout safe.
        """

        record = self._project(project_id)
        self._assert_quiescent(project_id)
        # Before mirror rows, ledgers, directories or copied bytes. The unique
        # index is re-checked by the atomic authoritative publish below, so a
        # concurrent create is safe even after this early actionable refusal.
        self._assert_destination_available(record, dst_owner_id)
        draft = self._backend.project_config.get_draft(record.id) or {}
        # ownership_transfer_operation.project_id is a real foreign key into the
        # control plane's own projects table, and that table is a LAZY mirror —
        # a project that has never run a workflow has no row there. Without this
        # the first transfer of such a project dies on an opaque
        # IntegrityError. Same one-directional bridge as routes/workflow.py:
        # DuckDB stays the authority, this only ensures the row the key needs.
        self._mirror.save_draft(
            record.id,
            name=record.name,
            codename=record.codename,
            config=draft,
            create_if_absent=True,
        )

        existing = self._isolation.active_transfer_for_project(project_id)
        if existing is not None and existing.idempotency_key != idempotency_key:
            raise TransferRefused(
                "transfer_in_progress",
                f"operation {existing.id} is still {existing.state}",
            )

        now = self._now()
        operation = self._isolation.start_transfer(
            TransferOperation(
                id=str(new_row_id()),
                project_id=project_id,
                src_owner_id=getattr(record, "owner_id", None),
                dst_owner_id=dst_owner_id,
                state="pending",
                idempotency_key=idempotency_key,
                created_at=now,
                updated_at=now,
            )
        )
        if operation.state == "done":
            return operation
        if operation.dst_owner_id != dst_owner_id:
            # Same key, different destination: not a retry of this request.
            raise TransferRefused(
                "idempotency_conflict",
                f"operation {operation.id} targets {operation.dst_owner_id}",
            )

        try:
            return self._drive(operation, record)
        except TransferRefused:
            raise
        except Exception as exc:
            self._isolation.fail_transfer(
                operation.id, f"{type(exc).__name__}: {exc}", at=self._now()
            )
            audit(
                "ownership.transfer",
                outcome="failure",
                project_id=project_id,
                operation_id=operation.id,
                target_id=dst_owner_id,
                reason=type(exc).__name__,
            )
            raise

    def _drive(self, operation: TransferOperation, record: Any) -> TransferOperation:
        state: TransferState = operation.state
        src_owner = operation.src_owner_id
        dst_root = Path(
            user_uploads_root(self._uploads_dir or "", operation.dst_owner_id)
        )
        draft = self._backend.project_config.get_draft(record.id) or {}
        planned = self._plan_moves(
            draft, src_owner, dst_root, project_id=operation.project_id
        )
        # The ledger is the durable path plan once any copy has happened. It
        # also preserves destinations chosen by an older process across an
        # upgrade. Merge rather than replace so a crash halfway through a
        # multi-file pending step still plans the files not yet copied.
        recorded = {
            asset.src_path: asset.dst_path
            for asset in self._isolation.assets_for_transfer(operation.id)
        }
        moves = [(src, recorded.get(src, dst)) for src, dst in planned]
        planned_sources = {src for src, _dst in planned}
        moves.extend(
            (src, dst) for src, dst in recorded.items() if src not in planned_sources
        )

        if state == "pending":
            self._copy_assets(operation, moves)
            state = self._advance(operation.id, "uploads_copied")
        if state in ("uploads_copied", "config_updated"):
            # New operations skip the unsafe historical `config_updated`
            # boundary: authority and rewritten paths publish in one DuckDB
            # transaction. Accepting that state here resumes operations created
            # by an older process without restarting their copies.
            rewritten = self._rewritten_draft(draft, moves)
            try:
                self._backend.project_config.transfer_owner_and_draft(
                    record.id,
                    owner_id=operation.dst_owner_id,
                    config=rewritten,
                )
            except PreconditionFailedError as exc:
                if exc.context.get("codename") == record.codename:
                    raise TransferRefused(
                        "destination_codename_conflict", str(exc)
                    ) from exc
                raise
            draft = rewritten
            state = self._advance(operation.id, "duck_updated")
        if state == "duck_updated":
            # Mirror publication is the same all-or-nothing pair. It is a lazy
            # row, but transfer ensured it exists before the operation began.
            self._mirror.transfer_owner_and_draft(
                record.id,
                owner_id=operation.dst_owner_id,
                config=draft,
            )
            self._isolation.reassign_legacy_mappings(
                operation.project_id,
                dst_owner_id=operation.dst_owner_id,
                resolved_paths=dict(moves),
            )
            state = self._advance(operation.id, "mirrored")
        if state == "mirrored":
            self._verify(operation, moves)
            state = self._advance(operation.id, "verified")
        if state == "verified":
            state = self._advance(operation.id, "done")

        audit(
            "ownership.transfer",
            project_id=operation.project_id,
            operation_id=operation.id,
            target_id=operation.dst_owner_id,
            actor_id=operation.src_owner_id,
        )
        final = self._isolation.get_transfer(operation.id)
        assert final is not None
        return final

    def _advance(self, operation_id: str, state: TransferState) -> TransferState:
        self._isolation.advance_transfer(operation_id, state, at=self._now())
        return state

    def _plan_moves(
        self,
        draft: dict[str, Any],
        src_owner: str | None,
        dst_root: Path,
        *,
        project_id: str,
    ) -> list[tuple[str, str]]:
        """(source, destination) for every referenced upload under the old root.

        Paths outside the uploads sandbox (bundled example assets) are left
        alone — they belong to the installation, not to a user, and copying
        them into a personal root would duplicate them on every transfer.
        """

        if self._uploads_dir is None:
            return []
        old_root = Path(user_uploads_root(self._uploads_dir, src_owner)).resolve()
        moves: list[tuple[str, str]] = []
        for _container, _key, raw in iter_config_paths(draft):
            source = Path(raw)
            if not source.is_absolute():
                continue
            try:
                relative = source.resolve().relative_to(old_root)
            except ValueError:
                continue
            # Two projects can legitimately reference the same relative upload
            # name. A transfer must never overwrite the destination owner's
            # existing file before ownership uniqueness is decided.
            moves.append(
                (str(source), str(dst_root / "projects" / project_id / relative))
            )
        return moves

    def _copy_assets(
        self, operation: TransferOperation, moves: list[tuple[str, str]]
    ) -> None:
        already = {
            a.src_path for a in self._isolation.assets_for_transfer(operation.id)
        }
        for src, dst in moves:
            source, destination = Path(src), Path(dst)
            if src in already and destination.exists():
                continue
            if not source.exists():
                raise TransferRefused(
                    "missing_upload",
                    f"{src} is referenced by the project but does not exist",
                )
            destination.parent.mkdir(parents=True, exist_ok=True)
            source_hash = sha256_file(source)
            if not destination.exists() or sha256_file(destination) != source_hash:
                shutil.copy2(source, destination)
            destination_hash = sha256_file(destination)
            if destination_hash != source_hash:
                raise RuntimeError(
                    f"transfer copy verification failed for {destination}"
                )
            self._isolation.record_asset(
                TransferAsset(
                    operation_id=operation.id,
                    src_path=src,
                    dst_path=dst,
                    content_sha256=destination_hash,
                    copied_at=self._now(),
                )
            )

    def _rewritten_draft(
        self, draft: dict[str, Any], moves: list[tuple[str, str]]
    ) -> dict[str, Any]:
        rewritten = copy.deepcopy(draft)
        if not moves:
            return rewritten
        replacement = dict(moves)
        for container, key, raw in iter_config_paths(rewritten):
            if raw in replacement:
                container[key] = replacement[raw]
        return rewritten

    def _verify(
        self, operation: TransferOperation, moves: list[tuple[str, str]]
    ) -> None:
        """The invariants a caller is entitled to assume once this returns.

        Checked rather than assumed because every one of them has a plausible
        way to be false — a partial copy, a mirror row written by another
        process, a draft save that lost a race — and each produces a project
        that looks transferred and is not.
        """

        for _src, dst in moves:
            if not Path(dst).exists():
                raise RuntimeError(f"transfer verification failed: {dst} is missing")
        current = self._project(operation.project_id)
        if getattr(current, "owner_id", None) != operation.dst_owner_id:
            raise RuntimeError(
                "transfer verification failed: authoritative owner is "
                f"{getattr(current, 'owner_id', None)!r}"
            )
        current_draft = self._backend.project_config.get_draft(current.id) or {}
        current_paths = {
            raw for _container, _key, raw in iter_config_paths(current_draft)
        }
        missing_paths = [dst for _src, dst in moves if dst not in current_paths]
        if missing_paths:
            raise RuntimeError(
                "transfer verification failed: authoritative draft does not "
                f"reference {missing_paths!r}"
            )
        mirrored = self._mirror.get_project(current.id)
        if getattr(mirrored, "owner_id", None) != operation.dst_owner_id:
            raise RuntimeError(
                "transfer verification failed: mirror owner is "
                f"{getattr(mirrored, 'owner_id', None)!r}"
            )
        if (self._mirror.get_draft(current.id) or {}) != current_draft:
            raise RuntimeError("transfer verification failed: mirror draft is stale")


__all__ = ["OwnershipTransferService", "TransferRefused"]
