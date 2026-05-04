"""DuckDB-backed ``FeatureRepository``.

Current-row uniqueness on
``(feature_type_id, source_id, source_record_ref)`` enforced via
repository-level read-modify-write under the per-project single-writer
transaction (DuckDB v1.5 has no partial unique indexes).

Geometry conversion uses the spatial extension's ``ST_GeomFromHEXWKB``
on insert and ``ST_AsHEXWKB`` on read so the Pydantic surface
(``geometry_wkb_hex: str``) stays backend-agnostic.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureRow, FeatureWrite

# We always read the geometry back as a hex string via ST_AsHEXWKB so
# the Pydantic row model is backend-agnostic.
_READ_COLUMNS = (
    "id, feature_type_id, type_slug, source_id, ingestion_run_id, "
    "ST_AsHEXWKB(geometry) AS geometry_hex, name, source_record_ref, "
    "attributes_json, valid_from, valid_to, is_current, created_at"
)


def _row_from_tuple(row: tuple[Any, ...]) -> FeatureRow:
    return FeatureRow(
        id=FeatureId(row[0]),
        feature_type_id=FeatureTypeId(row[1]),
        type_slug=row[2],
        source_id=DataSourceId(row[3]),
        ingestion_run_id=IngestionRunId(row[4]),
        geometry_wkb_hex=row[5],
        name=row[6],
        source_record_ref=row[7],
        attributes_json=(
            json.loads(row[8]) if isinstance(row[8], str) else (row[8] or {})
        ),
        valid_from=row[9],
        valid_to=row[10],
        is_current=row[11],
        created_at=row[12],
    )


class DuckdbFeatureRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def bulk_insert_features(
        self, features: Iterable[FeatureWrite]
    ) -> list[FeatureRow]:
        now = datetime.now(UTC)
        new_ids: list[str] = []

        for write in features:
            # Retire any existing current row with this identity tuple.
            self._con.execute(
                "UPDATE curated.feature SET valid_to = ?, is_current = FALSE "
                "WHERE feature_type_id = ? AND source_id = ? "
                "AND source_record_ref = ? AND is_current = TRUE",
                [
                    now,
                    str(write.feature_type_id),
                    str(write.source_id),
                    write.source_record_ref,
                ],
            )

            new_id = uuid4()
            new_ids.append(str(new_id))
            self._con.execute(
                "INSERT INTO curated.feature ("
                " id, feature_type_id, type_slug, source_id, ingestion_run_id, "
                " geometry, name, source_record_ref, attributes_json, "
                " valid_from, valid_to, is_current, created_at) "
                "VALUES (?, ?, ?, ?, ?, ST_GeomFromHEXWKB(?), "
                "        ?, ?, ?, ?, NULL, TRUE, ?)",
                [
                    str(new_id),
                    str(write.feature_type_id),
                    write.type_slug,
                    str(write.source_id),
                    str(write.ingestion_run_id),
                    write.geometry_wkb_hex,
                    write.name,
                    write.source_record_ref,
                    json.dumps(write.attributes_json or {}),
                    write.valid_from,
                    now,
                ],
            )

        if not new_ids:
            return []
        placeholders = ",".join(["?"] * len(new_ids))
        rows = self._con.execute(
            f"SELECT {_READ_COLUMNS} FROM curated.feature WHERE id IN ({placeholders})",
            new_ids,
        ).fetchall()
        # Preserve insertion order.
        by_id = {str(r[0]): r for r in rows}
        return [_row_from_tuple(by_id[i]) for i in new_ids]

    def get(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> FeatureRow:
        if scenario_id is not None:
            raise NotImplementedError(
                "scenario_id reads land in M4 slice 6 (Scenario overlay)."
            )
        row = self._con.execute(
            f"SELECT {_READ_COLUMNS} FROM curated.feature WHERE id = ?",
            [str(feature_id)],
        ).fetchone()
        if row is None:
            raise NotFoundError(str(feature_id))
        return _row_from_tuple(row)

    def list_current_features(
        self,
        *,
        feature_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[FeatureRow]:
        if scenario_id is not None:
            raise NotImplementedError(
                "scenario_id reads land in M4 slice 6 (Scenario overlay)."
            )

        clauses = ["is_current = TRUE"]
        params: list[Any] = []
        if feature_type_slug is not None:
            clauses.append("type_slug = ?")
            params.append(feature_type_slug)
        if cursor is not None:
            clauses.append(
                "(created_at, id) > "
                "(SELECT created_at, id FROM curated.feature WHERE id = ?)"
            )
            params.append(cursor)

        sql = (
            f"SELECT {_READ_COLUMNS} FROM curated.feature "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at, id"
        )
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        rows = self._con.execute(sql, params).fetchall()
        return [_row_from_tuple(r) for r in rows]


__all__ = ["DuckdbFeatureRepository"]
