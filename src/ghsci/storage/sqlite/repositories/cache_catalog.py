"""SQLite cache catalog and cross-process lease repository."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ghsci._hashing import tagged_digest
from ghsci.storage.interfaces.cache_catalog import (
    CacheArtifactMember,
    CacheArtifactRecord,
    CacheGenerationRecord,
    CacheSourceRecord,
    ProjectSourcePin,
)
from ghsci.storage.sqlite._serde import (
    from_json_text,
    require_timestamp,
    to_json_text,
    to_timestamp_text,
)
from ghsci.storage.sqlite.transaction import atomic, fetch_all, fetch_one


class SqliteCacheCatalogRepository:
    """Metadata-only catalog; artifact bytes remain on the filesystem."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    def get_source(self, provider: str, source_key: str) -> CacheSourceRecord | None:
        row = fetch_one(
            self._con,
            "SELECT id, provider, source_key, source_uri, selector_fingerprint, "
            "upstream_validator, "
            "checked_at, metadata_json, created_at, updated_at "
            "FROM cache_sources WHERE provider = ? AND source_key = ?",
            (provider, source_key),
        )
        if row is None:
            return None

        def _optional_timestamp(name: str) -> datetime | None:
            value = row[name]
            return require_timestamp(value, column=name) if value is not None else None

        return CacheSourceRecord(
            id=row["id"],
            provider=row["provider"],
            source_key=row["source_key"],
            source_uri=row["source_uri"],
            selector_fingerprint=row["selector_fingerprint"],
            upstream_validator=row["upstream_validator"],
            checked_at=_optional_timestamp("checked_at"),
            metadata=from_json_text(row["metadata_json"]),
            created_at=require_timestamp(row["created_at"], column="created_at"),
            updated_at=require_timestamp(row["updated_at"], column="updated_at"),
        )

    def upsert_source(self, source: CacheSourceRecord) -> None:
        with atomic(self._con):
            self._con.execute(
                "INSERT INTO cache_sources "
                "(id, provider, source_key, source_uri, selector_fingerprint, "
                "upstream_validator, "
                "checked_at, metadata_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(provider, source_key) DO UPDATE SET "
                "source_uri=excluded.source_uri, "
                "selector_fingerprint=excluded.selector_fingerprint, "
                "upstream_validator=excluded.upstream_validator, "
                "checked_at=excluded.checked_at, "
                "metadata_json=excluded.metadata_json, updated_at=excluded.updated_at",
                (
                    source.id,
                    source.provider,
                    source.source_key,
                    source.source_uri,
                    source.selector_fingerprint,
                    source.upstream_validator,
                    to_timestamp_text(source.checked_at) if source.checked_at else None,
                    to_json_text(source.metadata),
                    to_timestamp_text(source.created_at),
                    to_timestamp_text(source.updated_at),
                ),
            )

    _PIN_COLUMNS = (
        "SELECT project_id, loader_role, source_part, provider, source_key, "
        "identity_sha256, selected_at, content_sha256, resolved_json "
        "FROM cache_project_sources "
    )

    @staticmethod
    def _pin(row: sqlite3.Row) -> ProjectSourcePin:
        return ProjectSourcePin(
            project_id=row["project_id"],
            loader_role=row["loader_role"],
            source_part=row["source_part"],
            provider=row["provider"],
            source_key=row["source_key"],
            identity_sha256=row["identity_sha256"],
            selected_at=require_timestamp(row["selected_at"], column="selected_at"),
            content_sha256=row["content_sha256"],
            resolved_json=row["resolved_json"],
        )

    def get_project_source(
        self, project_id: str, loader_role: str, source_part: str = ""
    ) -> ProjectSourcePin | None:
        row = fetch_one(
            self._con,
            self._PIN_COLUMNS
            + "WHERE project_id = ? AND loader_role = ? AND source_part = ?",
            (project_id, loader_role, source_part),
        )
        return None if row is None else self._pin(row)

    def list_project_sources(
        self, project_id: str, loader_role: str
    ) -> list[ProjectSourcePin]:
        rows = fetch_all(
            self._con,
            self._PIN_COLUMNS
            + "WHERE project_id = ? AND loader_role = ? ORDER BY source_part",
            (project_id, loader_role),
        )
        return [self._pin(row) for row in rows]

    def list_pins_of_source(
        self, loader_role: str, source_key: str, *, owner_of: str | None = None
    ) -> list[ProjectSourcePin]:
        """Every project's pin of one source (its selector), whatever part;
        with ``owner_of``, only those of projects with that project's owner
        (``projects.owner_id``; no owner, as without sign-in, is one owner)."""
        where = "WHERE loader_role = ? AND source_key = ? "
        args: tuple[str, ...] = (loader_role, source_key)
        if owner_of is not None:
            where += (
                "AND project_id IN (SELECT id FROM projects WHERE owner_id IS "
                "(SELECT owner_id FROM projects WHERE id = ?)) "
            )
            args += (owner_of,)
        rows = fetch_all(
            self._con, self._PIN_COLUMNS + where + "ORDER BY project_id", args
        )
        return [self._pin(row) for row in rows]

    def list_replaced_in_place_pins(self) -> list[tuple[ProjectSourcePin, str]]:
        """Every pin whose upstream replaces the file at the same address (its
        resolved source says so), with its project's name."""
        rows = fetch_all(
            self._con,
            "SELECT n.name AS project_name, p.project_id, p.loader_role, "
            "p.source_part, p.provider, p.source_key, p.identity_sha256, "
            "p.selected_at, p.content_sha256, p.resolved_json "
            "FROM cache_project_sources p JOIN projects n ON n.id = p.project_id "
            "WHERE json_extract(p.resolved_json, '$.metadata.replaced_in_place') = 1 "
            "ORDER BY n.name, p.project_id, p.loader_role, p.source_part",
        )
        return [(self._pin(row), row["project_name"]) for row in rows]

    def project_owner(self, project_id: str) -> str | None:
        """The project's owner (``projects.owner_id``; none without sign-in)."""
        row = fetch_one(
            self._con, "SELECT owner_id FROM projects WHERE id = ?", (project_id,)
        )
        return None if row is None else row[0]

    def pin_project_source(self, pin: ProjectSourcePin) -> None:
        """Upsert the pin of one source part. A pin that does not know its
        bytes or its resolved source keeps the ones already recorded for the
        same identity, and drops them for another: they belong to that
        identity alone."""
        with atomic(self._con):
            self._con.execute(
                "INSERT INTO cache_project_sources "
                "(project_id, loader_role, source_part, provider, source_key, "
                "identity_sha256, selected_at, content_sha256, resolved_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(project_id, loader_role, source_part) DO UPDATE SET "
                "provider=excluded.provider, source_key=excluded.source_key, "
                "content_sha256=CASE "
                "WHEN excluded.content_sha256 IS NOT NULL "
                "THEN excluded.content_sha256 "
                "WHEN excluded.identity_sha256 = cache_project_sources.identity_sha256 "
                "THEN cache_project_sources.content_sha256 END, "
                "resolved_json=CASE "
                "WHEN excluded.resolved_json IS NOT NULL "
                "THEN excluded.resolved_json "
                "WHEN excluded.identity_sha256 = cache_project_sources.identity_sha256 "
                "THEN cache_project_sources.resolved_json END, "
                "identity_sha256=excluded.identity_sha256, "
                "selected_at=excluded.selected_at",
                (
                    pin.project_id,
                    pin.loader_role,
                    pin.source_part,
                    pin.provider,
                    pin.source_key,
                    pin.identity_sha256,
                    to_timestamp_text(pin.selected_at),
                    pin.content_sha256,
                    pin.resolved_json,
                ),
            )

    def drop_project_source(
        self, project_id: str, loader_role: str, source_part: str
    ) -> None:
        with atomic(self._con):
            self._con.execute(
                "DELETE FROM cache_project_sources "
                "WHERE project_id = ? AND loader_role = ? AND source_part = ?",
                (project_id, loader_role, source_part),
            )

    def pinned_content_sha256(self, provider: str, identity_sha256: str) -> str | None:
        """The raw SHA-256 some project pin records for this identity, if any.

        An identity names one upstream snapshot, so any project pinned to it
        recorded the same bytes; the newest pin answers should two disagree.
        """
        row = fetch_one(
            self._con,
            "SELECT content_sha256 FROM cache_project_sources "
            "WHERE provider = ? AND identity_sha256 = ? "
            "AND content_sha256 IS NOT NULL "
            "ORDER BY selected_at DESC LIMIT 1",
            (provider, identity_sha256),
        )
        return None if row is None else str(row["content_sha256"])

    def list_retained_artifacts(self) -> list[CacheArtifactRecord]:
        """The cached artifacts holding bytes a project pin or published record names
        (``cache_retained_artifacts``): what an off-host archive must keep."""
        rows = fetch_all(
            self._con,
            "SELECT DISTINCT artifact_key FROM cache_retained_artifacts "
            "ORDER BY artifact_key",
        )
        return [
            artifact
            for row in rows
            if (artifact := self.get_artifact(row["artifact_key"])) is not None
        ]

    def get_artifact(self, artifact_key: str) -> CacheArtifactRecord | None:
        row = fetch_one(
            self._con,
            "SELECT a.artifact_key, a.artifact_kind, a.active_generation_id, "
            "a.last_accessed_at, g.producer, g.producer_version, g.landing_path, "
            "g.input_manifest_json, g.state, g.size_bytes, g.created_at, "
            "g.verified_at, g.metadata_json "
            "FROM cache_artifacts a JOIN cache_artifact_generations g "
            "ON g.generation_id = a.active_generation_id "
            "WHERE a.artifact_key = ?",
            (artifact_key,),
        )
        if row is None:
            return None
        members = fetch_all(
            self._con,
            "SELECT member_name, content_sha256, size_bytes, role "
            "FROM cache_artifact_members WHERE generation_id = ? "
            "ORDER BY member_name",
            (row["active_generation_id"],),
        )
        return CacheArtifactRecord(
            artifact_key=row["artifact_key"],
            generation_id=row["active_generation_id"],
            artifact_kind=row["artifact_kind"],
            producer=row["producer"],
            producer_version=row["producer_version"],
            landing_path=row["landing_path"],
            input_manifest=from_json_text(row["input_manifest_json"]),
            state=row["state"],
            size_bytes=int(row["size_bytes"]),
            created_at=require_timestamp(row["created_at"], column="created_at"),
            verified_at=(
                require_timestamp(row["verified_at"], column="verified_at")
                if row["verified_at"] is not None
                else None
            ),
            last_accessed_at=require_timestamp(
                row["last_accessed_at"], column="last_accessed_at"
            ),
            metadata=from_json_text(row["metadata_json"]),
            members=tuple(
                CacheArtifactMember(
                    member_name=m["member_name"],
                    content_sha256=m["content_sha256"],
                    size_bytes=int(m["size_bytes"]),
                    role=m["role"],
                )
                for m in members
            ),
        )

    def list_artifacts(self) -> list[CacheArtifactRecord]:
        rows = fetch_all(
            self._con,
            "SELECT artifact_key FROM cache_artifacts "
            "ORDER BY last_accessed_at ASC, artifact_key ASC",
        )
        return [
            artifact
            for row in rows
            if (artifact := self.get_artifact(row["artifact_key"])) is not None
        ]

    def list_generations(
        self, artifact_key: str | None = None
    ) -> list[CacheGenerationRecord]:
        """Return every immutable generation and whether it is currently visible."""

        where = "WHERE g.artifact_key = ?" if artifact_key is not None else ""
        rows = fetch_all(
            self._con,
            "SELECT g.artifact_key, g.generation_id, g.landing_path, g.size_bytes, "  # noqa: S608 - constant clause
            "g.created_at, g.retired_at, a.last_accessed_at, "
            "g.generation_id = a.active_generation_id AS is_active "
            "FROM cache_artifact_generations g JOIN cache_artifacts a "
            f"ON a.artifact_key = g.artifact_key {where} "
            "ORDER BY a.last_accessed_at, g.created_at",
            (artifact_key,) if artifact_key is not None else (),
        )
        return [
            CacheGenerationRecord(
                artifact_key=row["artifact_key"],
                generation_id=row["generation_id"],
                landing_path=row["landing_path"],
                size_bytes=int(row["size_bytes"]),
                created_at=require_timestamp(row["created_at"], column="created_at"),
                retired_at=(
                    require_timestamp(row["retired_at"], column="retired_at")
                    if row["retired_at"] is not None
                    else None
                ),
                last_accessed_at=require_timestamp(
                    row["last_accessed_at"], column="last_accessed_at"
                ),
                is_active=bool(row["is_active"]),
            )
            for row in rows
        ]

    def delete_inactive_generation(self, artifact_key: str, generation_id: str) -> bool:
        """Delete catalog metadata only if the generation is still inactive."""

        with atomic(self._con):
            cursor = self._con.execute(
                "DELETE FROM cache_artifact_generations WHERE artifact_key = ? "
                "AND generation_id = ? AND generation_id <> ("
                "SELECT active_generation_id FROM cache_artifacts "
                "WHERE artifact_key = ?)",
                (artifact_key, generation_id, artifact_key),
            )
            return cursor.rowcount == 1

    def delete_artifact(self, artifact_key: str) -> None:
        with atomic(self._con):
            self._con.execute(
                "DELETE FROM cache_artifacts WHERE artifact_key = ?", (artifact_key,)
            )

    def acquire_lease(
        self,
        cache_key: str,
        owner_id: str,
        *,
        now: datetime,
        expires_at: datetime,
    ) -> bool:
        now_text = to_timestamp_text(now)
        with atomic(self._con):
            self._con.execute(
                "DELETE FROM cache_leases WHERE cache_key = ? AND expires_at <= ?",
                (cache_key, now_text),
            )
            cur = self._con.execute(
                "INSERT INTO cache_leases "
                "(cache_key, owner_id, acquired_at, heartbeat_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(cache_key) DO NOTHING",
                (
                    cache_key,
                    owner_id,
                    now_text,
                    now_text,
                    to_timestamp_text(expires_at),
                ),
            )
            return cur.rowcount == 1

    def heartbeat_lease(
        self,
        cache_key: str,
        owner_id: str,
        *,
        now: datetime,
        expires_at: datetime,
    ) -> bool:
        with atomic(self._con):
            cur = self._con.execute(
                "UPDATE cache_leases SET heartbeat_at = ?, expires_at = ? "
                "WHERE cache_key = ? AND owner_id = ?",
                (
                    to_timestamp_text(now),
                    to_timestamp_text(expires_at),
                    cache_key,
                    owner_id,
                ),
            )
            return cur.rowcount == 1

    def release_lease(self, cache_key: str, owner_id: str) -> None:
        with atomic(self._con):
            self._con.execute(
                "DELETE FROM cache_leases WHERE cache_key = ? AND owner_id = ?",
                (cache_key, owner_id),
            )

    def publish_artifact(self, artifact: CacheArtifactRecord) -> None:
        with atomic(self._con):
            existing = fetch_all(
                self._con,
                "SELECT g.generation_id, g.artifact_key, a.artifact_kind, "
                "g.producer, g.producer_version, g.landing_path, "
                "g.input_manifest_json, g.size_bytes, g.created_at "
                "FROM cache_artifact_generations g JOIN cache_artifacts a "
                "ON a.artifact_key = g.artifact_key "
                "WHERE g.generation_id = ? OR g.landing_path = ?",
                (artifact.generation_id, artifact.landing_path),
            )
            if existing:
                # Repair can legitimately select an intact retired generation.
                # Reactivation is safe only when both unique identities and all
                # immutable manifest-backed metadata still describe that exact
                # generation. A cross-key/path collision remains a hard error.
                row = existing[0]
                expected_identity = (
                    artifact.generation_id,
                    artifact.artifact_key,
                    artifact.artifact_kind,
                    artifact.producer,
                    artifact.producer_version,
                    artifact.landing_path,
                    to_json_text(artifact.input_manifest),
                    artifact.size_bytes,
                    to_timestamp_text(artifact.created_at),
                )
                actual_identity = tuple(
                    row[name]
                    for name in (
                        "generation_id",
                        "artifact_key",
                        "artifact_kind",
                        "producer",
                        "producer_version",
                        "landing_path",
                        "input_manifest_json",
                        "size_bytes",
                        "created_at",
                    )
                )
                actual_members = tuple(
                    tuple(member)
                    for member in fetch_all(
                        self._con,
                        "SELECT member_name, content_sha256, size_bytes, role "
                        "FROM cache_artifact_members WHERE generation_id = ? "
                        "ORDER BY member_name",
                        (artifact.generation_id,),
                    )
                )
                expected_members = tuple(
                    sorted(
                        (
                            member.member_name,
                            member.content_sha256,
                            member.size_bytes,
                            member.role,
                        )
                        for member in artifact.members
                    )
                )
                if (
                    len(existing) != 1
                    or actual_identity != expected_identity
                    or actual_members != expected_members
                ):
                    raise ValueError(
                        "cache generation identity collision for "
                        f"{artifact.landing_path}"
                    )
            self._con.execute(
                "INSERT INTO cache_artifacts "
                "(artifact_key, artifact_kind, active_generation_id, last_accessed_at) "
                "VALUES (?, ?, NULL, ?) "
                "ON CONFLICT(artifact_key) DO UPDATE SET "
                "artifact_kind=excluded.artifact_kind, "
                "last_accessed_at=excluded.last_accessed_at",
                (
                    artifact.artifact_key,
                    artifact.artifact_kind,
                    to_timestamp_text(artifact.last_accessed_at),
                ),
            )
            if existing:
                self._con.execute(
                    "UPDATE cache_artifact_generations SET state = ?, "
                    "retired_at = NULL, verified_at = ? WHERE generation_id = ?",
                    (
                        artifact.state,
                        (
                            to_timestamp_text(artifact.verified_at)
                            if artifact.verified_at is not None
                            else None
                        ),
                        artifact.generation_id,
                    ),
                )
            else:
                self._con.execute(
                    "INSERT INTO cache_artifact_generations "
                    "(generation_id, artifact_key, producer, producer_version, "
                    "landing_path, input_manifest_json, state, size_bytes, "
                    "created_at, verified_at, metadata_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        artifact.generation_id,
                        artifact.artifact_key,
                        artifact.producer,
                        artifact.producer_version,
                        artifact.landing_path,
                        to_json_text(artifact.input_manifest),
                        artifact.state,
                        artifact.size_bytes,
                        to_timestamp_text(artifact.created_at),
                        (
                            to_timestamp_text(artifact.verified_at)
                            if artifact.verified_at is not None
                            else None
                        ),
                        to_json_text(artifact.metadata),
                    ),
                )
                self._con.executemany(
                    "INSERT INTO cache_artifact_members "
                    "(generation_id, member_name, content_sha256, size_bytes, role) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [
                        (
                            artifact.generation_id,
                            member.member_name,
                            member.content_sha256,
                            member.size_bytes,
                            member.role,
                        )
                        for member in artifact.members
                    ],
                )
            self._con.execute(
                "UPDATE cache_artifact_generations SET retired_at = ? "
                "WHERE generation_id = (SELECT active_generation_id "
                "FROM cache_artifacts WHERE artifact_key = ?) "
                "AND generation_id <> ?",
                (
                    to_timestamp_text(artifact.created_at),
                    artifact.artifact_key,
                    artifact.generation_id,
                ),
            )
            self._con.execute(
                "UPDATE cache_artifacts SET active_generation_id = ? "
                "WHERE artifact_key = ?",
                (artifact.generation_id, artifact.artifact_key),
            )

    def mark_artifact_corrupt(self, artifact_key: str, *, now: datetime) -> None:
        with atomic(self._con):
            self._con.execute(
                "UPDATE cache_artifact_generations SET state = 'corrupt', "
                "verified_at = ? WHERE generation_id = (SELECT active_generation_id "
                "FROM cache_artifacts WHERE artifact_key = ?)",
                (to_timestamp_text(now), artifact_key),
            )

    def touch_artifact(self, artifact_key: str, *, now: datetime) -> None:
        with atomic(self._con):
            self._con.execute(
                "UPDATE cache_artifacts SET last_accessed_at = ? WHERE artifact_key = ?",
                (to_timestamp_text(now), artifact_key),
            )

    def touch_artifact_at_path(self, landing_path: str, *, now: datetime) -> bool:
        """Record an access for the artifact whose generation lives at this path.

        The manifest-rehydration reuse path knows only the file it revalidated,
        not the artifact key that produced it — this is its way of telling the
        access-time retention "still in use". Returns whether a row matched, so
        the (expected) miss for uncatalogued landings stays observable.
        """
        with atomic(self._con):
            cursor = self._con.execute(
                "UPDATE cache_artifacts SET last_accessed_at = ? "
                "WHERE artifact_key IN (SELECT artifact_key "
                "FROM cache_artifact_generations WHERE landing_path = ?)",
                (to_timestamp_text(now), str(landing_path)),
            )
            return cursor.rowcount > 0

    def mark_artifact_verified(self, artifact_key: str, *, now: datetime) -> None:
        """Record a successful full-content verification.

        Keeping this timestamp separate from ordinary access prevents large
        artifacts from being re-hashed on every hit after the verification
        interval has elapsed.
        """

        with atomic(self._con):
            self._con.execute(
                "UPDATE cache_artifact_generations SET verified_at = ? "
                "WHERE generation_id = (SELECT active_generation_id FROM "
                "cache_artifacts WHERE artifact_key = ?)",
                (to_timestamp_text(now), artifact_key),
            )
            self._con.execute(
                "UPDATE cache_artifacts SET last_accessed_at = ? WHERE artifact_key = ?",
                (to_timestamp_text(now), artifact_key),
            )

    def forget_payloads_under(self, root: str) -> None:
        """Drop catalog rows for an explicitly cleared filesystem cache root.

        Project source pins stay: they name what a project was prepared from,
        and the next run reads that again or fails closed, never moves on."""

        normalized = str(root).rstrip("/")
        with atomic(self._con):
            self._con.execute(
                "DELETE FROM cache_artifacts WHERE artifact_key IN ("
                "SELECT artifact_key FROM cache_artifact_generations "
                "WHERE landing_path = ? OR substr(landing_path, 1, length(?) + 1) "
                "= ? || '/')",
                (normalized, normalized, normalized),
            )
            # The shared "latest" selection is a memo for a project's first
            # run, and its payload is gone: a project with no pin must
            # resolve afresh, not be held to a copy nobody has. Pins carry
            # their own resolved source, so none of them reads this memo.
            self._con.execute("DELETE FROM cache_sources")


def backfill_osm_pins(con: sqlite3.Connection) -> int:
    """Give OSM pins written before 0013 their resolved source.

    Built from the pin's ``cache_sources`` row the way ``OsmLoader`` resolves
    it. A row another project's update check moved on names a newer extract,
    and pinning that would be the silent move pins exist to prevent: such a pin
    keeps its own identity and bytes (``content_sha256``) with no validator, so
    the loader reruns from the clip cut from those bytes, or fails closed
    (``source_pin_unavailable``) without downloading. Idempotent: only OSM pins
    still without ``resolved_json`` are read, and one is written only while it
    still is so, on the identity read. Returns how many were filled.
    """
    filled = 0
    with atomic(con):
        rows = fetch_all(
            con,
            "SELECT p.project_id, p.loader_role, p.source_part, p.source_key, "
            "p.identity_sha256, p.content_sha256, s.source_uri, "
            "s.selector_fingerprint, s.upstream_validator, s.checked_at, "
            "s.updated_at, s.metadata_json "
            "FROM cache_project_sources p JOIN cache_sources s "
            "ON s.provider = p.provider AND s.source_key = p.source_key "
            "WHERE p.provider = 'osm_extract' AND p.resolved_json IS NULL",
        )
        for row in rows:
            metadata = from_json_text(row["metadata_json"])
            extract_id = metadata.get("extract_id")
            if extract_id is None:
                continue
            kind = metadata.get("validator_kind")
            value = row["upstream_validator"]
            if row["identity_sha256"] != tagged_digest(
                "osm_extract", extract_id, kind, value
            ):
                # the row's validator is a newer extract's, not this pin's
                kind = value = None
            # The fields of ``ghsci.loaders.types.ResolvedSource``, written
            # as JSON here: the cache imports this module, and the cache may
            # not import the loaders (import-linter). A read validates it.
            resolved = {
                "source_key": row["source_key"],
                "provider": "osm_extract",
                "source_uri": row["source_uri"],
                "identity_sha256": row["identity_sha256"],
                "validator_kind": kind,
                "validator_value": value,
                "content_sha256": row["content_sha256"],
                "expected_size": None,
                "selector_fingerprint": row["selector_fingerprint"],
                "resolved_at": row["checked_at"] or row["updated_at"],
                "metadata": {
                    **{
                        key: metadata[key]
                        for key in ("extract_id", "extract_source", "aoi_bbox")
                        if key in metadata
                    },
                    # Geofabrik replaces each region's file every day
                    "replaced_in_place": True,
                },
            }
            filled += con.execute(
                "UPDATE cache_project_sources SET resolved_json = ? "
                "WHERE project_id = ? AND loader_role = ? AND source_part = ? "
                "AND resolved_json IS NULL AND identity_sha256 = ?",
                (
                    to_json_text(resolved),
                    row["project_id"],
                    row["loader_role"],
                    row["source_part"],
                    row["identity_sha256"],
                ),
            ).rowcount
    return filled


__all__ = ["SqliteCacheCatalogRepository", "backfill_osm_pins"]
