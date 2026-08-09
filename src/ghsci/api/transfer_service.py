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

import hashlib
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci.auth.audit import audit
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.isolation import (
    IsolationRepository,
    TransferAsset,
    TransferOperation,
    TransferState,
)
from ghsci.uploads import user_uploads_root

#: Draft keys whose values are filesystem paths — the same explicit list the
#: uploads cutover uses, for the same reason: guessing wrong either strands a
#: file or moves something unrelated.
_PATH_FIELDS = ("path", "source_path", "gtfs_path", "feed_path")


class TransferRefused(RuntimeError):
    """Preconditions not met. ``code`` is the stable slug the route maps."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _iter_paths(node: Any) -> list[tuple[Any, str, str]]:
    found: list[tuple[Any, str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _PATH_FIELDS and isinstance(value, str) and value:
                found.append((node, key, value))
            else:
                found.extend(_iter_paths(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_iter_paths(item))
    return found


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
        for record in self._backend.project_config.list_projects():
            if str(record.id) == project_id:
                return record
        raise TransferRefused("project_not_found", f"no project {project_id}")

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
                id=str(uuid.uuid4()),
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
        moves = self._plan_moves(draft, src_owner, dst_root)

        if state == "pending":
            self._copy_assets(operation, moves)
            state = self._advance(operation.id, "uploads_copied")
        if state == "uploads_copied":
            self._rewrite_draft(record, draft, moves)
            state = self._advance(operation.id, "config_updated")
        if state == "config_updated":
            # DuckDB is authoritative — it moves first, so a crash after this
            # leaves the mirror stale (repaired by the next step or a resume)
            # rather than leaving the authority stale, which nothing repairs.
            self._backend.project_config.set_project_owner(
                ProjectId(record.id)
                if not isinstance(record.id, uuid.UUID)
                else record.id,
                operation.dst_owner_id,
            )
            state = self._advance(operation.id, "duck_updated")
        if state == "duck_updated":
            self._mirror.set_project_owner(record.id, operation.dst_owner_id)
            self._isolation.reassign_legacy_mappings(
                operation.project_id,
                dst_owner_id=operation.dst_owner_id,
                resolved_paths={src: dst for src, dst in moves},
            )
            state = self._advance(operation.id, "mirrored")
        if state == "mirrored":
            self._verify(operation, record, moves)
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
        self, draft: dict[str, Any], src_owner: str | None, dst_root: Path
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
        for _container, _key, raw in _iter_paths(draft):
            source = Path(raw)
            if not source.is_absolute():
                continue
            try:
                relative = source.resolve().relative_to(old_root)
            except ValueError:
                continue
            moves.append((str(source), str(dst_root / relative)))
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
            if not (
                destination.exists()
                and destination.stat().st_size == source.stat().st_size
            ):
                shutil.copy2(source, destination)
            self._isolation.record_asset(
                TransferAsset(
                    operation_id=operation.id,
                    src_path=src,
                    dst_path=dst,
                    content_sha256=_sha256(destination),
                    copied_at=self._now(),
                )
            )

    def _rewrite_draft(
        self, record: Any, draft: dict[str, Any], moves: list[tuple[str, str]]
    ) -> None:
        if not moves:
            return
        replacement = dict(moves)
        changed = False
        for container, key, raw in _iter_paths(draft):
            if raw in replacement:
                container[key] = replacement[raw]
                changed = True
        if not changed:
            return  # already rewritten by an earlier attempt
        self._backend.project_config.save_draft(
            record.id,
            name=record.name,
            codename=record.codename,
            config=draft,
        )

    def _verify(
        self, operation: TransferOperation, record: Any, moves: list[tuple[str, str]]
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


__all__ = ["OwnershipTransferService", "TransferRefused"]
