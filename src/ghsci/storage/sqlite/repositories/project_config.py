"""SQLite-backed ``ProjectConfigRepository``: the one project store.

The control plane owns ``projects``, drafts and ``project_config_snapshot`` in
both editions. Two notes:

* ``save_draft`` keeps the ``projects`` identity row and the draft in step.
* ``delete_project_if_present`` does not depend on the caller having deleted
  child rows in a *prior committed* transaction; the deletion is one unit
  (ADR 0003 D2, D19).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any

from ghsci._hashing import canonical_digest
from ghsci.catalog.resolution import hash_project_config, resolve_project_sources_json
from ghsci.settings import ProjectConfig
from ghsci.settings.draft import normalize_draft
from ghsci.storage.codenames import free_codename
from ghsci.storage.errors import (
    DraftChangedError,
    NotFoundError,
    codename_conflict,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, new_row_id
from ghsci.storage.interfaces.deletion import ACTIVE_DELETION_STAGES
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    InstantiatedProject,
    ProjectInUseError,
    ProjectRecord,
    SnapshotRerun,
    SnapshotSource,
    TemplateOrigin,
    UnknownProjectError,
    UnknownSnapshotError,
)
from ghsci.storage.sqlite._serde import (
    from_json_text,
    placeholders,
    require_timestamp,
    to_json_text,
    to_timestamp_text,
    to_uuid_text,
)
from ghsci.storage.sqlite.transaction import atomic, execute, fetch_all, fetch_one

#: Spec D4: a project with an active deletion is invisible to the project
#: reads. Not to the codename collision check (a new ``x`` while ``x`` is being
#: deleted becomes ``x_2``) nor to ``exists_unfiltered``. A terminally
#: ``failed`` deletion is not active, so the project shows again.
_VISIBLE = (
    " AND NOT EXISTS (SELECT 1 FROM project_deletion_operation d "
    "WHERE d.project_id = projects.id AND d.stage IN ("
    + ", ".join(f"'{stage}'" for stage in ACTIVE_DELETION_STAGES)
    + "))"
)

#: What a list of projects shows: not the hidden project of a snapshot's re-run.
_LISTED = _VISIBLE + " AND rerun_of_project_id IS NULL"

_SNAPSHOT_COLUMNS = (
    "id, project_id, config_version, config_hash, config_json, "
    "resolved_sources_json, source, code_version, created_by, created_at"
)


class SqliteProjectConfigRepository:
    """``projects`` + ``project_config_snapshot`` adapter against SQLite."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    # --- Helpers ----------------------------------------------------

    def _project_record(
        self, project_id: ProjectId, *, visible: bool = False
    ) -> ProjectRecord | None:
        row = fetch_one(
            self._con,
            "SELECT id, codename, name, created_at, owner_id "
            "FROM projects WHERE id = ?" + (_VISIBLE if visible else ""),
            (to_uuid_text(project_id),),
        )
        if row is None:
            return None
        return _to_project(row)

    def _codename_taken_by_other(
        self, codename: str, project_id: ProjectId, owner_id: str | None
    ) -> bool:
        """True when a DIFFERENT project **of the same owner** already holds
        ``codename`` (21_MULTI_USER.md §6.3).

        ``owner_id IS ?`` rather than ``=``: SQLite's ``IS`` is the NULL-safe
        comparison, and unowned legacy rows have a NULL owner — an equality
        test would find no collision among them and let two share a codename.
        """

        return (
            fetch_one(
                self._con,
                "SELECT 1 FROM projects WHERE codename = ? AND id <> ? "
                "AND owner_id IS ?",
                (codename, to_uuid_text(project_id), owner_id),
            )
            is not None
        )

    def _next_version(self, project_id: ProjectId) -> int:
        row = fetch_one(
            self._con,
            "SELECT COALESCE(MAX(config_version), 0) AS v "
            "FROM project_config_snapshot WHERE project_id = ?",
            (to_uuid_text(project_id),),
        )
        return (int(row["v"]) if row is not None else 0) + 1

    # --- Protocol methods -------------------------------------------

    def create_from_template(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
        owner_id: str,
        origin: TemplateOrigin,
    ) -> ProjectRecord:
        """One transaction, so a replay can always find it. Idempotent by
        project id: a second call for the same id returns the stored row.

        The codename is uniquified **within this owner**: a user instantiating
        the same template twice legitimately wants two projects, and they never
        chose the codename. The assigned codename is written into the draft as
        well as the column — a row and draft that disagree make the project
        permanently unrunnable at apply.
        """

        now = datetime.now(UTC)
        with atomic(self._con):
            existing = self._project_record(project_id)
            if existing is not None:
                return existing
            codename = free_codename(
                codename,
                is_taken=lambda c: self._codename_taken_by_other(
                    c, project_id, owner_id
                ),
            )
            config = {**config, "codename": codename}
            self._con.execute(
                "INSERT INTO projects (id, codename, name, created_at, owner_id, "
                "draft_config_json, origin_template_id, origin_template_version, "
                "origin_template_hash, creation_idempotency_key, "
                "creation_request_fingerprint) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    to_uuid_text(project_id),
                    codename,
                    name,
                    to_timestamp_text(now),
                    owner_id,
                    to_json_text(config),
                    origin.template_id,
                    origin.template_version,
                    origin.template_hash,
                    origin.idempotency_key,
                    origin.request_fingerprint,
                ),
            )
        return ProjectRecord(
            id=project_id,
            codename=codename,
            name=name,
            created_at=now,
            owner_id=owner_id,
        )

    def find_instantiation(
        self, owner_id: str, idempotency_key: str, *, visible: bool = True
    ) -> InstantiatedProject | None:
        """``visible=False`` finds it while a deletion is active."""
        row = fetch_one(
            self._con,
            "SELECT id, codename, name, created_at, owner_id, origin_template_id, "
            "origin_template_version, origin_template_hash, "
            "creation_idempotency_key, creation_request_fingerprint "
            "FROM projects WHERE owner_id = ? AND creation_idempotency_key = ?"
            + (_VISIBLE if visible else ""),
            (owner_id, idempotency_key),
        )
        if row is None:
            return None
        return InstantiatedProject(
            record=_to_project(row),
            origin=TemplateOrigin(
                template_id=row["origin_template_id"],
                template_version=row["origin_template_version"],
                template_hash=row["origin_template_hash"],
                idempotency_key=row["creation_idempotency_key"],
                request_fingerprint=row["creation_request_fingerprint"],
            ),
        )

    def find_project_from_template(
        self, owner_id: str, template_id: str
    ) -> ProjectRecord | None:
        # Deterministic ordering: the oldest instantiation wins.
        row = fetch_one(
            self._con,
            "SELECT id, codename, name, created_at, owner_id FROM projects "
            "WHERE owner_id = ? AND origin_template_id = ?"
            + _VISIBLE
            + " ORDER BY created_at, id LIMIT 1",
            (owner_id, template_id),
        )
        return None if row is None else _to_project(row)

    def create_snapshot(
        self,
        project_id: ProjectId,
        config: ProjectConfig,
        *,
        source: SnapshotSource,
        code_version: str,
        created_by: str | None = None,
    ) -> ConfigSnapshot:
        canonical_json, config_hash = hash_project_config(config)

        # The read-max-then-insert of ``_next_version`` is only safe inside a
        # transaction. The repository owns it, so a direct call is as safe as
        # one nested in a larger unit.
        with atomic(self._con):
            if self._project_record(project_id) is None:
                raise UnknownProjectError(str(project_id))

            existing = fetch_one(
                self._con,
                "SELECT id FROM project_config_snapshot "
                "WHERE project_id = ? AND config_hash = ?",
                (to_uuid_text(project_id), config_hash),
            )
            if existing is not None:
                return self.get_snapshot(ConfigSnapshotId(existing["id"]))

            resolved_sources_json = resolve_project_sources_json(config)
            version = self._next_version(project_id)
            snapshot_id = ConfigSnapshotId(new_row_id())
            now = datetime.now(UTC)

            self._con.execute(
                f"INSERT INTO project_config_snapshot ({_SNAPSHOT_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    to_uuid_text(snapshot_id),
                    to_uuid_text(project_id),
                    version,
                    config_hash,
                    canonical_json,
                    resolved_sources_json,
                    source,
                    code_version,
                    created_by,
                    to_timestamp_text(now),
                ),
            )
            return ConfigSnapshot(
                id=snapshot_id,
                project_id=project_id,
                config_version=version,
                config_hash=config_hash,
                config_json=canonical_json,
                resolved_sources_json=resolved_sources_json,
                source=source,
                code_version=code_version,
                created_by=created_by,
                created_at=now,
            )

    def get_project(self, project_id: ProjectId) -> ProjectRecord:
        record = self._project_record(project_id, visible=True)
        if record is None:
            raise UnknownProjectError(str(project_id))
        return record

    def exists_unfiltered(self, project_id: ProjectId) -> bool:
        """Whether the row exists at all, a deletion in progress or not: the
        deletion's ``verified`` stage asks this (spec D4)."""
        return self._project_record(project_id) is not None

    def list_projects(self, *, visible: bool = True) -> list[ProjectRecord]:
        """``visible=False`` includes projects whose deletion is active, and the
        hidden ones snapshots are run again in."""
        rows = fetch_all(
            self._con,
            "SELECT id, codename, name, created_at, owner_id, origin_template_id "
            "FROM projects WHERE 1 = 1"
            + (_LISTED if visible else "")
            + " ORDER BY created_at DESC",
        )
        return [_to_project(r) for r in rows]

    def list_projects_for_owner(
        self, owner_id: str, *, visible: bool = True
    ) -> list[ProjectRecord]:
        """``visible=False`` includes projects whose deletion is active, and the
        hidden ones snapshots are run again in."""
        rows = fetch_all(
            self._con,
            "SELECT id, codename, name, created_at, owner_id, origin_template_id "
            "FROM projects WHERE owner_id = ?"
            + (_LISTED if visible else "")
            + " ORDER BY created_at DESC",
            (owner_id,),
        )
        return [_to_project(r) for r in rows]

    def adopt_unowned_projects(
        self, owner_id: str, *, except_codenames: frozenset[str]
    ) -> int:
        # SQLite accepts an empty ``NOT IN ()``.
        excepted = sorted(except_codenames)
        adoptable = (
            f"owner_id IS NULL AND codename NOT IN ({placeholders(len(excepted))})"
        )
        with atomic(self._con):
            before = fetch_one(
                self._con,
                f"SELECT COUNT(*) AS n FROM projects WHERE {adoptable}",
                tuple(excepted),
            )
            self._con.execute(
                f"UPDATE projects SET owner_id = ? WHERE {adoptable}",
                (owner_id, *excepted),
            )
            return int(before["n"]) if before is not None else 0

    def transfer_owner_and_draft(
        self,
        project_id: ProjectId,
        *,
        owner_id: str,
        config: dict[str, object],
    ) -> None:
        """Publish owner and draft atomically."""

        with atomic(self._con):
            record = self._project_record(project_id)
            if record is None:
                raise UnknownProjectError(str(project_id))
            try:
                execute(
                    self._con,
                    "UPDATE projects SET owner_id = ?, draft_config_json = ? "
                    "WHERE id = ?",
                    (owner_id, to_json_text(config), str(project_id)),
                )
            except sqlite3.IntegrityError as exc:
                raise codename_conflict(record.codename) from exc

    def save_draft(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
        create_if_absent: bool = False,
        owner_id: str | None = None,
        replaces: str | None = None,
    ) -> ProjectRecord:
        # ``json.dumps`` rather than the canonical form: the draft is stored
        # verbatim as the user authored it, and canonicalising would reorder
        # their keys on every autosave.
        payload = to_json_text(config)
        now = datetime.now(UTC)
        with atomic(self._con):
            existing = self._project_record(project_id)
            if existing is None and not create_if_absent:
                # Update-only unless the caller is explicitly creating. As an
                # unconditional upsert this let any writer conjure a project
                # from any id: a save against a deleted project resurrected it
                # under the blank default name.
                raise NotFoundError(str(project_id))
            if existing is not None and (
                self._project_record(project_id, visible=True) is None
            ):
                # Being deleted (spec D4): a late autosave from a tab left
                # open must neither write to it nor undo the delete.
                raise NotFoundError(str(project_id))
            if existing is None:
                # ``codename`` is UNIQUE, so several blank projects defaulting
                # to the same candidate would collide. Uniquify instead —
                # creation must not fail on a name clash. The transaction
                # serializes check-then-insert so two concurrent creates cannot
                # both claim the same free candidate.
                assigned = free_codename(
                    codename,
                    is_taken=lambda c: self._codename_taken_by_other(
                        c, project_id, owner_id
                    ),
                )
                # Keep the DRAFT's codename in step with the column we just
                # assigned. Divergence here is not cosmetic: the apply path
                # treats codename/name as immutable post-creation and compares
                # the stored row against the config being applied, so a project
                # whose draft says `x` while its row says `x_2` is refused on
                # EVERY run, forever, with an "already exists" error naming a
                # codename the user never chose. Owner scoping made this
                # routine — the colliding project now belongs to someone else
                # and is invisible, so the user cannot even see what they
                # collided with.
                if assigned != codename:
                    payload = to_json_text({**config, "codename": assigned})
                codename = assigned
                self._con.execute(
                    "INSERT INTO projects "
                    "(id, codename, name, created_at, draft_config_json, owner_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        to_uuid_text(project_id),
                        codename,
                        name,
                        to_timestamp_text(now),
                        payload,
                        owner_id,
                    ),
                )
                return ProjectRecord(
                    id=project_id,
                    codename=codename,
                    name=name,
                    created_at=now,
                    owner_id=owner_id,
                )
            # Adopt a changed codename only when it is free for THIS owner;
            # otherwise keep the existing one, and keep the draft in step with
            # it below — a row and draft that disagree make the project
            # permanently unrunnable at apply.
            # Stamped when given, kept otherwise.
            if owner_id is not None and existing.owner_id not in (None, owner_id):
                # Another owner's project: the caller's "absent" check raced
                # that owner's first save.
                raise UnknownProjectError(str(project_id))
            owner = existing.owner_id if owner_id is None else owner_id
            new_codename = codename
            if codename != existing.codename and self._codename_taken_by_other(
                codename, project_id, owner
            ):
                new_codename = existing.codename
                # The step the comment above promises: the draft carries the
                # codename the row KEPT, not the clashing request.
                config = {**config, "codename": new_codename}
                payload = to_json_text(config)
            if replaces is not None:
                stored = self.get_draft(project_id)
                if canonical_digest(stored) != replaces and stored != config:
                    raise DraftChangedError(
                        "The settings were changed elsewhere since they were read."
                    )
            self._con.execute(
                "UPDATE projects SET codename = ?, name = ?, draft_config_json = ?, "
                "owner_id = ? WHERE id = ?",
                (new_codename, name, payload, owner, to_uuid_text(project_id)),
            )
            return existing.model_copy(
                update={"codename": new_codename, "name": name, "owner_id": owner}
            )

    def create_rerun(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
        owner_id: str | None,
        source_id: ProjectId,
        snapshot_id: str,
        comparison: str | None = None,
    ) -> ProjectRecord:
        with atomic(self._con):
            if any(
                rerun.source_id == source_id
                and (
                    comparison is None
                    or rerun.comparison != comparison
                    or rerun.snapshot_id == snapshot_id
                )
                for rerun in self.list_reruns()
            ):
                raise ProjectInUseError(
                    str(source_id), reason="a snapshot is already being run again"
                )
            record = self.save_draft(
                project_id,
                name=name,
                codename=codename,
                config=config,
                create_if_absent=True,
                owner_id=owner_id,
            )
            execute(
                self._con,
                "UPDATE projects SET rerun_of_project_id = ?, "
                "rerun_of_snapshot_id = ?, rerun_for_comparison = ? WHERE id = ?",
                (
                    to_uuid_text(source_id),
                    snapshot_id,
                    comparison,
                    to_uuid_text(project_id),
                ),
            )
        return record

    def list_reruns(self) -> list[SnapshotRerun]:
        # Any deletion, a failed one too: that one is the operator's, and the
        # snapshot may be run again meanwhile.
        rows = fetch_all(
            self._con,
            "SELECT id, codename, name, created_at, owner_id, rerun_of_project_id, "
            "rerun_of_snapshot_id, rerun_for_comparison FROM projects WHERE rerun_of_project_id IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM project_deletion_operation d "
            "WHERE d.project_id = projects.id) ORDER BY created_at",
        )
        return [
            SnapshotRerun(
                project=_to_project(row),
                source_id=ProjectId(row["rerun_of_project_id"]),
                snapshot_id=row["rerun_of_snapshot_id"],
                comparison=row["rerun_for_comparison"],
            )
            for row in rows
        ]

    def get_draft(
        self, project_id: ProjectId, *, visible: bool = True
    ) -> dict[str, object] | None:
        """``visible=False`` reads it while a deletion is active."""
        row = fetch_one(
            self._con,
            "SELECT draft_config_json FROM projects WHERE id = ?"
            + (_VISIBLE if visible else ""),
            (to_uuid_text(project_id),),
        )
        if row is None or row["draft_config_json"] is None:
            return None
        parsed: dict[str, object] = from_json_text(row["draft_config_json"])
        return normalize_draft(parsed)

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> ConfigSnapshot:
        row = fetch_one(
            self._con,
            f"SELECT {_SNAPSHOT_COLUMNS} FROM project_config_snapshot WHERE id = ?",
            (to_uuid_text(snapshot_id),),
        )
        if row is None:
            raise UnknownSnapshotError(str(snapshot_id))
        return _to_snapshot(row)

    def list_snapshots(self, project_id: ProjectId) -> list[ConfigSnapshot]:
        rows = fetch_all(
            self._con,
            f"SELECT {_SNAPSHOT_COLUMNS} FROM project_config_snapshot "
            "WHERE project_id = ? ORDER BY created_at DESC, config_version DESC",
            (to_uuid_text(project_id),),
        )
        return [_to_snapshot(r) for r in rows]

    def delete_project_if_present(self, project_id: ProjectId) -> bool:
        """Delete the project; an absent project is ``False``, not an error.

        Every stage of a resumable deletion must be safe to re-run: a crash
        between stages leaves the row already gone, and a retry that
        raised ``UnknownProjectError`` there would strand the operation with
        real rows still behind it.
        """

        with atomic(self._con):
            if self._project_record(project_id) is None:
                return False
            self._delete_project_children(project_id)
            self._con.execute(
                "DELETE FROM projects WHERE id = ?", (to_uuid_text(project_id),)
            )
            return True

    def _delete_project_children(self, project_id: ProjectId) -> None:
        """Delete every row hanging off one project, in dependency order.

        Explicit rather than left to ``ON DELETE CASCADE``, because the cascade
        cannot express this graph. Three ``RESTRICT`` edges sit inside it, and
        SQLite fires RESTRICT **immediately even under
        ``PRAGMA defer_foreign_keys``** — so a bare ``DELETE FROM projects``
        aborts on any project that ever ran a workflow.

        Two of those edges form a genuine cycle:
        ``phase_outputs.phase_run_id -> phase_runs`` RESTRICT, and
        ``phase_runs.reused_output_id -> phase_outputs`` RESTRICT. Neither side
        can go first, so the nullable reuse pointer is cleared before either is
        touched. A phase run that reused an earlier phase's output — the
        ordinary case for an unchanged data-preparation phase — is exactly what
        makes this necessary, and exactly what a fixture-free test misses.

        Caller holds the transaction; this is not atomic on its own.
        """

        pid = to_uuid_text(project_id)

        # 1. Break the reuse cycle.
        #
        # The direction that matters is OUTWARD: another project's phase run
        # pointing at an output of THIS project is what makes deleting our
        # phase_outputs fail on RESTRICT, and nulling our own pointers cannot
        # clear it. (Our runs pointing at their outputs is harmless — we null
        # those below and their rows are untouched.) Reuse is resolved within
        # one project by construction, so if this ever fires the right answer
        # is to refuse rather than strand the neighbour's phase run.
        crossing = fetch_one(
            self._con,
            "SELECT count(*) AS n FROM phase_runs pr "
            "JOIN workflow_runs wr ON wr.id = pr.workflow_run_id "
            "JOIN phase_outputs po ON po.id = pr.reused_output_id "
            "WHERE po.project_id = ? AND wr.project_id <> ?",
            (pid, pid),
        )
        if crossing is not None and int(crossing["n"]):
            raise ProjectInUseError(
                f"project {project_id} has phase outputs reused by another "
                "project; refusing to delete"
            )

        # Our own pointers: cleared so phase_outputs can go before phase_runs.
        execute(
            self._con,
            "UPDATE phase_runs SET reused_output_id = NULL WHERE workflow_run_id IN "
            "(SELECT id FROM workflow_runs WHERE project_id = ?)",
            (pid,),
        )

        # 2. The RESTRICT chain, innermost first.
        for statement in (
            "DELETE FROM workflow_phase_invalidations WHERE project_id = ?",
            "DELETE FROM project_phase_state WHERE project_id = ?",
            "DELETE FROM phase_outputs WHERE project_id = ?",
            # Cascades phase_runs, task_runs, task_dependencies and
            # task_attempts.
            "DELETE FROM workflow_runs WHERE project_id = ?",
            "DELETE FROM incidents WHERE project_id = ?",
            "DELETE FROM cache_project_sources WHERE project_id = ?",
            # Assets cascade from their operation.
            "DELETE FROM ownership_transfer_operation WHERE project_id = ?",
            "DELETE FROM legacy_upload_mapping WHERE project_id = ?",
            "DELETE FROM project_layers_manifest WHERE project_id = ?",
            # Last of the children: workflow_runs.config_snapshot_id is a
            # RESTRICT reference into this table.
            "DELETE FROM project_config_snapshot WHERE project_id = ?",
        ):
            execute(self._con, statement, (pid,))


def _to_project(row: Any) -> ProjectRecord:
    # `origin_template_id` is read only if the caller's SELECT asked for it.
    # Several do not — they want the identity row and nothing else — and
    # `sqlite3.Row` raises IndexError rather than returning None for a column
    # that was never fetched.
    return ProjectRecord(
        id=ProjectId(row["id"]),
        codename=row["codename"],
        name=row["name"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
        owner_id=row["owner_id"],
        origin_template_id=(
            row["origin_template_id"] if "origin_template_id" in row.keys() else None
        ),
    )


def _to_snapshot(row: Any) -> ConfigSnapshot:
    return ConfigSnapshot(
        id=ConfigSnapshotId(row["id"]),
        project_id=ProjectId(row["project_id"]),
        config_version=int(row["config_version"]),
        config_hash=row["config_hash"],
        config_json=row["config_json"],
        resolved_sources_json=row["resolved_sources_json"],
        source=row["source"],
        code_version=row["code_version"],
        created_by=row["created_by"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
    )


__all__ = ["SqliteProjectConfigRepository"]
