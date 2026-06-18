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

from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.duckdb._shared import validate_feature_ids_current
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
            # curated.feature (SQL FK dropped in migration 0002 —
            # DuckDB v1.x UPDATE-on-FK-referenced-parent blocker).
            validate_feature_ids_current(
                self._con,
                {str(w.feature_id) for w in writes},
                entity="observation",
            )

            # Batched retire: one UPDATE per unique attribute_key
            # filtering by feature_id IN (...). Per-row UPDATEs were
            # 50% of the previous cost (per-indicator benchmark on
            # 1176 rows: ~310ms retire+insert; batching the same write
            # collapses to ~50ms).
            from collections import defaultdict

            by_attr: dict[str, list[str]] = defaultdict(list)
            for w in writes:
                by_attr[w.attribute_key].append(str(w.feature_id))
            _RETIRE_CHUNK = 1000
            for attribute_key, feature_ids in by_attr.items():
                for start in range(0, len(feature_ids), _RETIRE_CHUNK):
                    chunk = feature_ids[start : start + _RETIRE_CHUNK]
                    placeholders = ",".join(["?"] * len(chunk))
                    self._con.execute(
                        f"UPDATE curated.observation "
                        f"SET valid_to = ?, is_current = FALSE "
                        f"WHERE attribute_key = ? "
                        f"AND is_current = TRUE "
                        f"AND feature_id IN ({placeholders})",
                        [now, attribute_key, *chunk],
                    )

            # Bulk INSERT via DuckDB's vectorized DataFrame ingestion.
            # The prior parameterized ``INSERT INTO ... VALUES (?,...),(?,...)``
            # path was ~80 µs/row at Las Palmas scale (290k observations
            # = 23.7 s apply time). DuckDB binds + parses each row
            # individually under that path. Registering a Python list as
            # a relation and INSERTing via SELECT lets DuckDB ingest in
            # vectorized C with one bind per column instead of one per
            # row-tuple — 5-10x faster on Las Palmas-scale bulk loads.
            import pyarrow as _pa

            n = len(writes)
            chunk_ids = [str(uuid4()) for _ in writes]
            new_ids.extend(chunk_ids)
            table = _pa.table(
                {
                    "id": chunk_ids,
                    "feature_id": [str(w.feature_id) for w in writes],
                    "source_id": [str(w.source_id) for w in writes],
                    "ingestion_run_id": [str(w.ingestion_run_id) for w in writes],
                    "attribute_key": [w.attribute_key for w in writes],
                    "value_type": [w.value_type for w in writes],
                    "value_numeric": [w.value_numeric for w in writes],
                    "value_text": [w.value_text for w in writes],
                    "value_json": [
                        json.dumps(w.value_json) if w.value_json is not None else None
                        for w in writes
                    ],
                    "unit": [w.unit for w in writes],
                    "quality_flag": [w.quality_flag for w in writes],
                    "confidence": [w.confidence for w in writes],
                    "lineage_json": [json.dumps(w.lineage_json or {}) for w in writes],
                    "valid_from": [w.valid_from for w in writes],
                    "valid_to": [None] * n,
                    "is_current": [True] * n,
                    "created_at": [now] * n,
                }
            )
            self._con.register("_obs_bulk_insert", table)
            try:
                self._con.execute(
                    f"INSERT INTO curated.observation ({_COLUMNS}) "
                    f"SELECT {_COLUMNS} FROM _obs_bulk_insert"
                )
            finally:
                self._con.unregister("_obs_bulk_insert")

        if not new_ids:
            return []
        placeholders = ",".join(["?"] * len(new_ids))
        rows = self._con.execute(
            f"SELECT {_COLUMNS} FROM curated.observation WHERE id IN ({placeholders})",
            new_ids,
        ).fetchall()
        by_id = {str(r[0]): r for r in rows}
        return [_row_from_tuple(by_id[i]) for i in new_ids]

    def retire_current_for_retired_features(self) -> None:
        """Retire current observations whose feature row is no longer current."""
        self._con.execute(
            "UPDATE curated.observation "
            "SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE "
            "AND feature_id NOT IN "
            "(SELECT id FROM curated.feature WHERE is_current = TRUE)",
            [datetime.now(UTC)],
        )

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
            # Gate on the FEATURE's currency too: an observation can be
            # current while its feature was retired by an orphaning
            # re-apply (different source_record_ref set). Without this,
            # indicators read stale values off retired features.
            "f.is_current = TRUE",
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

    def list_current_values(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        include_nulls: bool = False,
    ) -> dict[FeatureId, float | None]:
        # Scenario overlay path falls back to row materialization +
        # filter — the scenario logic lives in apply_observation_overlay
        # and is not duplicated here. Baseline path skips Pydantic.
        if scenario_id is not None:
            rows = self.list_current_observations(
                attribute_key=attribute_key,
                feature_type_slug=feature_type_slug,
                scenario_id=scenario_id,
            )
            if include_nulls:
                return {r.feature_id: r.value_numeric for r in rows}
            return {
                r.feature_id: r.value_numeric
                for r in rows
                if r.value_numeric is not None
            }
        null_filter = "" if include_nulls else " AND o.value_numeric IS NOT NULL"
        sql = (
            "SELECT o.feature_id, o.value_numeric "
            "FROM curated.observation o "
            "JOIN curated.feature f ON f.id = o.feature_id "
            "WHERE o.is_current = TRUE "
            # Exclude observations whose feature was retired by an
            # orphaning re-apply (see list_current_observations).
            "AND f.is_current = TRUE "
            "AND o.attribute_key = ? "
            f"AND f.type_slug = ?{null_filter}"
        )
        raw_rows = self._con.execute(sql, [attribute_key, feature_type_slug]).fetchall()
        return {
            FeatureId(r[0]): (float(r[1]) if r[1] is not None else None)
            for r in raw_rows
        }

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
