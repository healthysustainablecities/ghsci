"""DuckDB-backed ``IndicatorResultRepository``.

Duplicate-run guard on ``(indicator_slug, input_fingerprint, scenario_id)``
with ``status IN ('running','succeeded')`` is enforced at the
repository layer (DuckDB v1.5 has no partial unique indexes).

``write_indicator_results`` validates every ``feature_id`` against
``curated.feature`` inside the same transaction before inserting any
row, so a result row can never reference a nonexistent feature. The
SQL FK on ``curated.indicator_result.feature_id`` was deliberately
dropped in migration 0006 because DuckDB v1.x blocks UPDATEs on FK-
referenced parents; the application-layer check restores the same
referential integrity guarantee.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import DuplicateRunError, NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultSetId,
    IngestionRunId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRow,
    IndicatorResultSetRow,
)


def _aware(dt: Any) -> Any:
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)


_SET_COLUMNS = (
    "id, indicator_slug, task_id, scenario_id, source_ingestion_run_id, "
    "config_snapshot_id, parameters_hash, parameters_json, "
    "input_fingerprint, code_version, status, lineage_json, "
    "created_at, completed_at, network_mode"
)

_RESULT_COLUMNS = (
    "id, result_set_id, feature_id, value_type, value_numeric, "
    "value_text, value_json, unit, quality_flag, confidence, "
    "status, lineage_json, computed_at"
)


def _set_from_row(r: tuple[Any, ...]) -> IndicatorResultSetRow:
    return IndicatorResultSetRow(
        id=IndicatorResultSetId(r[0]),
        indicator_slug=r[1],
        task_id=TaskId(r[2]),
        scenario_id=ScenarioId(r[3]) if r[3] is not None else None,
        source_ingestion_run_id=IngestionRunId(r[4]) if r[4] is not None else None,
        config_snapshot_id=ConfigSnapshotId(r[5]),
        parameters_hash=r[6],
        parameters_json=json.loads(r[7]) if isinstance(r[7], str) else (r[7] or {}),
        input_fingerprint=r[8],
        code_version=r[9],
        status=r[10],
        lineage_json=json.loads(r[11]) if isinstance(r[11], str) else (r[11] or {}),
        created_at=_aware(r[12]),
        completed_at=_aware(r[13]),
        network_mode=r[14],
    )


def _result_from_row(r: tuple[Any, ...]) -> IndicatorResultRow:
    return IndicatorResultRow(
        result_set_id=IndicatorResultSetId(r[1]),
        feature_id=FeatureId(r[2]),
        value_type=r[3],
        value_numeric=r[4],
        value_text=r[5],
        value_json=json.loads(r[6]) if isinstance(r[6], str) else r[6],
        unit=r[7],
        quality_flag=r[8],
        confidence=r[9],
        status=r[10],
        lineage_json=(json.loads(r[11]) if isinstance(r[11], str) else (r[11] or {})),
        computed_at=_aware(r[12]),
    )


class DuckdbIndicatorResultRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def open_result_set(
        self,
        *,
        indicator_slug: str,
        task_id: TaskId,
        scenario_id: ScenarioId | None,
        config_snapshot_id: ConfigSnapshotId,
        parameters_hash: str,
        parameters_json: dict[str, Any],
        input_fingerprint: str,
        code_version: str,
        network_mode: str | None = None,
        source_ingestion_run_id: IngestionRunId | None = None,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        existing = self.find_active_result_set(
            indicator_slug=indicator_slug,
            input_fingerprint=input_fingerprint,
            scenario_id=scenario_id,
            network_mode=network_mode,
        )
        if existing is not None:
            raise DuplicateRunError(
                f"indicator_result_set already exists for slug={indicator_slug!r} "
                f"fingerprint={input_fingerprint!r} scenario={scenario_id} "
                f"mode={network_mode}",
                context={
                    "indicator_slug": indicator_slug,
                    "input_fingerprint": input_fingerprint,
                    "scenario_id": str(scenario_id) if scenario_id else None,
                    "network_mode": network_mode,
                    "existing_id": str(existing.id),
                },
            )

        new_id = uuid4()
        now = datetime.now(UTC)
        self._con.execute(
            f"INSERT INTO curated.indicator_result_set ({_SET_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, NULL, ?)",
            [
                str(new_id),
                indicator_slug,
                str(task_id),
                str(scenario_id) if scenario_id is not None else None,
                str(source_ingestion_run_id)
                if source_ingestion_run_id is not None
                else None,
                str(config_snapshot_id),
                parameters_hash,
                json.dumps(parameters_json or {}),
                input_fingerprint,
                code_version,
                json.dumps(lineage_json or {}),
                now,
                network_mode,
            ],
        )
        return self.get_result_set(IndicatorResultSetId(new_id))

    def write_indicator_results(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
    ) -> int:
        # Materialize once so we can validate feature_ids before
        # spending any transaction time.
        materialized = list(rows)

        with atomic(self._con):
            # Result-set existence check inside the transaction so a
            # concurrent (logical) delete can't slip between this
            # check and the inserts. Single-writer-per-project makes
            # the race theoretical, but the cost of being inside the
            # transaction is zero.
            existing = self._con.execute(
                "SELECT 1 FROM curated.indicator_result_set WHERE id = ?",
                [str(result_set_id)],
            ).fetchone()
            if existing is None:
                raise NotFoundError(str(result_set_id))

            # Application-layer FK validation for feature_id (the SQL
            # FK was dropped in migration 0006 because DuckDB v1.x
            # blocks UPDATEs on FK-referenced parents — see migration
            # comment). Validates every distinct feature_id in one
            # query so the cost stays O(unique features) regardless
            # of batch size.
            distinct_fids = {str(r.feature_id) for r in materialized}
            if distinct_fids:
                placeholders = ",".join(["?"] * len(distinct_fids))
                fid_params = list(distinct_fids)
                found_rows = self._con.execute(
                    f"SELECT id FROM curated.feature WHERE id IN ({placeholders})",
                    fid_params,
                ).fetchall()
                found = {str(r[0]) for r in found_rows}
                missing = distinct_fids - found
                if missing:
                    raise NotFoundError(
                        f"indicator_result references {len(missing)} unknown "
                        f"feature_id(s); first: {next(iter(missing))!r}",
                    )

            # Batched INSERT — the prior per-row execute() loop was
            # 95% of indicator runtime (~310ms for a 1176-row Family-1
            # indicator). DuckDB's `executemany` turned out to be
            # sugar for the same per-row loop; the real win is a
            # single `INSERT ... VALUES (...), (...), ...` statement.
            # Benchmark on 1176 rows: per-row loop 295ms, executemany
            # 294ms, single-VALUES 47ms (6x).
            #
            # Chunked at 1000 rows per statement so a million-row write
            # doesn't push DuckDB into pathological binder behaviour.
            if not materialized:
                return 0
            # Vectorized Arrow ingestion replaces parameterized
            # VALUES (...), (...) — same speedup as observation /
            # feature / feature_relationship (3-5x at scale). The
            # prior comment about "per-row vs single-VALUES" still
            # applies: this is the next step beyond single-VALUES.
            import pyarrow as _pa

            rs_id = str(result_set_id)
            n = len(materialized)
            table = _pa.table(
                {
                    "id": [str(uuid4()) for _ in materialized],
                    "result_set_id": [rs_id] * n,
                    "feature_id": [str(r.feature_id) for r in materialized],
                    "value_type": [r.value_type for r in materialized],
                    "value_numeric": [r.value_numeric for r in materialized],
                    "value_text": [r.value_text for r in materialized],
                    "value_json": [
                        json.dumps(r.value_json) if r.value_json is not None else None
                        for r in materialized
                    ],
                    "unit": [r.unit for r in materialized],
                    "quality_flag": [r.quality_flag for r in materialized],
                    "confidence": [r.confidence for r in materialized],
                    "status": [r.status for r in materialized],
                    "lineage_json": [
                        json.dumps(r.lineage_json or {}) for r in materialized
                    ],
                    "computed_at": [r.computed_at for r in materialized],
                }
            )
            self._con.register("_ires_bulk_insert", table)
            try:
                self._con.execute(
                    f"INSERT INTO curated.indicator_result ({_RESULT_COLUMNS}) "
                    f"SELECT {_RESULT_COLUMNS} FROM _ires_bulk_insert"
                )
            finally:
                self._con.unregister("_ires_bulk_insert")
        return len(materialized)

    def complete_result_set(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        existing = self._con.execute(
            "SELECT 1 FROM curated.indicator_result_set WHERE id = ?",
            [str(result_set_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(result_set_id))

        if lineage_json is None:
            self._con.execute(
                "UPDATE curated.indicator_result_set "
                "SET status = ?, completed_at = ? WHERE id = ?",
                [status, completed_at, str(result_set_id)],
            )
        else:
            self._con.execute(
                "UPDATE curated.indicator_result_set "
                "SET status = ?, completed_at = ?, lineage_json = ? "
                "WHERE id = ?",
                [
                    status,
                    completed_at,
                    json.dumps(lineage_json),
                    str(result_set_id),
                ],
            )
        return self.get_result_set(result_set_id)

    def get_result_set(
        self, result_set_id: IndicatorResultSetId
    ) -> IndicatorResultSetRow:
        row = self._con.execute(
            f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set WHERE id = ?",
            [str(result_set_id)],
        ).fetchone()
        if row is None:
            raise NotFoundError(str(result_set_id))
        return _set_from_row(row)

    def find_active_result_set(
        self,
        *,
        indicator_slug: str,
        input_fingerprint: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        # ``network_mode IS NOT DISTINCT FROM ?`` matches NULL↔NULL too, so the
        # travel-mode dimension folds into the dup-guard beside scenario_id.
        if scenario_id is None:
            row = self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set "
                "WHERE indicator_slug = ? AND input_fingerprint = ? "
                "AND scenario_id IS NULL "
                "AND network_mode IS NOT DISTINCT FROM ? "
                "AND status IN ('running', 'succeeded') LIMIT 1",
                [indicator_slug, input_fingerprint, network_mode],
            ).fetchone()
        else:
            row = self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set "
                "WHERE indicator_slug = ? AND input_fingerprint = ? "
                "AND scenario_id = ? "
                "AND network_mode IS NOT DISTINCT FROM ? "
                "AND status IN ('running', 'succeeded') LIMIT 1",
                [indicator_slug, input_fingerprint, str(scenario_id), network_mode],
            ).fetchone()
        return _set_from_row(row) if row is not None else None

    def find_current_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        if scenario_id is None:
            row = self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set "
                "WHERE indicator_slug = ? AND scenario_id IS NULL "
                "AND network_mode IS NOT DISTINCT FROM ? "
                "AND status = 'succeeded' "
                "ORDER BY completed_at DESC NULLS LAST LIMIT 1",
                [indicator_slug, network_mode],
            ).fetchone()
        else:
            row = self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set "
                "WHERE indicator_slug = ? AND scenario_id = ? "
                "AND network_mode IS NOT DISTINCT FROM ? "
                "AND status = 'succeeded' "
                "ORDER BY completed_at DESC NULLS LAST LIMIT 1",
                [indicator_slug, str(scenario_id), network_mode],
            ).fetchone()
        return _set_from_row(row) if row is not None else None

    def list_results(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[IndicatorResultRow]:
        existing = self._con.execute(
            "SELECT 1 FROM curated.indicator_result_set WHERE id = ?",
            [str(result_set_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(result_set_id))

        clauses = ["result_set_id = ?"]
        params: list[Any] = [str(result_set_id)]
        if cursor is not None:
            clauses.append(
                "feature_id > (SELECT feature_id FROM curated.indicator_result "
                " WHERE result_set_id = ? AND feature_id = ? LIMIT 1)"
            )
            params.extend([str(result_set_id), cursor])

        sql = (
            f"SELECT {_RESULT_COLUMNS} FROM curated.indicator_result "
            f"WHERE {' AND '.join(clauses)} ORDER BY feature_id"
        )
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        rows = self._con.execute(sql, params).fetchall()
        return [_result_from_row(r) for r in rows]

    def list_values_for_set(
        self,
        result_set_id: Any,
    ) -> dict[Any, float]:
        rows = self._con.execute(
            "SELECT feature_id, value_numeric FROM curated.indicator_result "
            "WHERE result_set_id = ? AND value_numeric IS NOT NULL",
            [str(result_set_id)],
        ).fetchall()
        return {FeatureId(r[0]): float(r[1]) for r in rows}

    def aggregate_by_parent(
        self,
        result_set_id: Any,
        *,
        parent_type_slug: str,
        relationship_kind: str = "spatial_containment",
        agg: str = "mean",
        scenario_id: Any = None,
    ) -> dict[Any, float]:
        """SQL-pushdown: per-parent ``AVG(value_numeric)`` joined
        through current ``spatial_containment`` relationships.

        Profile (Slice 2 baseline) showed the row-materialisation
        path costs ~960ms on Las-Palmas-scale Family-4 indicators
        — 28% UUID construction, 20% Pydantic, 9% JSON, < 2%
        actual kernel math. This method skips all of that and runs
        a single hash-aggregation query against DuckDB.

        Returns ``{parent_feature_id: float}``; NULL aggregates are
        dropped (mirrors ``grouped_mean`` semantics that emits no
        result row when all upstream values are None/NaN).
        """
        from ghsci.storage.errors import PreconditionFailedError

        if agg != "mean":
            raise PreconditionFailedError(
                f"aggregate_by_parent: agg={agg!r} not implemented; "
                "v1 supports 'mean' only"
            )
        # Scenario overlay support deferred (mirrors the wider
        # scenario plumbing in the worker — composites under a
        # non-baseline scenario_id are still resolved per-row).
        if scenario_id is not None:
            raise PreconditionFailedError(
                "aggregate_by_parent: scenario_id != None not supported in v1; "
                "the worker falls back to the row-materialisation path under "
                "scenarios."
            )

        existing = self._con.execute(
            "SELECT 1 FROM curated.indicator_result_set WHERE id = ?",
            [str(result_set_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(result_set_id))

        # Single hash-aggregate query. The JOIN to curated.feature
        # filters parents by type_slug; the JOIN to
        # feature_relationship filters edges to the requested kind
        # and current rows. DuckDB's planner pushes the predicate
        # down so the aggregation only sees rows that survive both
        # filters.
        sql = (
            "SELECT fr.parent_feature_id, AVG(ir.value_numeric) "
            "FROM curated.indicator_result ir "
            "JOIN curated.feature_relationship fr "
            "  ON fr.child_feature_id = ir.feature_id "
            "JOIN curated.feature parent "
            "  ON parent.id = fr.parent_feature_id "
            "WHERE ir.result_set_id = ? "
            "  AND ir.value_numeric IS NOT NULL "
            "  AND fr.is_current = TRUE "
            "  AND fr.scenario_id IS NULL "
            "  AND fr.relationship_kind = ? "
            "  AND parent.is_current = TRUE "
            "  AND parent.type_slug = ? "
            "GROUP BY fr.parent_feature_id"
        )
        rows = self._con.execute(
            sql, [str(result_set_id), relationship_kind, parent_type_slug]
        ).fetchall()
        # DuckDB returns the UUID column as a python UUID object; keep
        # as FeatureId by passing through the existing wrapper (UUID
        # objects accepted directly by NewType FeatureId).
        from ghsci.storage.ids import FeatureId

        return {FeatureId(r[0]): float(r[1]) for r in rows if r[1] is not None}

    def aggregate_weighted_by_parent(
        self,
        result_set_id: Any,
        *,
        parent_type_slug: str,
        weight_attribute_key: str,
        weight_feature_type_slug: str,
        relationship_kind: str = "spatial_containment",
        scenario_id: Any = None,
    ) -> dict[Any, float]:
        """Pattern F (Family 5): per-parent population-weighted mean
        via one DuckDB query. Same SQL-pushdown shape as
        ``aggregate_by_parent`` but with a JOIN to ``observation`` to
        carry the per-feature weight column.
        """
        from ghsci.storage.errors import PreconditionFailedError
        from ghsci.storage.ids import FeatureId

        if scenario_id is not None:
            raise PreconditionFailedError(
                "aggregate_weighted_by_parent: scenario_id != None not supported in v1"
            )
        existing = self._con.execute(
            "SELECT 1 FROM curated.indicator_result_set WHERE id = ?",
            [str(result_set_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(result_set_id))

        sql = (
            "SELECT fr.parent_feature_id, "
            "       SUM(ir.value_numeric * obs.value_numeric) "
            "       / NULLIF(SUM(obs.value_numeric), 0) "
            "FROM curated.indicator_result ir "
            "JOIN curated.observation obs "
            "  ON obs.feature_id = ir.feature_id "
            " AND obs.attribute_key = ? "
            " AND obs.is_current = TRUE "
            "JOIN curated.feature child "
            "  ON child.id = ir.feature_id "
            " AND child.type_slug = ? "
            " AND child.is_current = TRUE "
            "JOIN curated.feature_relationship fr "
            "  ON fr.child_feature_id = ir.feature_id "
            "JOIN curated.feature parent "
            "  ON parent.id = fr.parent_feature_id "
            "WHERE ir.result_set_id = ? "
            "  AND ir.value_numeric IS NOT NULL "
            "  AND obs.value_numeric IS NOT NULL "
            "  AND fr.is_current = TRUE "
            "  AND fr.scenario_id IS NULL "
            "  AND fr.relationship_kind = ? "
            "  AND parent.is_current = TRUE "
            "  AND parent.type_slug = ? "
            "GROUP BY fr.parent_feature_id"
        )
        rows = self._con.execute(
            sql,
            [
                weight_attribute_key,
                weight_feature_type_slug,
                str(result_set_id),
                relationship_kind,
                parent_type_slug,
            ],
        ).fetchall()
        return {FeatureId(r[0]): float(r[1]) for r in rows if r[1] is not None}


__all__ = ["DuckdbIndicatorResultRepository"]
