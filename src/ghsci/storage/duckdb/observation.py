"""DuckDB-backed ``ObservationRepository``.

Current-row uniqueness on ``(feature_id, attribute_key)`` enforced
via repository-level read-modify-write under the per-project single-
writer transaction.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    IngestionRunId,
    ObservationId,
    ScenarioId,
)
from ghsci.storage.interfaces.observation import (
    ObservationRow,
    ObservationWrite,
)

_COLUMNS = (
    "id, feature_id, source_id, ingestion_run_id, "
    "attribute_key, value_type, value_numeric, value_text, value_json, "
    "unit, quality_flag, confidence, lineage_json, "
    "valid_from, valid_to, is_current, created_at"
)


def _row_from_tuple(row: tuple[Any, ...]) -> ObservationRow:
    return ObservationRow(
        id=ObservationId(row[0]),
        feature_id=FeatureId(row[1]),
        source_id=DataSourceId(row[2]),
        ingestion_run_id=IngestionRunId(row[3]),
        attribute_key=row[4],
        value_type=row[5],
        value_numeric=row[6],
        value_text=row[7],
        value_json=(json.loads(row[8]) if isinstance(row[8], str) else row[8]),
        unit=row[9],
        quality_flag=row[10],
        confidence=row[11],
        lineage_json=(
            json.loads(row[12]) if isinstance(row[12], str) else (row[12] or {})
        ),
        valid_from=row[13],
        valid_to=row[14],
        is_current=row[15],
        created_at=row[16],
    )


class DuckdbObservationRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def bulk_upsert_current_observations(
        self, observations: Iterable[ObservationWrite]
    ) -> list[ObservationRow]:
        now = datetime.now(UTC)
        new_ids: list[str] = []

        for write in observations:
            self._con.execute(
                "UPDATE curated.observation SET valid_to = ?, is_current = FALSE "
                "WHERE feature_id = ? AND attribute_key = ? AND is_current = TRUE",
                [now, str(write.feature_id), write.attribute_key],
            )

            new_id = uuid4()
            new_ids.append(str(new_id))
            self._con.execute(
                f"INSERT INTO curated.observation ({_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, TRUE, ?)",
                [
                    str(new_id),
                    str(write.feature_id),
                    str(write.source_id),
                    str(write.ingestion_run_id),
                    write.attribute_key,
                    write.value_type,
                    write.value_numeric,
                    write.value_text,
                    json.dumps(write.value_json)
                    if write.value_json is not None
                    else None,
                    write.unit,
                    write.quality_flag,
                    write.confidence,
                    json.dumps(write.lineage_json or {}),
                    write.valid_from,
                    now,
                ],
            )

        if not new_ids:
            return []
        placeholders = ",".join(["?"] * len(new_ids))
        rows = self._con.execute(
            f"SELECT {_COLUMNS} FROM curated.observation WHERE id IN ({placeholders})",
            new_ids,
        ).fetchall()
        by_id = {str(r[0]): r for r in rows}
        return [_row_from_tuple(by_id[i]) for i in new_ids]

    def list_current_observations(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ObservationRow]:
        if scenario_id is not None:
            raise NotImplementedError(
                "scenario_id reads land in M4 slice 6 (Scenario overlay)."
            )

        clauses = [
            "o.is_current = TRUE",
            "o.attribute_key = ?",
            "f.type_slug = ?",
        ]
        params: list[Any] = [attribute_key, feature_type_slug]
        if cursor is not None:
            clauses.append(
                "(o.created_at, o.id) > "
                "(SELECT created_at, id FROM curated.observation WHERE id = ?)"
            )
            params.append(cursor)

        sql = (
            f"SELECT {_COLUMNS.replace('id,', 'o.id,').replace(', ', ', o.')} "
            "FROM curated.observation o "
            "JOIN curated.feature f ON f.id = o.feature_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY o.created_at, o.id"
        )
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        # The naive .replace above is fragile; rewrite the column list
        # explicitly with table aliases.
        column_list = ", ".join(f"o.{c}" for c in _COLUMNS.split(", "))
        sql = (
            f"SELECT {column_list} "
            "FROM curated.observation o "
            "JOIN curated.feature f ON f.id = o.feature_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY o.created_at, o.id"
        )
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        rows = self._con.execute(sql, params).fetchall()
        return [_row_from_tuple(r) for r in rows]

    def list_for_feature(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> list[ObservationRow]:
        if scenario_id is not None:
            raise NotImplementedError(
                "scenario_id reads land in M4 slice 6 (Scenario overlay)."
            )
        rows = self._con.execute(
            f"SELECT {_COLUMNS} FROM curated.observation "
            "WHERE feature_id = ? AND is_current = TRUE "
            "ORDER BY attribute_key",
            [str(feature_id)],
        ).fetchall()
        return [_row_from_tuple(r) for r in rows]


__all__ = ["DuckdbObservationRepository"]
