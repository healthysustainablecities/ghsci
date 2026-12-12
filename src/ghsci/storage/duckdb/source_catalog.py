"""DuckDB-backed ``SourceCatalogRepository``."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import duckdb

from ghsci.storage.duckdb._shared import (
    fetch_all_dicts,
    fetch_one_dict,
    json_field,
)
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import DataSourceId, new_row_id
from ghsci.storage.interfaces.source_catalog import (
    DataSourceRow,
    IntegrationRole,
    StorageType,
)
from ghsci.storage.row_mapping import data_source_row

_COLUMNS = (
    "id, slot_name, provider, storage_type, integration_role, loader, "
    "preset_id, "
    "title, short_name, citations_json, attribution, license, methodology_url, "
    "coverage_temporal_from, coverage_temporal_to, coverage_spatial, "
    "upstream_version, last_known_upstream_version, retrieved_at, "
    "source_url, storage_uri, expected_update_frequency, "
    "notes_json, created_at"
)


def _row_from_dict(d: dict[str, Any]) -> DataSourceRow:
    return data_source_row(d, json_of=json_field)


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

        existing = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.data_source "
                "WHERE slot_name = ? AND ((upstream_version IS NULL AND ? IS NULL) "
                "                         OR upstream_version = ?)",
                [slot_name, upstream_version, upstream_version],
            )
        )
        if existing is not None:
            # the credit is the latest apply's: a method's datasets change with it
            self._con.execute(
                "UPDATE catalog.data_source SET title = ?, short_name = ?, "
                "citations_json = ?, attribution = ?, license = ?, "
                "methodology_url = ? WHERE id = ?",
                [
                    citation["title"],
                    citation.get("short_name"),
                    json.dumps(list(citation.get("citations", []))),
                    citation["attribution"],
                    citation["license"],
                    citation.get("methodology_url"),
                    existing["id"],
                ],
            )
            refreshed = fetch_one_dict(
                self._con.execute(
                    f"SELECT {_COLUMNS} FROM catalog.data_source WHERE id = ?",
                    [existing["id"]],
                )
            )
            assert refreshed is not None
            return _row_from_dict(refreshed)

        coverage = coverage or {}
        provenance = provenance or {}
        new_id = new_row_id()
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
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.data_source WHERE id = ?",
                [str(new_id)],
            )
        )
        assert row is not None
        return _row_from_dict(row)

    def get(self, source_id: DataSourceId) -> DataSourceRow:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.data_source WHERE id = ?",
                [str(source_id)],
            )
        )
        if row is None:
            raise NotFoundError(str(source_id))
        return _row_from_dict(row)

    def list(self) -> list[DataSourceRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.data_source ORDER BY slot_name"
            )
        )
        return [_row_from_dict(r) for r in rows]


__all__ = ["DuckdbSourceCatalogRepository"]
