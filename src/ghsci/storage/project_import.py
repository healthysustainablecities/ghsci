"""Copy the global store's projects into the control plane, once (spec D7).

Until this release the global store (DuckDB ``global.duckdb`` or Postgres) was
the truth for projects, drafts and snapshots, and the plane held a lazy mirror
of the projects that ran. The first process to open the plane imports
everything in ONE plane transaction, marker included:

* all or nothing — an interrupted or failing import leaves the plane as it was
  and no marker, so the next process redoes it;
* fails closed — the error propagates and the process does not start, because
  an empty plane would read as "every project is gone";
* the global values win over a mirrored row (owner, draft, codename, origin,
  idempotency key and fingerprint);
* snapshots are inserted by id when absent (workflow rows reference them);
* plane rows the global store does not have are removed with their cascade:
  they are mirror leftovers of deletions that stopped before ``control_records``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ghsci.storage.sqlite._serde import to_json_text, to_timestamp_text, to_uuid_text
from ghsci.storage.sqlite.transaction import atomic, fetch_all, fetch_one

if TYPE_CHECKING:
    from ghsci.storage.interfaces.backend import GlobalBackend
    from ghsci.storage.sqlite.backend import SqliteControlPlane

MARKER = "global_projects"


def global_projects_imported(plane: SqliteControlPlane) -> bool:
    """Whether the import has committed on ``plane``."""

    con = plane._con  # noqa: SLF001 - the import is plane-internal schema work
    return (
        fetch_one(con, "SELECT 1 FROM control_plane_import WHERE name = ?", (MARKER,))
        is not None
    )


def import_global_projects(backend: GlobalBackend, plane: SqliteControlPlane) -> int:
    """Import every global project into ``plane``; return how many.

    A no-op returning 0 once the marker is set. ``backend`` must see every
    principal's projects: on Postgres, pass the maintenance backend.
    """

    if global_projects_imported(plane):
        return 0
    con = plane._con  # noqa: SLF001 - see global_projects_imported
    with atomic(con):
        # Re-checked and exported under BEGIN IMMEDIATE's write lock: a second
        # process that waited on a concurrent first open must find the marker,
        # not replay a stale export over the rows the first one imported.
        if global_projects_imported(plane):
            return 0
        exports = backend.export_projects()
        exported = {to_uuid_text(e.record.id) for e in exports}
        for row in fetch_all(con, "SELECT id FROM projects"):
            if row["id"] not in exported:
                plane.delete_project_records(row["id"])
        # SQLite checks a unique index per statement, not at commit: park every
        # surviving row on a codename and key nobody holds, so codenames that
        # swap between two projects never meet mid-import.
        con.execute(
            "UPDATE projects SET codename = 'import:' || id, "
            "creation_idempotency_key = NULL"
        )
        for export in exports:
            record, origin = export.record, export.origin
            con.execute(
                "INSERT INTO projects (id, codename, name, created_at, owner_id, "
                "draft_config_json, origin_template_id, origin_template_version, "
                "origin_template_hash, creation_idempotency_key, "
                "creation_request_fingerprint) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET codename = excluded.codename, "
                "name = excluded.name, created_at = excluded.created_at, "
                "owner_id = excluded.owner_id, "
                "draft_config_json = excluded.draft_config_json, "
                "origin_template_id = excluded.origin_template_id, "
                "origin_template_version = excluded.origin_template_version, "
                "origin_template_hash = excluded.origin_template_hash, "
                "creation_idempotency_key = excluded.creation_idempotency_key, "
                "creation_request_fingerprint = "
                "excluded.creation_request_fingerprint",
                (
                    to_uuid_text(record.id),
                    record.codename,
                    record.name,
                    to_timestamp_text(record.created_at),
                    record.owner_id,
                    to_json_text(export.draft),
                    origin.template_id if origin else None,
                    origin.template_version if origin else None,
                    origin.template_hash if origin else None,
                    export.creation_idempotency_key,
                    export.creation_request_fingerprint,
                ),
            )
            for s in export.snapshots:
                try:
                    con.execute(
                        "INSERT INTO project_config_snapshot (id, project_id, "
                        "config_version, config_hash, config_json, "
                        "resolved_sources_json, source, code_version, "
                        "created_by, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(id) DO NOTHING",
                        (
                            to_uuid_text(s.id),
                            to_uuid_text(s.project_id),
                            s.config_version,
                            s.config_hash,
                            to_json_text(json.loads(s.config_json)),
                            to_json_text(json.loads(s.resolved_sources_json)),
                            s.source,
                            s.code_version,
                            s.created_by,
                            to_timestamp_text(s.created_at),
                        ),
                    )
                except Exception as exc:
                    exc.add_note(f"importing snapshot {s.id} of project {record.id}")
                    raise
        con.execute(
            "INSERT INTO control_plane_import (name, completed_at) VALUES (?, ?)",
            (MARKER, to_timestamp_text(datetime.now(UTC))),
        )
    return len(exports)


__all__ = ["MARKER", "global_projects_imported", "import_global_projects"]
