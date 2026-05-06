"""DuckDB-backed ``FeatureRepository``.

Current-row uniqueness on
``(feature_type_id, source_id, source_record_ref)`` enforced via
repository-level read-modify-write (DuckDB v1.5 has no partial unique
indexes). The whole ``bulk_insert_features`` retire-then-insert
sequence runs inside ``ghsci.storage.duckdb.transactions.atomic()``
so a partial failure (invalid WKB, constraint violation, mid-batch
error) rolls back rather than leaving an identity with no current row.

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

from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureRow, FeatureWrite
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.scenario_overlay import (
    apply_feature_get_overlay,
    apply_feature_overlay,
)

# We always read the geometry back as a hex string via ST_AsHEXWKB so
# the Pydantic row model is backend-agnostic.
_READ_COLUMNS = (
    "id, feature_type_id, type_slug, source_id, ingestion_run_id, "
    "ST_AsHEXWKB(geometry) AS geometry_hex, name, source_record_ref, "
    "attributes_json, valid_from, valid_to, is_current, created_at"
)


def _aware(dt: Any) -> Any:
    """Attach UTC tz to a DuckDB-returned naive datetime so it sorts
    consistently with the in-memory backend's tz-aware values."""
    if dt is None or dt.tzinfo is not None:
        return dt
    from datetime import UTC

    return dt.replace(tzinfo=UTC)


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
        valid_from=_aware(row[9]),
        valid_to=_aware(row[10]),
        is_current=row[11],
        created_at=_aware(row[12]),
    )


class DuckdbFeatureRepository:
    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        scenarios: ScenarioRepository | None = None,
    ) -> None:
        self._con = connection
        self._scenarios: ScenarioRepository | None = scenarios

    def bulk_insert_features(
        self, features: Iterable[FeatureWrite]
    ) -> list[FeatureRow]:
        # Materialize once: the iterable may be a generator.
        writes = list(features)
        if not writes:
            return []

        # Caller-provided ids must be unique within a batch — DuckDB
        # rejects duplicate PKs with a ConstraintException, but the
        # error point is mid-loop after some rows have been retired.
        # Front-load the check so the user gets a clean error
        # instead of a partial-batch rollback.
        provided = [w.id for w in writes if w.id is not None]
        if provided and len(set(provided)) != len(provided):
            from collections import Counter

            from ghsci.storage.errors import PreconditionFailedError

            dups = [k for k, v in Counter(provided).items() if v > 1]
            raise PreconditionFailedError(
                f"FeatureWrite batch has duplicate caller-provided ids: "
                f"{[str(d) for d in dups]!r}",
            )

        now = datetime.now(UTC)
        new_ids: list[str] = []

        with atomic(self._con):
            for write in writes:
                # Codex M6 review #28: before retire-then-insert,
                # check if an existing current row already matches
                # this write's content (same identity tuple AND
                # same geometry/attrs/type/name). If so, leave it
                # alone — no retire, no insert, preserve the
                # existing feature_id. This makes re-applies of
                # unchanged content stable for downstream consumers
                # (notably scenarios that reference baseline
                # features by ``target_feature_id``).
                existing = self._con.execute(
                    "SELECT id, type_slug, name, attributes_json, "
                    "ST_AsHEXWKB(geometry) "
                    "FROM curated.feature "
                    "WHERE feature_type_id = ? AND source_id = ? "
                    "AND source_record_ref = ? AND is_current = TRUE",
                    [
                        str(write.feature_type_id),
                        str(write.source_id),
                        write.source_record_ref,
                    ],
                ).fetchone()
                new_attrs = write.attributes_json or {}
                if (
                    existing is not None
                    and existing[1] == write.type_slug
                    and existing[2] == write.name
                    and json.loads(existing[3] or "{}") == new_attrs
                    and (existing[4] or "").upper() == write.geometry_wkb_hex.upper()
                ):
                    new_ids.append(str(existing[0]))
                    continue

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

                # bulk_insert_features has three branches:
                # 1. Existing row matches identity AND content →
                #    no-op (handled above with ``continue``);
                #    preserves the existing id so re-applies of
                #    unchanged content keep scenarios stable
                #    (M6 fix #28).
                # 2. No existing current row: honor the caller's
                #    id. Deterministic ids (uuid5 from
                #    M6-fix-#28-aware loaders) flow through here
                #    so the very-first apply gets the stable id
                #    that the no-op path can match on re-apply.
                # 3. Existing row matches identity, content
                #    differs → retire + insert with FRESH uuid4.
                #    The deterministic id MUST NOT be reused here
                #    because it collides with the just-retired
                #    row's id AND with any historical retired row
                #    sharing the same identity tuple. Scenarios
                #    pointing at the old id see the retired row
                #    (existing M6 limitation, documented in
                #    ``loaders/runner.py``
                #    _open_or_reuse_ingestion_run).
                if existing is not None:
                    new_id = uuid4()
                else:
                    new_id = write.id if write.id is not None else uuid4()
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
        row = self._con.execute(
            f"SELECT {_READ_COLUMNS} FROM curated.feature WHERE id = ?",
            [str(feature_id)],
        ).fetchone()
        baseline = _row_from_tuple(row) if row is not None else None
        if scenario_id is None:
            if baseline is None:
                raise NotFoundError(str(feature_id))
            return baseline
        assert self._scenarios is not None, "scenario repo not bound"
        resolved = apply_feature_get_overlay(
            baseline=baseline,
            feature_id=feature_id,
            scenarios=self._scenarios,
            scenario_id=scenario_id,
        )
        if resolved is None:
            raise NotFoundError(str(feature_id))
        return resolved

    def list_current_features(
        self,
        *,
        feature_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[FeatureRow]:
        clauses = ["is_current = TRUE"]
        params: list[Any] = []
        if feature_type_slug is not None:
            clauses.append("type_slug = ?")
            params.append(feature_type_slug)

        sql = (
            f"SELECT {_READ_COLUMNS} FROM curated.feature "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at, id"
        )
        baseline_rows = self._con.execute(sql, params).fetchall()
        rows = [_row_from_tuple(r) for r in baseline_rows]

        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_feature_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                feature_type_slug=feature_type_slug,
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


__all__ = ["DuckdbFeatureRepository"]
