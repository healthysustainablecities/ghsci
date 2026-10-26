"""DuckDB-backed ``ProjectConfigRepository``.

The ``ProjectConfigRepository`` implementation against a DuckDB
connection. Used by the global-tier DuckdbBackend when
``DeploymentConfig.storage.backend == 'duckdb'``.

Resolution behavior (freezing resolved sources at snapshot time) is
delegated to the shared ``ghsci.catalog.resolution.resolve_source_selection``
helper, so snapshot content is stable byte-for-byte across processes.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import duckdb

from ghsci.catalog.resolution import (
    hash_project_config,
    resolve_project_sources_json,
)
from ghsci.settings import ProjectConfig
from ghsci.settings.draft import normalize_draft
from ghsci.storage.codenames import free_codename
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import NotFoundError, codename_conflict
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, new_row_id
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    InstantiatedProject,
    ProjectRecord,
    SnapshotSource,
    TemplateOrigin,
    UnknownProjectError,
    UnknownSnapshotError,
)


class DuckdbProjectConfigRepository:
    """``projects`` + ``project_config_snapshot`` adapter against DuckDB."""

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    # --- Helpers ----------------------------------------------------

    def _get_project_record(self, project_id: ProjectId) -> ProjectRecord | None:
        # This path is hit concurrently (the map viewport fires many tile
        # requests, each validating the project). ``self._con`` is a
        # ``ThreadSafeConnection`` (per-thread cursor + serialization), so the
        # read is safe with no per-call cursor.
        row = self._con.execute(
            "SELECT id, codename, name, created_at, owner_id "
            "FROM projects WHERE id = ?",
            [str(project_id)],
        ).fetchone()
        if row is None:
            return None
        return ProjectRecord(
            id=ProjectId(row[0]),
            codename=row[1],
            name=row[2],
            created_at=row[3],
            owner_id=row[4],
        )

    def _codename_taken_by_other(
        self, codename: str, project_id: ProjectId, owner_id: str | None
    ) -> bool:
        """True when a DIFFERENT project **of the same owner** already holds
        ``codename``. The single audit point for codename-collision decisions.

        Owner-scoped since 21_MULTI_USER.md §6.3: codenames are unique per
        owner, not globally, so two users may each hold ``las-palmas``. Passing
        the owner is not optional — a check that ignored it would still refuse
        the second user, and the caller would rename them to ``las-palmas_2``
        over a project they cannot see.

        ``IS NOT DISTINCT FROM`` rather than ``=``: unowned legacy rows have a
        NULL owner, and ``NULL = NULL`` is NULL, so an equality test would find
        no collision among them and let two share a codename. The SQLite
        adapter spells the same thing ``IS``.
        """
        return (
            self._con.execute(
                "SELECT 1 FROM projects WHERE codename = ? AND id <> ? "
                "AND owner_id IS NOT DISTINCT FROM ?",
                [codename, str(project_id), owner_id],
            ).fetchone()
            is not None
        )

    def _next_version(self, project_id: ProjectId) -> int:
        row = self._con.execute(
            "SELECT COALESCE(MAX(config_version), 0) FROM project_config_snapshot "
            "WHERE project_id = ?",
            [str(project_id)],
        ).fetchone()
        prior = int(row[0]) if row else 0
        return prior + 1

    # --- Protocol methods ------------------------------------------

    def save_intent(
        self, project_id: ProjectId, config: ProjectConfig
    ) -> ProjectRecord:
        existing = self._get_project_record(project_id)
        now = datetime.now(UTC)
        if existing is None:
            # Apply is the COMMITTED path: a codename is a meaningful, immutable
            # identity here (unlike the permissive draft, which uniquifies). A
            # collision with another project is a typed 409, not a raw DuckDB
            # UNIQUE 500 — and inside ``open_apply_atomic`` the raise rolls back
            # the whole apply (no orphan project/snapshot/run).
            # The INSERT below stamps no owner, so the collision to check for
            # is one in the unowned namespace — the same namespace the row
            # lands in.
            if self._codename_taken_by_other(config.codename, project_id, None):
                raise codename_conflict(config.codename)
            self._con.execute(
                "INSERT INTO projects (id, codename, name, created_at) "
                "VALUES (?, ?, ?, ?)",
                [str(project_id), config.codename, config.name, now],
            )
            return ProjectRecord(
                id=project_id,
                codename=config.codename,
                name=config.name,
                created_at=now,
            )
        # Skip the UPDATE when nothing actually changes. DuckDB v1.x
        # blocks UPDATE on FK-referenced parents, and ``projects``
        # is referenced by ``project_config_snapshot.project_id`` as
        # soon as a snapshot exists — even though we're not changing
        # ``id`` here, the row is locked to UPDATE entirely. (Same
        # pattern the run/task migrations 0002 documents.) Skipping
        # the no-op UPDATE preserves DuckDB compatibility AND
        # matches the architecture's intent: project codename/name
        # are immutable post-creation in v1.
        if existing.codename == config.codename and existing.name == config.name:
            return existing
        if config.codename != existing.codename and self._codename_taken_by_other(
            config.codename, project_id, existing.owner_id
        ):
            raise codename_conflict(config.codename)
        self._con.execute(
            "UPDATE projects SET codename = ?, name = ? WHERE id = ?",
            [config.codename, config.name, str(project_id)],
        )
        return existing.model_copy(
            update={"codename": config.codename, "name": config.name}
        )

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
        """Authoritative tier. One transaction, so a replay can always find it.

        The codename is uniquified **within this owner**. A user instantiating
        the same template twice legitimately wants two projects, and they never
        chose the codename, so refusing the second would be a 409 they cannot
        act on. Owner scoping is what keeps the suffix rare: it now means "you
        already have one of these", not "somebody you cannot see does".

        The assigned codename is written into the draft as well as the column —
        a row and draft that disagree make the project permanently unrunnable
        at apply.
        """

        now = datetime.now(UTC)
        with atomic(self._con):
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
                [
                    str(project_id),
                    codename,
                    name,
                    now,
                    owner_id,
                    json.dumps(config),
                    origin.template_id,
                    origin.template_version,
                    origin.template_hash,
                    origin.idempotency_key,
                    origin.request_fingerprint,
                ],
            )
        return ProjectRecord(
            id=project_id,
            codename=codename,
            name=name,
            created_at=now,
            owner_id=owner_id,
        )

    def find_instantiation(
        self, owner_id: str, idempotency_key: str
    ) -> InstantiatedProject | None:
        row = self._con.execute(
            "SELECT id, codename, name, created_at, owner_id, origin_template_id, "
            "origin_template_version, origin_template_hash, "
            "creation_idempotency_key, creation_request_fingerprint "
            "FROM projects WHERE owner_id = ? AND creation_idempotency_key = ?",
            [owner_id, idempotency_key],
        ).fetchone()
        if row is None:
            return None
        return InstantiatedProject(
            record=ProjectRecord(
                id=ProjectId(row[0]),
                codename=row[1],
                name=row[2],
                created_at=row[3],
                owner_id=row[4],
            ),
            origin=TemplateOrigin(
                template_id=row[5],
                template_version=row[6],
                template_hash=row[7],
                idempotency_key=row[8],
                request_fingerprint=row[9],
            ),
        )

    def find_project_from_template(
        self, owner_id: str, template_id: str
    ) -> ProjectRecord | None:
        # ORDER BY created_at so a database that already holds several (rows
        # predating the one-per-owner rule, or two racing requests that both
        # passed the check) resolves to the SAME project every call rather than
        # whichever DuckDB happens to hand back first.
        row = self._con.execute(
            "SELECT id, codename, name, created_at, owner_id FROM projects "
            "WHERE owner_id = ? AND origin_template_id = ? "
            "ORDER BY created_at, id LIMIT 1",
            [owner_id, template_id],
        ).fetchone()
        if row is None:
            return None
        return ProjectRecord(
            id=ProjectId(row[0]),
            codename=row[1],
            name=row[2],
            created_at=row[3],
            owner_id=row[4],
        )

    def create_snapshot(
        self,
        project_id: ProjectId,
        config: ProjectConfig,
        *,
        source: SnapshotSource,
        code_version: str,
        created_by: str | None = None,
    ) -> ConfigSnapshot:
        if self._get_project_record(project_id) is None:
            raise UnknownProjectError(str(project_id))

        canonical_json, config_hash = hash_project_config(config)

        # Idempotency on (project_id, config_hash) — return the prior row.
        existing = self._con.execute(
            "SELECT id FROM project_config_snapshot "
            "WHERE project_id = ? AND config_hash = ?",
            [str(project_id), config_hash],
        ).fetchone()
        if existing is not None:
            return self.get_snapshot(ConfigSnapshotId(existing[0]))

        resolved_sources_json = resolve_project_sources_json(config)
        version = self._next_version(project_id)
        snapshot_id = ConfigSnapshotId(new_row_id())
        now = datetime.now(UTC)

        self._con.execute(
            "INSERT INTO project_config_snapshot "
            "(id, project_id, config_version, config_hash, "
            " config_json, resolved_sources_json, "
            " source, code_version, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                str(snapshot_id),
                str(project_id),
                version,
                config_hash,
                canonical_json,
                resolved_sources_json,
                source,
                code_version,
                created_by,
                now,
            ],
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
        record = self._get_project_record(project_id)
        if record is None:
            raise UnknownProjectError(str(project_id))
        return record

    def list_projects(self) -> list[ProjectRecord]:
        rows = self._con.execute(
            "SELECT id, codename, name, created_at, owner_id, origin_template_id "
            "FROM projects ORDER BY created_at DESC"
        ).fetchall()
        return [
            ProjectRecord(
                id=ProjectId(r[0]),
                codename=r[1],
                name=r[2],
                created_at=r[3],
                owner_id=r[4],
                origin_template_id=r[5],
            )
            for r in rows
        ]

    def list_projects_for_owner(self, owner_id: str) -> list[ProjectRecord]:
        # Owner scoping in the QUERY (21_MULTI_USER.md §5.1): records the caller
        # may not see never leave storage, rather than being loaded and filtered
        # in the route.
        rows = self._con.execute(
            "SELECT id, codename, name, created_at, owner_id, origin_template_id "
            "FROM projects WHERE owner_id = ? ORDER BY created_at DESC",
            [owner_id],
        ).fetchall()
        return [
            ProjectRecord(
                id=ProjectId(r[0]),
                codename=r[1],
                name=r[2],
                created_at=r[3],
                owner_id=r[4],
                origin_template_id=r[5],
            )
            for r in rows
        ]

    def adopt_unowned_projects(
        self, owner_id: str, *, except_codenames: frozenset[str]
    ) -> int:
        adoptable = "owner_id IS NULL AND codename NOT IN (SELECT unnest(?::VARCHAR[]))"
        excepted = sorted(except_codenames)
        with atomic(self._con):
            row = self._con.execute(
                f"SELECT COUNT(*) FROM projects WHERE {adoptable}",  # noqa: S608 - constant predicate
                [excepted],
            ).fetchone()
            before = 0 if row is None else int(row[0])
            self._con.execute(
                f"UPDATE projects SET owner_id = ? WHERE {adoptable}",  # noqa: S608 - constant predicate
                [owner_id, excepted],
            )
            return before

    def transfer_owner_and_draft(
        self,
        project_id: ProjectId,
        *,
        owner_id: str,
        config: dict[str, object],
    ) -> None:
        """Publish the transfer's authority + paths as one DuckDB commit."""

        with atomic(self._con):
            record = self._get_project_record(project_id)
            if record is None:
                raise UnknownProjectError(str(project_id))
            try:
                row = self._con.execute(
                    "UPDATE projects SET owner_id = ?, draft_config_json = ? "
                    "WHERE id = ? RETURNING id",
                    [owner_id, json.dumps(config), str(project_id)],
                ).fetchone()
            except duckdb.ConstraintException as exc:
                # The owner-scoped unique index is the final race arbiter. The
                # whole transaction rolls back, including the path rewrite.
                raise codename_conflict(record.codename) from exc
            if row is None:
                raise UnknownProjectError(str(project_id))

    def save_draft(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
        create_if_absent: bool = False,
        owner_id: str | None = None,
    ) -> ProjectRecord:
        existing = self._get_project_record(project_id)
        payload = json.dumps(config)
        now = datetime.now(UTC)
        if existing is None and not create_if_absent:
            # Update-only unless the caller is explicitly creating. Absent this
            # gate the save is an upsert for every writer, so a draft written
            # against a deleted project recreates it from whatever the client
            # happened to hold — which is how a stale resume pointer resurrected
            # itself as a blank "Untitled project", and how an autosave in a tab
            # left open across a delete undid that delete.
            raise NotFoundError(str(project_id))
        if existing is None:
            # A brand-new project: the codename column is UNIQUE, so a default
            # codename shared by several blank projects (``untitled-project``)
            # would 500 here. Uniquify instead — creation must not fail on a
            # name clash. ``atomic()`` serializes the check-then-insert across
            # the FastAPI threadpool (its process-wide lock) so two concurrent
            # creates can't both claim the same free candidate.
            with atomic(self._con):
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
                    payload = json.dumps({**config, "codename": assigned})
                codename = assigned
                # owner_id is stamped on INSERT only (21_MULTI_USER.md §5.1):
                # never rewritten by a later autosave, so ownership cannot be
                # silently reassigned through the draft path. In `disabled`
                # mode the route passes None (legacy unowned); in enforced mode
                # it always passes the authenticated user, so a create can
                # never mint an unowned — invisible — project.
                self._con.execute(
                    "INSERT INTO projects "
                    "(id, codename, name, created_at, draft_config_json, owner_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [str(project_id), codename, name, now, payload, owner_id],
                )
            return ProjectRecord(
                id=project_id,
                codename=codename,
                name=name,
                created_at=now,
                owner_id=owner_id,
            )
        # Authoring phase: name + config are freely editable. ``codename`` is
        # unique per owner, so a permissive draft autosave must NEVER 500 on a
        # clash with another of this owner's projects (the prior bug). Adopt a
        # *changed* codename only when it is free; otherwise keep the existing
        # one, and rewrite the draft to match below — the row and the draft
        # diverging is what makes a project permanently unrunnable. (Immutability
        # after the first snapshot is enforced in routes/projects.py apply
        # Phase 2a.)
        new_codename = codename
        if codename != existing.codename and self._codename_taken_by_other(
            codename, project_id, existing.owner_id
        ):
            new_codename = existing.codename
            # The rewrite the comment above promises: the draft must carry the
            # codename the row KEPT, not the clashing one the caller sent.
            # Storing the request verbatim made the two permanently disagree,
            # which the apply path refuses on every later run.
            payload = json.dumps({**config, "codename": new_codename})
        self._con.execute(
            "UPDATE projects SET codename = ?, name = ?, draft_config_json = ? "
            "WHERE id = ?",
            [new_codename, name, payload, str(project_id)],
        )
        return existing.model_copy(update={"codename": new_codename, "name": name})

    def get_draft(self, project_id: ProjectId) -> dict[str, object] | None:
        row = self._con.execute(
            "SELECT draft_config_json FROM projects WHERE id = ?",
            [str(project_id)],
        ).fetchone()
        if row is None or row[0] is None:
            return None
        parsed: dict[str, object] = json.loads(row[0])
        return normalize_draft(parsed)

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> ConfigSnapshot:
        row = self._con.execute(
            "SELECT id, project_id, config_version, config_hash, "
            " config_json, resolved_sources_json, "
            " source, code_version, created_by, created_at "
            "FROM project_config_snapshot WHERE id = ?",
            [str(snapshot_id)],
        ).fetchone()
        if row is None:
            raise UnknownSnapshotError(str(snapshot_id))
        return ConfigSnapshot(
            id=ConfigSnapshotId(row[0]),
            project_id=ProjectId(row[1]),
            config_version=row[2],
            config_hash=row[3],
            config_json=row[4],
            resolved_sources_json=row[5],
            source=row[6],
            code_version=row[7],
            created_by=row[8],
            created_at=row[9],
        )

    def list_snapshots(self, project_id: ProjectId) -> list[ConfigSnapshot]:
        rows = self._con.execute(
            "SELECT id, project_id, config_version, config_hash, "
            " config_json, resolved_sources_json, "
            " source, code_version, created_by, created_at "
            "FROM project_config_snapshot WHERE project_id = ? "
            "ORDER BY created_at DESC, config_version DESC",
            [str(project_id)],
        ).fetchall()
        return [
            ConfigSnapshot(
                id=ConfigSnapshotId(r[0]),
                project_id=ProjectId(r[1]),
                config_version=r[2],
                config_hash=r[3],
                config_json=r[4],
                resolved_sources_json=r[5],
                source=r[6],
                code_version=r[7],
                created_by=r[8],
                created_at=r[9],
            )
            for r in rows
        ]

    def delete_project(self, project_id: ProjectId) -> None:
        if self._get_project_record(project_id) is None:
            raise UnknownProjectError(str(project_id))
        # One transaction: ``project_config_snapshot.project_id`` is an
        # application-level reference (no SQL FK since the 0001 revision), and
        # no other table FKs either row, so both DELETEs commit or roll back
        # together. PRECONDITION: the caller (``DuckdbBackend.delete_project``)
        # has already deleted the project's ``runs`` rows in a *prior,
        # committed* transaction — ``runs.config_snapshot_id`` IS a real FK and
        # DuckDB v1.x rejects a parent DELETE even when the child rows were
        # deleted in the same transaction (verified empirically on 1.5.2).
        with atomic(self._con):
            self._con.execute(
                "DELETE FROM project_config_snapshot WHERE project_id = ?",
                [str(project_id)],
            )
            self._con.execute(
                "DELETE FROM projects WHERE id = ?",
                [str(project_id)],
            )

    def delete_project_if_present(self, project_id: ProjectId) -> bool:
        """``delete_project``, but an absent project is success.

        The resumable deletion service re-runs every stage after a crash, and
        the authoritative row is the FIRST thing a project deletion removes —
        so on a retry this is the normal case, not an error. ``delete_project``
        keeps raising because its port contract and 404 mapping depend on it.
        """

        if self._get_project_record(project_id) is None:
            return False
        self.delete_project(project_id)
        return True


__all__ = ["DuckdbProjectConfigRepository"]
