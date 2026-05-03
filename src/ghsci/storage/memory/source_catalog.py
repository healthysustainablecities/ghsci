"""In-memory ``SourceCatalogRepository``.

Used by the per-project memory backend. State is kept in process-local
dicts; concurrent writers are not contended in v1 (the architecture's
single-writer-per-project rule means this never sees a race).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import HttpUrl

from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import DataSourceId
from ghsci.storage.interfaces.source_catalog import (
    DataSourceRow,
    IntegrationRole,
    StorageType,
)


class InMemorySourceCatalogRepository:
    def __init__(self) -> None:
        self._rows: dict[DataSourceId, DataSourceRow] = {}
        self._by_slot_version: dict[tuple[str, str | None], DataSourceId] = {}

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
        # Citation block is NOT NULL after first apply (per the architecture).
        for required in ("title", "attribution", "license"):
            if not citation.get(required):
                raise PreconditionFailedError(
                    f"register_or_get_source requires citation.{required}"
                )
        if not isinstance(citation.get("citations", []), list):
            raise PreconditionFailedError("citation.citations must be a list[str]")

        key = (slot_name, upstream_version)
        existing_id = self._by_slot_version.get(key)
        if existing_id is not None:
            return self._rows[existing_id]

        coverage = coverage or {}
        provenance = provenance or {}

        row = DataSourceRow(
            id=DataSourceId(uuid4()),
            slot_name=slot_name,
            provider=provider,
            storage_type=storage_type,
            integration_role=integration_role,
            loader=loader,
            preset_id=preset_id,
            title=citation["title"],
            short_name=citation.get("short_name"),
            citations_json=list(citation.get("citations", [])),
            attribution=citation["attribution"],
            license=citation["license"],
            methodology_url=citation.get("methodology_url"),
            coverage_temporal_from=coverage.get("temporal_from"),
            coverage_temporal_to=coverage.get("temporal_to"),
            coverage_spatial=coverage.get("spatial"),
            upstream_version=upstream_version,
            last_known_upstream_version=provenance.get("last_known_upstream_version"),
            retrieved_at=provenance.get("retrieved_at"),
            source_url=provenance.get("source_url"),
            storage_uri=provenance.get("storage_uri"),
            expected_update_frequency=provenance.get("expected_update_frequency"),
            notes_json=dict(provenance.get("notes_json", {})),
            created_at=datetime.now(UTC),
        )
        self._rows[row.id] = row
        self._by_slot_version[key] = row.id
        return row

    def get(self, source_id: DataSourceId) -> DataSourceRow:
        try:
            return self._rows[source_id]
        except KeyError as exc:
            raise NotFoundError(str(source_id)) from exc

    def list(self) -> list[DataSourceRow]:
        return sorted(self._rows.values(), key=lambda r: r.slot_name)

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
        if source_id not in self._rows:
            raise NotFoundError(str(source_id))
        existing = self._rows[source_id]
        updates: dict[str, Any] = {}
        if upstream_version is not None:
            updates["upstream_version"] = upstream_version
        if last_known_upstream_version is not None:
            updates["last_known_upstream_version"] = last_known_upstream_version
        if retrieved_at is not None:
            updates["retrieved_at"] = retrieved_at
        if source_url is not None:
            updates["source_url"] = source_url
        if storage_uri is not None:
            updates["storage_uri"] = storage_uri
        new_row = existing.model_copy(update=updates)
        self._rows[source_id] = new_row
        # If upstream_version changed, update the slot index.
        if upstream_version is not None:
            self._by_slot_version.pop(
                (existing.slot_name, existing.upstream_version), None
            )
            self._by_slot_version[(existing.slot_name, upstream_version)] = source_id
        return new_row


__all__ = ["InMemorySourceCatalogRepository"]
