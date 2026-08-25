"""Postgres ``SourceCatalogRepository``."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb
from pydantic import HttpUrl

from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import DataSourceId, ProjectId, new_row_id
from ghsci.storage.interfaces.source_catalog import (
    DataSourceRow,
    IntegrationRole,
    StorageType,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "id, slot_name, provider, storage_type, integration_role, loader, preset_id, "
    "title, short_name, citations_json, attribution, license, methodology_url, "
    "coverage_temporal_from, coverage_temporal_to, coverage_spatial, "
    "upstream_version, last_known_upstream_version, retrieved_at, "
    "source_url, storage_uri, expected_update_frequency, notes_json, created_at"
)

_PROVENANCE_COLUMNS = (
    "upstream_version",
    "last_known_upstream_version",
    "retrieved_at",
    "source_url",
    "storage_uri",
)


def _row(d: dict[str, Any]) -> DataSourceRow:
    return DataSourceRow(
        id=DataSourceId(d["id"]),
        slot_name=d["slot_name"],
        provider=d["provider"],
        storage_type=d["storage_type"],
        integration_role=d["integration_role"],
        loader=d["loader"],
        preset_id=d["preset_id"],
        title=d["title"],
        short_name=d["short_name"],
        citations_json=list(json_or(d["citations_json"], [])),
        attribution=d["attribution"],
        license=d["license"],
        methodology_url=d["methodology_url"],
        coverage_temporal_from=d["coverage_temporal_from"],
        coverage_temporal_to=d["coverage_temporal_to"],
        coverage_spatial=d["coverage_spatial"],
        upstream_version=d["upstream_version"],
        last_known_upstream_version=d["last_known_upstream_version"],
        retrieved_at=d["retrieved_at"],
        source_url=d["source_url"],
        storage_uri=d["storage_uri"],
        expected_update_frequency=d["expected_update_frequency"],
        notes_json=dict(json_or(d["notes_json"], {})),
        created_at=d["created_at"],
    )


class PostgresSourceCatalogRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    def register_or_get_source(
        self,
        *,
        slot_name: str,
        provider: str,
        storage_type: StorageType,
        integration_role: IntegrationRole,
        loader: str,
        upstream_version: str | None,
        preset_id: str | None = None,
        citation: dict[str, Any],
        coverage: dict[str, Any] | None = None,
        provenance: dict[str, Any] | None = None,
    ) -> DataSourceRow:
        for required in ("title", "attribution", "license"):
            if not citation.get(required):
                raise PreconditionFailedError(
                    f"register_or_get_source requires citation.{required}"
                )
        coverage = coverage or {}
        provenance = provenance or {}

        # "Register or get" as ONE statement, where the baseline SELECTs first
        # and INSERTs if it found nothing. That check-then-write is sound only
        # while one writer is in the database: two loaders registering the same
        # slot concurrently both see nothing and both insert.
        #
        # `ux_data_source_slot_version` is declared NULLS NOT DISTINCT, which is
        # what makes this work at all — `upstream_version` is NULL until a loader
        # fills it in, and under the default NULL semantics two such rows would
        # not conflict, so ON CONFLICT would never fire on exactly the case the
        # baseline's `(upstream_version IS NULL AND ? IS NULL)` branch exists for.
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "INSERT INTO data_source (id, project_id, slot_name, "
                "provider, storage_type, integration_role, loader, preset_id, "
                "title, short_name, citations_json, attribution, license, "
                "methodology_url, coverage_temporal_from, coverage_temporal_to, "
                "coverage_spatial, upstream_version, last_known_upstream_version, "
                "retrieved_at, source_url, storage_uri, expected_update_frequency, "
                "notes_json, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (project_id, slot_name, upstream_version) DO NOTHING "
                f"RETURNING {_COLUMNS}",
                (
                    new_row_id(),
                    self._project_id,
                    slot_name,
                    provider,
                    storage_type,
                    integration_role,
                    loader,
                    preset_id,
                    citation["title"],
                    citation.get("short_name"),
                    Jsonb(list(citation.get("citations", []))),
                    citation["attribution"],
                    citation["license"],
                    citation.get("methodology_url"),
                    coverage.get("temporal_from"),
                    coverage.get("temporal_to"),
                    coverage.get("spatial"),
                    upstream_version,
                    provenance.get("last_known_upstream_version"),
                    provenance.get("retrieved_at"),
                    provenance.get("source_url"),
                    provenance.get("storage_uri"),
                    provenance.get("expected_update_frequency"),
                    Jsonb(provenance.get("notes_json", {})),
                    datetime.now(UTC),
                ),
            )
            inserted = cur.fetchone()
            if inserted is not None:
                return _row(inserted)
            # DO NOTHING fired: the slot is already registered at this version,
            # which is the "or get" half of the method's name.
            cur.execute(
                f"SELECT {_COLUMNS} FROM data_source "
                "WHERE project_id = %s AND slot_name = %s "
                "AND upstream_version IS NOT DISTINCT FROM %s",
                (self._project_id, slot_name, upstream_version),
            )
            existing = cur.fetchone()
        assert existing is not None, "ON CONFLICT fired, so the row exists"
        return _row(existing)

    def get(self, source_id: DataSourceId) -> DataSourceRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM data_source WHERE project_id = %s AND id = %s",
                (self._project_id, source_id),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(str(source_id))
        return _row(row)

    def list(self) -> list[DataSourceRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM data_source "
                "WHERE project_id = %s ORDER BY slot_name",
                (self._project_id,),
            )
            return [_row(r) for r in cur.fetchall()]

    def update_provenance(
        self,
        source_id: DataSourceId,
        *,
        upstream_version: str | None = None,
        last_known_upstream_version: str | None = None,
        retrieved_at: datetime | None = None,
        source_url: HttpUrl | None = None,
        storage_uri: str | None = None,
    ) -> DataSourceRow:
        supplied = {
            "upstream_version": upstream_version,
            "last_known_upstream_version": last_known_upstream_version,
            "retrieved_at": retrieved_at,
            "source_url": None if source_url is None else str(source_url),
            "storage_uri": storage_uri,
        }
        # COALESCE over every provenance column, so "leave what is there unless
        # the caller passed something" is the statement rather than a Python
        # loop assembling a SET clause. One statement either way; this one also
        # cannot read a row that changed between the existence check and the
        # UPDATE, which is what the baseline's separate SELECT allows.
        assignments = ", ".join(f"{c} = COALESCE(%s, {c})" for c in _PROVENANCE_COLUMNS)
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"UPDATE data_source SET {assignments} "
                f"WHERE project_id = %s AND id = %s RETURNING {_COLUMNS}",
                (
                    *(supplied[c] for c in _PROVENANCE_COLUMNS),
                    self._project_id,
                    source_id,
                ),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(str(source_id))
        return _row(row)


__all__ = ["PostgresSourceCatalogRepository"]
