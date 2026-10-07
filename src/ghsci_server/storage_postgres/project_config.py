"""Postgres ``ProjectConfigRepository`` — ``projects`` + ``project_config_snapshot``.

Two things about JSON are worth stating before the code, because both look like
divergence and neither is:

``config_json`` and ``resolved_sources_json`` are ``str`` on the port but JSONB in
the column, so what comes back out is JSONB's normalisation of what went in, not
the byte-identical canonical text DuckDB returns. That is safe, and checked
rather than assumed: ``config_hash`` is computed by ``hash_project_config`` from
the pydantic model and never from stored text, and every consumer of these two
fields calls ``json.loads`` on them (``settings/draft.py``,
``settings/serialization.py``, ``auth/migrate_uploads.py``,
``workflow/phase_thunks.py``). Nothing compares or re-hashes the string.

``create_snapshot`` therefore returns the row as READ BACK rather than the
in-memory canonical string the baseline returns. Otherwise the same adapter would
hand out canonical text from ``create_snapshot`` and normalised text from
``get_snapshot`` for one row, which is a difference a caller could see.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from ghsci.catalog.resolution import hash_project_config, resolve_project_sources_json
from ghsci.settings import ProjectConfig
from ghsci.settings.draft import normalize_draft
from ghsci.storage.codenames import free_codename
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
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._partitions import (
    create_project_partitions,
)
from ghsci_server.storage_postgres._rows import dict_cursor

_PROJECT_COLUMNS = "id, codename, name, created_at, owner_id, origin_template_id"
_SNAPSHOT_COLUMNS = (
    "id, project_id, config_version, config_hash, config_json, "
    "resolved_sources_json, source, code_version, created_by, created_at"
)


def _project(d: dict[str, Any]) -> ProjectRecord:
    return ProjectRecord(
        id=ProjectId(d["id"]),
        codename=d["codename"],
        name=d["name"],
        created_at=d["created_at"],
        owner_id=d["owner_id"],
        origin_template_id=d.get("origin_template_id"),
    )


def _snapshot(d: dict[str, Any]) -> ConfigSnapshot:
    return ConfigSnapshot(
        id=ConfigSnapshotId(d["id"]),
        project_id=ProjectId(d["project_id"]),
        config_version=d["config_version"],
        config_hash=d["config_hash"],
        config_json=json.dumps(d["config_json"]),
        resolved_sources_json=json.dumps(d["resolved_sources_json"]),
        source=d["source"],
        code_version=d["code_version"],
        created_by=d["created_by"],
        created_at=d["created_at"],
    )


class PostgresProjectConfigRepository:
    def __init__(self, connections: PostgresConnections) -> None:
        self._connections = connections

    # --- helpers ----------------------------------------------------

    def _get_project_record(self, project_id: ProjectId) -> ProjectRecord | None:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_PROJECT_COLUMNS} FROM projects WHERE id = %s", (project_id,)
            )
            row = cur.fetchone()
        return None if row is None else _project(row)

    def _codename_taken_by_other(
        self,
        conn: Any,
        codename: str,
        project_id: ProjectId,
        owner_id: str | None,
    ) -> bool:
        """True when a DIFFERENT project OF THE SAME OWNER already holds
        ``codename``. The single audit point for codename-collision decisions.

        The baseline writes ``owner_id IS NOT DISTINCT FROM ?`` to make two
        unowned rows collide, since ``NULL = NULL`` is NULL. Correct, and on
        Postgres it also cannot use an index: the planner has no index strategy
        for ``IS NOT DISTINCT FROM``. ``COALESCE(owner_id, '')`` says exactly the
        same thing about the data AND is the expression ``ux_projects_owner_codename``
        is built on, so this predicate matches that index rather than scanning
        every project on the server.

        Takes the connection because every caller runs it inside the transaction
        that acts on the answer — a check on a pooled connection of its own is a
        different snapshot from the INSERT that follows it.
        """
        row = conn.execute(
            "SELECT 1 FROM projects WHERE codename = %s AND id <> %s "
            "AND COALESCE(owner_id, '') = COALESCE(%s, '')",
            (codename, project_id, owner_id),
        ).fetchone()
        return row is not None

    def _lock_codename_namespace(self, conn: Any, owner_id: str | None) -> None:
        """Serialise codename allocation for one owner's namespace.

        Transaction-scoped advisory lock, keyed by deployment schema + owner:
        released at commit, so the next allocator reads the winner's committed
        row and picks the next free suffix instead of the same one.
        """
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended("
            "current_schema() || ':codename:' || COALESCE(%s, ''), 0))",
            (owner_id,),
        )

    # --- protocol ---------------------------------------------------

    def save_intent(
        self, project_id: ProjectId, config: ProjectConfig
    ) -> ProjectRecord:
        now = datetime.now(UTC)
        with self._connections.connection() as conn, conn.transaction():
            with dict_cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_PROJECT_COLUMNS} FROM projects WHERE id = %s FOR UPDATE",
                    (project_id,),
                )
                found = cur.fetchone()
            existing = None if found is None else _project(found)

            if existing is None:
                # Apply is the COMMITTED path: a codename is a meaningful,
                # immutable identity here (unlike the permissive draft, which
                # uniquifies). A collision is a typed 409, not a raw UNIQUE 500.
                # The INSERT stamps no owner, so the namespace to check is the
                # unowned one — the same namespace the row lands in.
                if self._codename_taken_by_other(
                    conn, config.codename, project_id, None
                ):
                    raise codename_conflict(config.codename)
                conn.execute(
                    "INSERT INTO projects (id, codename, name, created_at) "
                    "VALUES (%s, %s, %s, %s)",
                    (project_id, config.codename, config.name, now),
                )
                # Before any curated row can exist for this project. A row that
                # reaches the DEFAULT partition first would make the project's
                # own partition impossible to create afterwards (0011).
                create_project_partitions(conn, project_id)
                return ProjectRecord(
                    id=project_id,
                    codename=config.codename,
                    name=config.name,
                    created_at=now,
                )

            # Unchanged: nothing to write. The baseline skips this UPDATE
            # because DuckDB blocks UPDATE on a parent referenced by
            # project_config_snapshot.project_id. That reason does not apply
            # here — the skip stays because the RESULT is the same either way
            # and codename/name are immutable post-creation in v1.
            if existing.codename == config.codename and existing.name == config.name:
                return existing
            if config.codename != existing.codename and self._codename_taken_by_other(
                conn, config.codename, project_id, existing.owner_id
            ):
                raise codename_conflict(config.codename)
            conn.execute(
                "UPDATE projects SET codename = %s, name = %s WHERE id = %s",
                (config.codename, config.name, project_id),
            )
            return existing.model_copy(
                update={"codename": config.codename, "name": config.name}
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
        canonical_json, config_hash = hash_project_config(config)
        resolved_sources_json = resolve_project_sources_json(config)

        with self._connections.connection() as conn, conn.transaction():
            # FOR UPDATE, not a bare existence probe: the row lock serialises
            # every snapshot writer for this project, so two concurrent
            # snapshots with DIFFERENT hashes cannot read the same
            # MAX(config_version). The lock costs nothing extra — the probe
            # already read the row.
            if (
                conn.execute(
                    "SELECT 1 FROM projects WHERE id = %s FOR UPDATE",
                    (project_id,),
                ).fetchone()
                is None
            ):
                raise UnknownProjectError(str(project_id))

            # Idempotency on (project_id, config_hash) in ONE statement. The
            # baseline SELECTs, then INSERTs if it found nothing, which is only
            # sound while one writer is in the database: two applies of the same
            # config both see no row and both insert. ON CONFLICT makes the
            # index the arbiter, and the version number is computed inside the
            # same statement so it cannot be read stale either.
            #
            # The retry exists for the version constraint
            # (ux_project_config_snapshot_version), not the hash one: with the
            # row lock above it is a backstop expected never to fire. Each
            # attempt runs in a SAVEPOINT (`conn.transaction()`), because a
            # UniqueViolation aborts the enclosing transaction and a bare
            # retry would raise InFailedSqlTransaction.
            for attempt in range(3):
                try:
                    with conn.transaction(), dict_cursor(conn) as cur:
                        cur.execute(
                            "INSERT INTO project_config_snapshot (id, "
                            "project_id, config_version, config_hash, "
                            "config_json, resolved_sources_json, source, "
                            "code_version, created_by, created_at) "
                            "SELECT %s, %s, "
                            "COALESCE(MAX(config_version), 0) + 1, "
                            "%s, %s, %s, %s, %s, %s, %s "
                            "FROM project_config_snapshot WHERE project_id = %s "
                            "ON CONFLICT (project_id, config_hash) DO NOTHING "
                            f"RETURNING {_SNAPSHOT_COLUMNS}",
                            (
                                new_row_id(),
                                project_id,
                                config_hash,
                                Jsonb(json.loads(canonical_json)),
                                Jsonb(json.loads(resolved_sources_json)),
                                source,
                                code_version,
                                created_by,
                                datetime.now(UTC),
                                project_id,
                            ),
                        )
                        inserted = cur.fetchone()
                    break
                except UniqueViolation as exc:
                    if (
                        exc.diag.constraint_name != "ux_project_config_snapshot_version"
                        or attempt == 2
                    ):
                        raise
            if inserted is not None:
                return _snapshot(inserted)
            # DO NOTHING fired: the row already exists, which is the
            # idempotent case the port promises to return rather than raise.
            with dict_cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_SNAPSHOT_COLUMNS} FROM project_config_snapshot "
                    "WHERE project_id = %s AND config_hash = %s",
                    (project_id, config_hash),
                )
                existing = cur.fetchone()
        assert existing is not None, "ON CONFLICT fired, so the row exists"
        return _snapshot(existing)

    def get_project(self, project_id: ProjectId) -> ProjectRecord:
        record = self._get_project_record(project_id)
        if record is None:
            raise UnknownProjectError(str(project_id))
        return record

    def list_projects(self) -> list[ProjectRecord]:
        return self._projects(
            f"SELECT {_PROJECT_COLUMNS} FROM projects ORDER BY created_at DESC", ()
        )

    def list_projects_for_owner(self, owner_id: str) -> list[ProjectRecord]:
        # Owner scoping in the QUERY: records the caller may not see never leave
        # storage, rather than being loaded and filtered in the route.
        return self._projects(
            f"SELECT {_PROJECT_COLUMNS} FROM projects WHERE owner_id = %s "
            "ORDER BY created_at DESC",
            (owner_id,),
        )

    def adopt_unowned_projects(
        self, owner_id: str, *, except_codenames: frozenset[str]
    ) -> int:
        # One statement. The baseline counts first and then updates, because it
        # cannot trust a DuckDB rowcount; psycopg reports it.
        with self._connections.connection() as conn:
            cur = conn.execute(
                "UPDATE projects SET owner_id = %s "
                "WHERE owner_id IS NULL AND codename <> ALL(%s)",
                (owner_id, sorted(except_codenames)),
            )
            return cur.rowcount

    def delete_project_if_present(self, project_id: ProjectId) -> bool:
        """``delete_project`` where an absent project is success, not a 404.

        Every stage of a resumable deletion must re-run cleanly and the
        authoritative row is the first thing removed, so on a retry "already
        gone" is the normal case.
        """
        with self._connections.connection() as conn, conn.transaction():
            return self._delete(conn, project_id)

    def delete_project(self, project_id: ProjectId) -> None:
        with self._connections.connection() as conn, conn.transaction():
            if not self._delete(conn, project_id):
                raise UnknownProjectError(str(project_id))

    def transfer_owner_and_draft(
        self, project_id: ProjectId, *, owner_id: str, config: dict[str, object]
    ) -> None:
        """Publish the transfer's authority and its rewritten paths as one
        commit. Two writes would let a destination-codename conflict on the
        second leave the source owner's project pointing outside its sandbox."""
        with self._connections.connection() as conn, conn.transaction():
            with dict_cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_PROJECT_COLUMNS} FROM projects WHERE id = %s FOR UPDATE",
                    (project_id,),
                )
                found = cur.fetchone()
            if found is None:
                raise UnknownProjectError(str(project_id))
            try:
                conn.execute(
                    "UPDATE projects SET owner_id = %s, draft_config_json = %s "
                    "WHERE id = %s",
                    (owner_id, Jsonb(config), project_id),
                )
            except UniqueViolation as exc:
                # The owner-scoped unique index is the final race arbiter. The
                # whole transaction rolls back, including the path rewrite.
                raise codename_conflict(found["codename"]) from exc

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
        """The project and its instantiation record as ONE unit — a crash
        between them would leave a project no replay can find, so the client's
        retry would create a second one.

        The codename is uniquified WITHIN this owner: a user instantiating the
        same template twice legitimately wants two projects and never chose the
        codename, so refusing the second would be a 409 they cannot act on. The
        assigned codename goes into the draft as well as the column — a row and
        draft that disagree make the project permanently unrunnable at apply.
        """
        now = datetime.now(UTC)
        with self._connections.connection() as conn, conn.transaction():
            # `free_codename` is a read-then-insert with nothing to lock (the
            # row does not exist yet), so N concurrent creations for one owner
            # all read the same committed state, all pick the same free name,
            # and lose one round per retry — a thundering herd 3 attempts
            # cannot outlast. The owner-namespace advisory lock serialises
            # allocation instead (released at commit, so each waiter sees the
            # winner's row); the savepoint retry stays as the backstop and
            # `ux_projects_owner_codename` stays the final arbiter.
            self._lock_codename_namespace(conn, owner_id)
            for attempt in range(3):
                assigned = free_codename(
                    codename,
                    is_taken=lambda c: self._codename_taken_by_other(
                        conn, c, project_id, owner_id
                    ),
                )
                try:
                    with conn.transaction():
                        conn.execute(
                            "INSERT INTO projects (id, codename, name, "
                            "created_at, owner_id, draft_config_json, "
                            "origin_template_id, origin_template_version, "
                            "origin_template_hash, creation_idempotency_key, "
                            "creation_request_fingerprint) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                            (
                                project_id,
                                assigned,
                                name,
                                now,
                                owner_id,
                                Jsonb({**config, "codename": assigned}),
                                origin.template_id,
                                origin.template_version,
                                origin.template_hash,
                                origin.idempotency_key,
                                origin.request_fingerprint,
                            ),
                        )
                        # Same rule as the other create path: partitions
                        # exist before the project's first curated row.
                        create_project_partitions(conn, project_id)
                    break
                except UniqueViolation as exc:
                    # Only the codename index means "pick another name". Any
                    # other unique constraint (the id primary key, the
                    # idempotency index) is a different error and propagates
                    # untranslated.
                    if exc.diag.constraint_name != "ux_projects_owner_codename":
                        raise
                    if attempt == 2:
                        raise codename_conflict(assigned) from exc
        return ProjectRecord(
            id=project_id,
            codename=assigned,
            name=name,
            created_at=now,
            owner_id=owner_id,
            origin_template_id=origin.template_id,
        )

    def find_instantiation(
        self, owner_id: str, idempotency_key: str
    ) -> InstantiatedProject | None:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_PROJECT_COLUMNS}, origin_template_version, "
                "origin_template_hash, creation_idempotency_key, "
                "creation_request_fingerprint FROM projects "
                "WHERE owner_id = %s AND creation_idempotency_key = %s",
                (owner_id, idempotency_key),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return InstantiatedProject(
            record=_project(row),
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
        # ORDER BY so a database already holding several — rows predating the
        # one-per-owner rule, or two racing requests that both passed the check
        # — resolves to the SAME project every call.
        rows = self._projects(
            f"SELECT {_PROJECT_COLUMNS} FROM projects "
            "WHERE owner_id = %s AND origin_template_id = %s "
            "ORDER BY created_at, id LIMIT 1",
            (owner_id, template_id),
        )
        return rows[0] if rows else None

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
        now = datetime.now(UTC)
        with self._connections.connection() as conn, conn.transaction():
            with dict_cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_PROJECT_COLUMNS} FROM projects WHERE id = %s FOR UPDATE",
                    (project_id,),
                )
                found = cur.fetchone()
            existing = None if found is None else _project(found)

            if existing is None and not create_if_absent:
                # Update-only unless the caller is explicitly creating. Absent
                # this gate a draft written against a deleted project recreates
                # it from whatever the client held — which is how a stale resume
                # pointer resurrected itself as a blank "Untitled project".
                raise NotFoundError(str(project_id))

            if existing is None:
                # Creation must not fail on a name clash: several blank projects
                # share the default codename. Uniquify instead. NOTE the FOR
                # UPDATE above locked NOTHING on this path — the row does not
                # exist — so `free_codename`'s read-then-insert is unprotected.
                # The owner-namespace advisory lock serialises concurrent
                # creations (see `create_from_template` for the thundering-herd
                # reasoning); the savepoint retry is the backstop and
                # `ux_projects_owner_codename` the final arbiter.
                self._lock_codename_namespace(conn, owner_id)
                for attempt in range(3):
                    assigned = free_codename(
                        codename,
                        is_taken=lambda c: self._codename_taken_by_other(
                            conn, c, project_id, owner_id
                        ),
                    )
                    payload = (
                        config
                        if assigned == codename
                        else {
                            **config,
                            "codename": assigned,
                        }
                    )
                    try:
                        # owner_id is stamped on INSERT only: never rewritten
                        # by a later autosave, so ownership cannot be silently
                        # reassigned through the draft path.
                        with conn.transaction():
                            conn.execute(
                                "INSERT INTO projects (id, codename, name, "
                                "created_at, draft_config_json, owner_id) "
                                "VALUES (%s, %s, %s, %s, %s, %s)",
                                (
                                    project_id,
                                    assigned,
                                    name,
                                    now,
                                    Jsonb(payload),
                                    owner_id,
                                ),
                            )
                            # Same rule as the apply and template paths: a
                            # draft becomes a runnable project without another
                            # INSERT here, so its partitions must exist before
                            # its first curated row can reach DEFAULT (0011).
                            create_project_partitions(conn, project_id)
                        break
                    except UniqueViolation as exc:
                        # Only the codename index means "pick another name";
                        # any other unique constraint propagates untranslated.
                        if exc.diag.constraint_name != "ux_projects_owner_codename":
                            raise
                        if attempt == 2:
                            raise codename_conflict(assigned) from exc
                return ProjectRecord(
                    id=project_id,
                    codename=assigned,
                    name=name,
                    created_at=now,
                    owner_id=owner_id,
                )

            # Authoring phase: name and config are freely editable. A permissive
            # autosave must never fail on a clash with another of this owner's
            # projects, so a changed codename is adopted only when free —
            # otherwise the existing one is kept and the draft is rewritten to
            # match, because a row and draft that diverge make the project
            # permanently unrunnable.
            new_codename = codename
            payload = config
            if codename != existing.codename and self._codename_taken_by_other(
                conn, codename, project_id, existing.owner_id
            ):
                new_codename = existing.codename
                # The draft carries the codename the row KEPT, never the
                # clashing one the caller sent. Both adapters used to store
                # the request verbatim here — pinned by a legacy contract
                # test — which left row and draft permanently disagreeing,
                # and the apply path refuses that divergence on every later
                # run with an "already exists" error naming a codename the
                # user never chose.
                payload = {**config, "codename": new_codename}
            conn.execute(
                "UPDATE projects SET codename = %s, name = %s, "
                "draft_config_json = %s WHERE id = %s",
                (new_codename, name, Jsonb(payload), project_id),
            )
            return existing.model_copy(update={"codename": new_codename, "name": name})

    def get_draft(self, project_id: ProjectId) -> dict[str, object] | None:
        with self._connections.connection() as conn:
            row = conn.execute(
                "SELECT draft_config_json FROM projects WHERE id = %s", (project_id,)
            ).fetchone()
        if row is None or row[0] is None:
            return None
        parsed: dict[str, object] = row[0]
        return normalize_draft(parsed)

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> ConfigSnapshot:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SNAPSHOT_COLUMNS} FROM project_config_snapshot "
                "WHERE id = %s",
                (snapshot_id,),
            )
            row = cur.fetchone()
        if row is None:
            raise UnknownSnapshotError(str(snapshot_id))
        return _snapshot(row)

    def list_snapshots(self, project_id: ProjectId) -> list[ConfigSnapshot]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SNAPSHOT_COLUMNS} FROM project_config_snapshot "
                "WHERE project_id = %s ORDER BY created_at DESC, config_version DESC",
                (project_id,),
            )
            return [_snapshot(r) for r in cur.fetchall()]

    # --- internals --------------------------------------------------

    def _projects(self, query: str, params: tuple[Any, ...]) -> list[ProjectRecord]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query, params)
            return [_project(r) for r in cur.fetchall()]

    def _delete(self, conn: Any, project_id: ProjectId) -> bool:
        """Both DELETEs in ONE transaction.

        The baseline splits this across two committed transactions and says why:
        `runs.config_snapshot_id` is a real FK and DuckDB v1.x rejects a parent
        DELETE even when the child rows went in the same transaction. Postgres
        checks the constraint against the transaction's own view, so the split
        is unnecessary. The caller still deletes runs first — that is the port's
        contract, not an engine workaround.
        """
        conn.execute(
            "DELETE FROM project_config_snapshot WHERE project_id = %s", (project_id,)
        )
        cur = conn.execute("DELETE FROM projects WHERE id = %s", (project_id,))
        return bool(cur.rowcount)


__all__ = ["PostgresProjectConfigRepository"]
