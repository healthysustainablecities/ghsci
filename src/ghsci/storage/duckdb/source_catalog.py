"""DuckDB-backed ``SourceCatalogRepository``."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb
from pydantic import HttpUrl

from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import DataSourceId
from ghsci.storage.interfaces.source_catalog import (
    DataSourceRow,
    IntegrationRole,
    StorageType,
)

_COLUMNS = (
    "id, slot_name, provider, storage_type, integration_role, loader, "
    "preset_id, "
    "title, short_name, citations_json, attribution, license, methodology_url, "
    "coverage_temporal_from, coverage_temporal_to, coverage_spatial, "
    "upstream_version, last_known_upstream_version, retrieved_at, "
    "source_url, storage_uri, expected_update_frequency, "
    "notes_json, created_at"
)


def _row_from_tuple(row: tuple[Any, ...]) -> DataSourceRow:
    citations = json.loads(row[9]) if isinstance(row[9], str) else (row[9] or [])
    notes = json.loads(row[22]) if isinstance(row[22], str) else (row[22] or {})
    return DataSourceRow(
        id=DataSourceId(row[0]),
        slot_name=row[1],
        provider=row[2],
        storage_type=row[3],
        integration_role=row[4],
        loader=row[5],
        preset_id=row[6],
        title=row[7],
        short_name=row[8],
        citations_json=list(citations),
        attribution=row[10],
        license=row[11],
        methodology_url=row[12],
        coverage_temporal_from=row[13],
        coverage_temporal_to=row[14],
        coverage_spatial=row[15],
        upstream_version=row[16],
        last_known_upstream_version=row[17],
        retrieved_at=row[18],
        source_url=row[19],
        storage_uri=row[20],
        expected_update_frequency=row[21],
        notes_json=dict(notes),
        created_at=row[23],
    )


class DuckdbSourceCatalogRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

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

        existing = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.data_source "
            "WHERE slot_name = ? AND ((upstream_version IS NULL AND ? IS NULL) "
            "                         OR upstream_version = ?)",
            [slot_name, upstream_version, upstream_version],
        ).fetchone()
        if existing is not None:
            return _row_from_tuple(existing)

        coverage = coverage or {}
        provenance = provenance or {}
        new_id = uuid4()
        now = datetime.now(UTC)

        self._con.execute(
            f"INSERT INTO catalog.data_source ({_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "        ?, ?, ?, ?, ?)",
            [
                str(new_id),
                slot_name,
                provider,
                storage_type,
                integration_role,
                loader,
                preset_id,
                citation["title"],
                citation.get("short_name"),
                json.dumps(list(citation.get("citations", []))),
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
                json.dumps(provenance.get("notes_json", {})),
                now,
            ],
        )
        row = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.data_source WHERE id = ?",
            [str(new_id)],
        ).fetchone()
        assert row is not None
        return _row_from_tuple(row)

    def get(self, source_id: DataSourceId) -> DataSourceRow:
        row = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.data_source WHERE id = ?",
            [str(source_id)],
        ).fetchone()
        if row is None:
            raise NotFoundError(str(source_id))
        return _row_from_tuple(row)

    def list(self) -> list[DataSourceRow]:
        rows = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.data_source ORDER BY slot_name"
        ).fetchall()
        return [_row_from_tuple(r) for r in rows]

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
        existing = self._con.execute(
            "SELECT 1 FROM catalog.data_source WHERE id = ?",
            [str(source_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(source_id))

        updates: list[tuple[str, Any]] = []
        if upstream_version is not None:
            updates.append(("upstream_version", upstream_version))
        if last_known_upstream_version is not None:
            updates.append(("last_known_upstream_version", last_known_upstream_version))
        if retrieved_at is not None:
            updates.append(("retrieved_at", retrieved_at))
        if source_url is not None:
            updates.append(("source_url", str(source_url)))
        if storage_uri is not None:
            updates.append(("storage_uri", storage_uri))

        if updates:
            set_clause = ", ".join(f"{c} = ?" for c, _ in updates)
            params = [v for _, v in updates] + [str(source_id)]
            self._con.execute(
                f"UPDATE catalog.data_source SET {set_clause} WHERE id = ?",
                params,
            )

        return self.get(source_id)


__all__ = ["DuckdbSourceCatalogRepository"]
