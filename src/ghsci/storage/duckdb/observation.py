"""DuckDB-backed ``ObservationRepository``.

Current-row uniqueness on ``(feature_id, attribute_key)`` enforced
via repository-level read-modify-write. The retire-then-insert
sequence runs inside ``ghsci.storage.duckdb.transactions.atomic()``
so a partial failure rolls back rather than leaving an identity
with no current row.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb.transactions import atomic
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
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.scenario_overlay import apply_observation_overlay

_COLUMNS = (
    "id, feature_id, source_id, ingestion_run_id, "
    "attribute_key, value_type, value_numeric, value_text, value_json, "
    "unit, quality_flag, confidence, lineage_json, "
    "valid_from, valid_to, is_current, created_at"
)


def _aware(dt: Any) -> Any:
    """Attach UTC tz to a DuckDB-returned naive datetime."""
    if dt is None or dt.tzinfo is not None:
        return dt
    from datetime import UTC

    return dt.replace(tzinfo=UTC)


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
        valid_from=_aware(row[13]),
        valid_to=_aware(row[14]),
        is_current=row[15],
        created_at=_aware(row[16]),
    )


class DuckdbObservationRepository:
    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        scenarios: ScenarioRepository | None = None,
    ) -> None:
        self._con = connection
        self._scenarios: ScenarioRepository | None = scenarios

    def bulk_upsert_current_observations(
        self, observations: Iterable[ObservationWrite]
    ) -> list[ObservationRow]:
        writes = list(observations)
        if not writes:
            return []

        now = datetime.now(UTC)
        new_ids: list[str] = []

        with atomic(self._con):
            # App-layer FK validation: feature_id must exist in
            # curated.feature. The SQL FK was dropped in migration
            # 0002 (DuckDB v1.x UPDATE-on-FK-referenced-parent
            # blocker; same pattern as feature_relationship in 0003
            # and indicator_result in 0006).
            from ghsci.storage.errors import NotFoundError

            distinct = {str(w.feature_id) for w in writes}
            if distinct:
                placeholders = ",".join(["?"] * len(distinct))
                params = list(distinct)
                found_rows = self._con.execute(
                    f"SELECT id FROM curated.feature WHERE id IN ({placeholders})",
                    params,
                ).fetchall()
                found = {str(r[0]) for r in found_rows}
                missing = distinct - found
                if missing:
                    raise NotFoundError(
                        f"observation references {len(missing)} unknown "
                        f"feature_id(s); first: {next(iter(missing))!r}",
                    )

            for write in writes:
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
        clauses = [
            "o.is_current = TRUE",
            "o.attribute_key = ?",
            "f.type_slug = ?",
        ]
        params: list[Any] = [attribute_key, feature_type_slug]
        column_list = ", ".join(f"o.{c}" for c in _COLUMNS.split(", "))
        sql = (
            f"SELECT {column_list} "
            "FROM curated.observation o "
            "JOIN curated.feature f ON f.id = o.feature_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY o.created_at, o.id"
        )

        baseline_rows = self._con.execute(sql, params).fetchall()
        rows = [_row_from_tuple(r) for r in baseline_rows]

        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_observation_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                attribute_key=attribute_key,
            )
            rows.sort(key=lambda r: (r.created_at, str(r.id)))

        if cursor is not None:
            for index, row in enumerate(rows):
                if str(row.id) == cursor:
                    rows = rows[index + 1 :]
                    break
            else:
                return []

        if limit is not None:
            rows = rows[: int(limit)]
        return rows

    def list_for_feature(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> list[ObservationRow]:
        baseline_rows = self._con.execute(
            f"SELECT {_COLUMNS} FROM curated.observation "
            "WHERE feature_id = ? AND is_current = TRUE",
            [str(feature_id)],
        ).fetchall()
        rows = [_row_from_tuple(r) for r in baseline_rows]
        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_observation_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                feature_id=feature_id,
            )
        return sorted(rows, key=lambda r: r.attribute_key)


__all__ = ["DuckdbObservationRepository"]
