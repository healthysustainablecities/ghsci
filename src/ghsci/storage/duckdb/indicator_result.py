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
import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

import duckdb

from ghsci.performance import task_performance_phase
from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.duckdb._shared import (
    bulk_insert_arrow,
    fetch_all_dicts,
    fetch_one_dict,
    json_field,
    quote_literal,
    validate_feature_ids_exist,
)
from ghsci.storage.duckdb.geoparquet import PARQUET_COPY_OPTIONS
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import (
    DuplicateRunError,
    NotFoundError,
    PreconditionFailedError,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultGenerationId,
    IndicatorResultSetId,
    IngestionRunId,
    ScenarioId,
    TaskRunId,
    new_row_id,
)
from ghsci.storage.interfaces.indicator_result import (
    EPHEMERAL_GRAIN_LINEAGE_KEY,
    IndicatorResultBatch,
    IndicatorResultGenerationRow,
    IndicatorResultRow,
    IndicatorResultSetRow,
    ResultRetentionReport,
)
from ghsci.storage.row_mapping import indicator_result_row, indicator_result_set_row

if TYPE_CHECKING:
    from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection


def _scenario_predicate(scenario_id: ScenarioId | None) -> tuple[str, list[Any]]:
    """WHERE-fragment + bind params for the nullable ``scenario_id`` dimension.
    Single source of truth for the ``IS NULL`` vs ``= ?`` split shared by the
    result-set finders (paired with ``network_mode IS NOT DISTINCT FROM ?``)."""
    if scenario_id is None:
        return "scenario_id IS NULL", []
    return "scenario_id = ?", [str(scenario_id)]


_SET_COLUMNS = (
    "id, indicator_slug, task_run_id, scenario_id, source_ingestion_run_id, "
    "config_snapshot_id, parameters_hash, parameters_json, "
    "input_fingerprint, code_version, status, lineage_json, "
    "created_at, completed_at, network_mode"
)

_RESULT_COLUMNS = (
    "id, result_set_id, feature_id, value_type, value_numeric, "
    "value_text, value_json, unit, quality_flag, confidence, "
    "status, lineage_json, computed_at"
)

_RESULT_WRITE_CHUNK_SIZE = 10_000


def _set_from_dict(d: dict[str, Any]) -> IndicatorResultSetRow:
    return indicator_result_set_row(d, json_of=json_field, aware=_aware)


def _result_from_dict(d: dict[str, Any]) -> IndicatorResultRow:
    return indicator_result_row(d, json_of=json_field, aware=_aware)


class DuckdbIndicatorResultRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def validate_feature_ids(self, feature_ids: Iterable[FeatureId]) -> None:
        with atomic(self._con):
            for chunk in batched(feature_ids, _RESULT_WRITE_CHUNK_SIZE):
                validate_feature_ids_exist(
                    self._con, {str(fid) for fid in chunk}, entity="indicator_result"
                )

    def open_result_set(
        self,
        *,
        indicator_slug: str,
        task_run_id: TaskRunId,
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
        with atomic(self._con):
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

            new_id = new_row_id()
            now = datetime.now(UTC)
            self._con.execute(
                f"INSERT INTO curated.indicator_result_set ({_SET_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, NULL, ?)",
                [
                    str(new_id),
                    indicator_slug,
                    str(task_run_id),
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
        with atomic(self._con):
            self._ensure_result_set_exists(result_set_id)
            return self._write_indicator_results_iter(
                result_set_id,
                rows,
                chunk_size=_RESULT_WRITE_CHUNK_SIZE,
            )

    def write_results_and_complete(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
        *,
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        with atomic(self._con):
            self._ensure_result_set_exists(result_set_id)
            self._write_indicator_results_iter(
                result_set_id,
                rows,
                chunk_size=_RESULT_WRITE_CHUNK_SIZE,
            )
            return self.complete_result_set(
                result_set_id,
                status="succeeded",
                completed_at=completed_at,
                lineage_json=lineage_json,
            )

    def write_batch_and_complete(
        self,
        result_set_id: IndicatorResultSetId,
        batch: IndicatorResultBatch,
        *,
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        with atomic(self._con):
            self._ensure_result_set_exists(result_set_id)
            self._write_indicator_result_batch(result_set_id, batch)
            return self.complete_result_set(
                result_set_id,
                status="succeeded",
                completed_at=completed_at,
                lineage_json=lineage_json,
            )

    def _write_indicator_result_batch(
        self,
        result_set_id: IndicatorResultSetId,
        batch: IndicatorResultBatch,
    ) -> int:
        """Validate and insert one Arrow-compatible batch without row models."""
        import pyarrow as pa

        columns: dict[str, Any] = {
            # Feed UUID strings directly into Arrow instead of retaining a
            # second city-sized Python string list beside the kernel's feature
            # IDs and Arrow buffers.
            "feature_id": pa.array(
                (str(feature_id) for feature_id in batch.feature_ids),
                type=pa.string(),
            ),
            "value_numeric": batch.values,
        }
        quality_is_scalar = isinstance(batch.quality_flags, str)
        if not quality_is_scalar:
            columns["quality_flag"] = batch.quality_flags
        relation = "_ires_columnar_batch"
        self._con.register(relation, pa.table(columns))
        try:
            with task_performance_phase("persist_results.validate_batch"):
                duplicates = self._con.execute(
                    f"SELECT feature_id FROM {relation} "
                    "GROUP BY feature_id HAVING count(*) > 1 LIMIT 5"
                ).fetchall()
                if duplicates:
                    examples = sorted(str(row[0]) for row in duplicates)
                    raise PreconditionFailedError(
                        "indicator_result batch feature_ids must be unique; "
                        f"examples: {examples}",
                        context={"duplicate_feature_ids": examples},
                    )
                missing = self._con.execute(
                    f"SELECT b.feature_id FROM {relation} b "
                    "LEFT JOIN curated.feature f "
                    "ON f.id = CAST(b.feature_id AS UUID) "
                    "WHERE f.id IS NULL LIMIT 5"
                ).fetchall()
                if missing:
                    raise NotFoundError(
                        "indicator_result batch references unknown feature_id(s): "
                        f"{sorted(str(row[0]) for row in missing)}"
                    )

            quality_sql = "?" if quality_is_scalar else "quality_flag"
            params: list[Any] = [
                str(result_set_id),
                batch.value_type,
                batch.unit,
            ]
            if quality_is_scalar:
                params.append(batch.quality_flags)
            params.extend(
                [
                    batch.confidence,
                    json.dumps(batch.lineage_json),
                    batch.computed_at,
                ]
            )
            with task_performance_phase("persist_results.insert_batch"):
                self._con.execute(
                    "INSERT INTO curated.indicator_result ("
                    f"{_RESULT_COLUMNS}) "
                    "SELECT uuid(), CAST(? AS UUID), CAST(feature_id AS UUID), "
                    "?, value_numeric, NULL, NULL, ?, "
                    f"{quality_sql}, ?, 'ok', CAST(? AS JSON), ? "
                    f"FROM {relation}",
                    params,
                )
        finally:
            self._con.unregister(relation)
        return len(batch.feature_ids)

    def _ensure_result_set_exists(self, result_set_id: IndicatorResultSetId) -> None:
        existing = self._con.execute(
            "SELECT 1 FROM curated.indicator_result_set WHERE id = ?",
            [str(result_set_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(result_set_id))

    def _write_indicator_results_iter(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
        *,
        chunk_size: int,
    ) -> int:
        seen_feature_ids: set[str] = set()
        chunk: list[IndicatorResultRow] = []
        written = 0
        for row in rows:
            chunk.append(row)
            if len(chunk) >= chunk_size:
                written += self._write_indicator_results_chunk(
                    result_set_id, chunk, seen_feature_ids
                )
                chunk = []
        if chunk:
            written += self._write_indicator_results_chunk(
                result_set_id, chunk, seen_feature_ids
            )
        return written

    def _write_indicator_results_chunk(
        self,
        result_set_id: IndicatorResultSetId,
        materialized: list[IndicatorResultRow],
        seen_feature_ids: set[str],
    ) -> int:
        duplicate_feature_ids: set[str] = set()
        for r in materialized:
            fid = str(r.feature_id)
            if fid in seen_feature_ids:
                duplicate_feature_ids.add(fid)
            else:
                seen_feature_ids.add(fid)
        if duplicate_feature_ids:
            examples = sorted(duplicate_feature_ids)[:5]
            raise PreconditionFailedError(
                "indicator_result rows must be unique per "
                f"(result_set_id, feature_id); duplicate feature_id(s): {examples}",
                context={
                    "result_set_id": str(result_set_id),
                    "duplicate_feature_ids": examples,
                    "duplicate_count": len(duplicate_feature_ids),
                },
            )

        # Application-layer FK validation for feature_id (SQL FK dropped in
        # migration 0006 because DuckDB v1.x blocks UPDATEs on FK-referenced
        # parents). Validate each bounded chunk before writing it.
        # Dotted phases = nested breakdown of the worker's ``persist_results``
        # span (excluded from top-level wall reconciliation).
        with task_performance_phase("persist_results.validate_features"):
            validate_feature_ids_exist(
                self._con,
                {str(r.feature_id) for r in materialized},
                entity="indicator_result",
            )

        rs_id = str(result_set_id)
        n = len(materialized)
        with task_performance_phase("persist_results.arrow_build"):
            columns = {
                "id": [str(new_row_id()) for _ in materialized],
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
        with task_performance_phase("persist_results.insert"):
            bulk_insert_arrow(
                self._con,
                relation="_ires_bulk_insert",
                columns=columns,
                insert_sql=(
                    f"INSERT INTO curated.indicator_result ({_RESULT_COLUMNS}) "
                    f"SELECT {_RESULT_COLUMNS} FROM _ires_bulk_insert"
                ),
            )
        return n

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

    def publish_generation(
        self,
        *,
        generation_id: IndicatorResultGenerationId,
        scenario_id: ScenarioId | None,
        network_mode: str | None,
        config_snapshot_id: ConfigSnapshotId,
        result_set_ids: Sequence[IndicatorResultSetId],
        published_at: datetime,
    ) -> IndicatorResultGenerationRow:
        """Validate an immutable manifest, then swap one serving pointer."""
        ids = [str(value) for value in result_set_ids]
        if len(ids) != len(set(ids)):
            raise PreconditionFailedError(
                "indicator result generation contains duplicate result_set_ids"
            )
        with atomic(self._con):
            existing = self._generation(generation_id)
            if existing is not None:
                requested = set(ids)
                actual = {str(value) for value in existing.result_set_ids.values()}
                if (
                    existing.scenario_id != scenario_id
                    or existing.network_mode != network_mode
                    or existing.config_snapshot_id != config_snapshot_id
                    or actual != requested
                ):
                    raise PreconditionFailedError(
                        f"indicator result generation {generation_id} already exists "
                        "with different metadata or members"
                    )
                self._point_generation(
                    generation_id=generation_id,
                    scenario_id=scenario_id,
                    network_mode=network_mode,
                    published_at=existing.published_at,
                )
                return existing

            members: list[IndicatorResultSetRow] = []
            if ids:
                placeholders = ", ".join("?" for _ in ids)
                rows = fetch_all_dicts(
                    self._con.execute(
                        f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set "
                        f"WHERE id IN ({placeholders})",
                        ids,
                    )
                )
                members = [_set_from_dict(row) for row in rows]
            if len(members) != len(ids):
                raise NotFoundError(
                    "indicator result generation references unknown set"
                )
            by_slug = {member.indicator_slug: member for member in members}
            if len(by_slug) != len(members):
                raise PreconditionFailedError(
                    "indicator result generation has more than one set for an indicator"
                )
            invalid = [
                member
                for member in members
                if member.status != "succeeded"
                or member.scenario_id != scenario_id
                or member.network_mode != network_mode
            ]
            if invalid:
                raise PreconditionFailedError(
                    "indicator result generation members must be succeeded and match "
                    "its scenario/network mode"
                )

            self._con.execute(
                "INSERT INTO curated.indicator_result_generation "
                "(id, scenario_id, network_mode, config_snapshot_id, published_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    str(generation_id),
                    str(scenario_id) if scenario_id is not None else None,
                    network_mode,
                    str(config_snapshot_id),
                    published_at,
                ],
            )
            if members:
                self._con.executemany(
                    "INSERT INTO curated.indicator_result_generation_member "
                    "(generation_id, indicator_slug, result_set_id) VALUES (?, ?, ?)",
                    [
                        (str(generation_id), member.indicator_slug, str(member.id))
                        for member in members
                    ],
                )
            self._point_generation(
                generation_id=generation_id,
                scenario_id=scenario_id,
                network_mode=network_mode,
                published_at=published_at,
            )
            published = self._generation(generation_id)
            assert published is not None
            return published

    def _point_generation(
        self,
        *,
        generation_id: IndicatorResultGenerationId,
        scenario_id: ScenarioId | None,
        network_mode: str | None,
        published_at: datetime,
    ) -> None:
        self._con.execute(
            "DELETE FROM curated.indicator_result_publication "
            "WHERE scenario_id IS NOT DISTINCT FROM ? "
            "AND network_mode IS NOT DISTINCT FROM ?",
            [str(scenario_id) if scenario_id is not None else None, network_mode],
        )
        self._con.execute(
            "INSERT INTO curated.indicator_result_publication "
            "(scenario_id, network_mode, generation_id, published_at) "
            "VALUES (?, ?, ?, ?)",
            [
                str(scenario_id) if scenario_id is not None else None,
                network_mode,
                str(generation_id),
                published_at,
            ],
        )

    def _generation(
        self, generation_id: IndicatorResultGenerationId
    ) -> IndicatorResultGenerationRow | None:
        row = fetch_one_dict(
            self._con.execute(
                "SELECT id, scenario_id, network_mode, config_snapshot_id, "
                "published_at FROM curated.indicator_result_generation WHERE id = ?",
                [str(generation_id)],
            )
        )
        if row is None:
            return None
        members = self._con.execute(
            "SELECT indicator_slug, result_set_id "
            "FROM curated.indicator_result_generation_member "
            "WHERE generation_id = ? ORDER BY indicator_slug",
            [str(generation_id)],
        ).fetchall()
        return IndicatorResultGenerationRow(
            id=IndicatorResultGenerationId(row["id"]),
            scenario_id=(
                ScenarioId(row["scenario_id"])
                if row["scenario_id"] is not None
                else None
            ),
            network_mode=row["network_mode"],
            config_snapshot_id=ConfigSnapshotId(row["config_snapshot_id"]),
            result_set_ids={
                str(slug): IndicatorResultSetId(result_set_id)
                for slug, result_set_id in members
            },
            published_at=_aware(row["published_at"]),
        )

    def get_result_set(
        self, result_set_id: IndicatorResultSetId
    ) -> IndicatorResultSetRow:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set WHERE id = ?",
                [str(result_set_id)],
            )
        )
        if row is None:
            raise NotFoundError(str(result_set_id))
        return _set_from_dict(row)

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
        scen_clause, scen_params = _scenario_predicate(scenario_id)
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set "
                f"WHERE indicator_slug = ? AND input_fingerprint = ? AND {scen_clause} "
                "AND network_mode IS NOT DISTINCT FROM ? "
                "AND status IN ('running', 'succeeded') LIMIT 1",
                [indicator_slug, input_fingerprint, *scen_params, network_mode],
            )
        )
        return _set_from_dict(row) if row is not None else None

    def find_current_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        scen_clause, scen_params = _scenario_predicate(scenario_id)
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM serving.indicator_result_set_v "
                f"WHERE indicator_slug = ? AND {scen_clause} "
                "AND network_mode IS NOT DISTINCT FROM ? "
                "LIMIT 1",
                [indicator_slug, *scen_params, network_mode],
            )
        )
        return _set_from_dict(row) if row is not None else None

    def find_latest_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        scen_clause, scen_params = _scenario_predicate(scenario_id)
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM curated.indicator_result_set "
                f"WHERE indicator_slug = ? AND {scen_clause} "
                "AND network_mode IS NOT DISTINCT FROM ? "
                "AND status = 'succeeded' "
                "ORDER BY completed_at DESC NULLS LAST, created_at DESC, id DESC "
                "LIMIT 1",
                [indicator_slug, *scen_params, network_mode],
            )
        )
        return _set_from_dict(row) if row is not None else None

    def current_succeeded_sets_by_slug(
        self,
        *,
        network_mode: str,
        scenario_id: ScenarioId | None = None,
    ) -> dict[str, IndicatorResultSetRow]:
        # One query over the deduped serving view (status='succeeded', current per
        # slug/scenario/mode) — no per-slug loop.
        scen_clause, scen_params = _scenario_predicate(scenario_id)
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_SET_COLUMNS} FROM serving.indicator_result_set_v "
                f"WHERE {scen_clause} AND network_mode IS NOT DISTINCT FROM ?",
                [*scen_params, network_mode],
            )
        )
        sets = [_set_from_dict(r) for r in rows]
        return {s.indicator_slug: s for s in sets}

    def reconcile_orphaned(self) -> int:
        count_row = self._con.execute(
            "SELECT COUNT(*) FROM curated.indicator_result_set WHERE status = 'running'"
        ).fetchone()
        count = int(count_row[0]) if count_row is not None else 0
        self._con.execute(
            "UPDATE curated.indicator_result_set "
            "SET status = 'failed', completed_at = ?, "
            'lineage_json = \'{"reason":"orphaned"}\' '
            "WHERE status = 'running'",
            [datetime.now(UTC)],
        )
        return count

    def delete_all(self) -> int:
        count_row = self._con.execute(
            "SELECT COUNT(*) FROM curated.indicator_result_set"
        ).fetchone()
        count = int(count_row[0]) if count_row is not None else 0
        # Child rows first (FKs were dropped in migration 0006, but keep the
        # delete order semantically correct). Both statements in one transaction.
        with atomic(self._con):
            self._con.execute("DELETE FROM curated.indicator_result_publication")
            self._con.execute("DELETE FROM curated.indicator_result_generation_member")
            self._con.execute("DELETE FROM curated.indicator_result_generation")
            self._con.execute("DELETE FROM curated.indicator_result")
            self._con.execute("DELETE FROM curated.indicator_result_set")
        return count

    # SQL for the sets retention keeps: members of any PUBLISHED generation
    # (the serving pointer), the newest succeeded set per (slug, scenario,
    # mode) (the planner's private-build reuse read), and every non-terminal
    # set. Everything else is history nothing reads.
    _EPHEMERAL_KEY_PATH = "'$." + EPHEMERAL_GRAIN_LINEAGE_KEY + "'"

    _KEEP_SETS_SQL = """
        SELECT member.result_set_id AS id
        FROM curated.indicator_result_publication AS publication
        JOIN curated.indicator_result_generation_member AS member
          ON member.generation_id = publication.generation_id
        UNION
        SELECT id FROM (
            SELECT id, ROW_NUMBER() OVER (
                PARTITION BY indicator_slug, scenario_id, network_mode
                ORDER BY completed_at DESC NULLS LAST, created_at DESC, id DESC
            ) AS _rank
            FROM curated.indicator_result_set
            WHERE status = 'succeeded'
        ) WHERE _rank = 1
        UNION
        SELECT id FROM curated.indicator_result_set
        WHERE status NOT IN ('succeeded', 'failed', 'cancelled')
    """

    def prune_result_history(
        self,
        *,
        ephemeral_slugs_to_grain: Mapping[str, str],
        dry_run: bool = False,
    ) -> ResultRetentionReport:
        def one(sql: str, params: list[Any] | None = None) -> int:
            row = self._con.execute(sql, params or []).fetchone()
            return int(row[0]) if row is not None else 0

        slugs = sorted(ephemeral_slugs_to_grain)
        slug_placeholders = ", ".join("?" for _ in slugs)
        superseded_rows = one(
            "SELECT COUNT(*) FROM curated.indicator_result "
            f"WHERE result_set_id NOT IN ({self._KEEP_SETS_SQL})"
        )
        superseded_sets = one(
            "SELECT COUNT(*) FROM curated.indicator_result_set "
            f"WHERE id NOT IN ({self._KEEP_SETS_SQL})"
        )
        orphan_generations = one(
            "SELECT COUNT(*) FROM curated.indicator_result_generation "
            "WHERE id NOT IN (SELECT generation_id "
            "FROM curated.indicator_result_publication)"
        )
        ephemeral_rows = 0
        stamped = 0
        if slugs:
            ephemeral_rows = one(
                "SELECT COUNT(*) FROM curated.indicator_result WHERE result_set_id IN "
                "(SELECT id FROM curated.indicator_result_set "
                f" WHERE indicator_slug IN ({slug_placeholders})"
                f" AND id IN ({self._KEEP_SETS_SQL})) ",
                list(slugs),
            )
            stamped = one(
                "SELECT COUNT(*) FROM curated.indicator_result_set "
                f"WHERE indicator_slug IN ({slug_placeholders}) "
                f"AND id IN ({self._KEEP_SETS_SQL}) "
                f"AND json_extract(lineage_json, {self._EPHEMERAL_KEY_PATH}) IS NULL",
                list(slugs),
            )
        report = ResultRetentionReport(
            superseded_sets_deleted=superseded_sets,
            superseded_rows_deleted=superseded_rows,
            ephemeral_rows_deleted=ephemeral_rows,
            ephemeral_sets_stamped=stamped,
            orphan_generations_deleted=orphan_generations,
            dry_run=dry_run,
        )
        if dry_run:
            return report

        with atomic(self._con):
            # Orphan generation manifests first — mirrors the Postgres twin,
            # where the member table carries a real FK to the sets.
            self._con.execute(
                "DELETE FROM curated.indicator_result_generation_member "
                "WHERE generation_id NOT IN (SELECT generation_id "
                "FROM curated.indicator_result_publication)"
            )
            self._con.execute(
                "DELETE FROM curated.indicator_result_generation "
                "WHERE id NOT IN (SELECT generation_id "
                "FROM curated.indicator_result_publication)"
            )
            self._con.execute(
                "DELETE FROM curated.indicator_result "
                f"WHERE result_set_id NOT IN ({self._KEEP_SETS_SQL})"
            )
            self._con.execute(
                "DELETE FROM curated.indicator_result_set "
                f"WHERE id NOT IN ({self._KEEP_SETS_SQL})"
            )
            if slugs:
                self._con.execute(
                    "DELETE FROM curated.indicator_result WHERE result_set_id IN "
                    "(SELECT id FROM curated.indicator_result_set "
                    f" WHERE indicator_slug IN ({slug_placeholders}))",
                    list(slugs),
                )
                # Stamp the surviving sets rowless-BY-DESIGN, valued with the
                # grain — exactly the marker the worker writes — so a later
                # run's duplicate guard hands consumers the rebuild hook
                # instead of reading an inexplicable empty set.
                for slug in slugs:
                    self._con.execute(
                        "UPDATE curated.indicator_result_set "
                        "SET lineage_json = json_merge_patch("
                        "  COALESCE(lineage_json, '{}'), ?) "
                        "WHERE indicator_slug = ? "
                        f"AND json_extract(lineage_json, {self._EPHEMERAL_KEY_PATH}) "
                        "IS NULL",
                        [
                            json.dumps(
                                {
                                    EPHEMERAL_GRAIN_LINEAGE_KEY: (
                                        ephemeral_slugs_to_grain[slug]
                                    )
                                }
                            ),
                            slug,
                        ],
                    )
        return report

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

        rows = fetch_all_dicts(self._con.execute(sql, params))
        return [_result_from_dict(r) for r in rows]

    def list_values_for_set(
        self,
        result_set_id: Any,
        *,
        include_nulls: bool = False,
    ) -> dict[Any, float | None]:
        # ``include_nulls`` mirrors ObservationRepository.list_current_values:
        # default drops NULL value_numeric; legacy consumers need the NULL
        # feature_ids to detect an all-null upstream column.
        null_filter = "" if include_nulls else " AND value_numeric IS NOT NULL"
        rows = self._con.execute(
            "SELECT feature_id, value_numeric FROM curated.indicator_result "
            f"WHERE result_set_id = ?{null_filter}",
            [str(result_set_id)],
        ).fetchall()
        return {
            FeatureId(r[0]): (float(r[1]) if r[1] is not None else None) for r in rows
        }

    def aggregate_by_parent(
        self,
        result_set_id: Any,
        *,
        parent_type_slug: str,
        relationship_kind: str = "spatial_containment",
        agg: str = "mean",
        scenario_id: Any = None,
    ) -> dict[Any, float]:
        """SQL-pushdown: per-parent mean of ``value_numeric`` joined
        through current ``spatial_containment`` relationships.

        Profile (Slice 2 baseline) showed the row-materialisation
        path costs ~960ms on Las-Palmas-scale Family-4 indicators
        — 28% UUID construction, 20% Pydantic, 9% JSON, < 2%
        actual kernel math. This method skips all of that: one
        hash-aggregation query against DuckDB, then one ``math.fsum``
        per parent.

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
        # filters. The query collects each parent's values and Python
        # sums them with ``math.fsum``: AVG added them in whatever
        # order the parallel hash aggregate delivered — threads and
        # table layout — so two runs on identical inputs differed in
        # the last bit. A correctly rounded sum has no order to depend
        # on (docs/architecture/24_INDICATOR_PERFORMANCE.md).
        sql = (
            "SELECT fr.parent_feature_id::VARCHAR, list(ir.value_numeric) "
            "FROM curated.indicator_result ir "
            "JOIN curated.feature_relationship fr "
            "  ON fr.child_feature_id = ir.feature_id "
            "JOIN curated.feature parent "
            "  ON parent.id = fr.parent_feature_id "
            "WHERE ir.result_set_id = ? "
            "  AND ir.value_numeric IS NOT NULL "
            "  AND isfinite(ir.value_numeric) "
            "  AND fr.is_current = TRUE "
            "  AND fr.scenario_id IS NULL "
            "  AND fr.relationship_kind = ? "
            "  AND parent.is_current = TRUE "
            "  AND parent.type_slug = ? "
            "GROUP BY fr.parent_feature_id"
        )
        # Fetched as Arrow: fetchall would build a Python float per value up
        # front (~100 ms per million); this way only the parent being summed
        # has Python floats. Every project backend holds the thread-safe
        # wrapper (backend.py wraps the connection it opens).
        table = cast("ThreadSafeConnection", self._con).execute_arrow(
            sql, [str(result_set_id), relationship_kind, parent_type_slug]
        )
        lists = table.column(1).combine_chunks()
        values = lists.values.to_numpy()
        bounds = lists.offsets.to_numpy().tolist()
        return {
            FeatureId(UUID(parent)): math.fsum(values[start:end].tolist())
            / (end - start)
            for parent, start, end in zip(
                table.column(0).to_pylist(), bounds[:-1], bounds[1:], strict=True
            )
        }

    def aggregate_weighted_by_parent(
        self,
        result_set_id: Any,
        *,
        parent_type_slug: str,
        weight_attribute_key: str,
        weight_feature_type_slug: str,
        weight_multiplier_feature_attribute: str | None = None,
        keep_null_weights: bool = False,
        relationship_kind: str = "spatial_containment",
        scenario_id: Any = None,
    ) -> dict[Any, float]:
        """Per-parent population-weighted mean, ``SUM(v·w·m) / SUM(w·m)``, in one query.

        ``weight_multiplier_feature_attribute`` names a key in the child's
        ``attributes_json`` (``analysis_region_overlap_fraction``) whose value scales
        the weight. Population is extensive, so a grid cell half inside the analysis
        region brings half its people to the city's mean. Omit it and the mean is the
        plain ``SUM(v·w)/SUM(w)``.

        This is the **baseline** path; under a scenario overlay the same arithmetic
        runs in Python (``grouped_population_weighted_mean``). Both are held to the
        rules in ``ghsci.indicators._weights``, and both raise through the *same*
        helpers below — so a bad weight produces one message, not two dialects of one.
        """
        from ghsci.indicators._weights import (
            validated_multiplier,
            validated_population_weight,
        )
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

        # The participating set, once. A child participates when it has a containment
        # edge into a parent of the right type AND a finite indicator value. Note the
        # LEFT JOIN to observation: an INNER JOIN (what this used to do) structurally
        # cannot see a *missing* weight — it just drops the child, quietly shrinking
        # the city. Missing population is not zero population, and detecting it at all
        # requires the outer join.
        multiplier_expr = (
            "TRY_CAST(child.attributes_json ->> ? AS DOUBLE)"
            if weight_multiplier_feature_attribute is not None
            else "1.0"
        )
        multiplier_params: list[Any] = (
            [f"$.{weight_multiplier_feature_attribute}"]
            if weight_multiplier_feature_attribute is not None
            else []
        )
        # ``keep_null_weights`` (legacy's denominator): a child with no value stays in
        # the participating set, flagged, so its weight reaches the denominator and
        # its numerator term is left out. Off, the set is the valued children only,
        # and the statement is what it always was.
        has_value = "ir.value_numeric IS NOT NULL AND isfinite(ir.value_numeric)"
        participating = (
            "WITH participating AS ("
            "  SELECT ir.feature_id AS child_id, "
            "         fr.parent_feature_id AS parent_id, "
            "         ir.value_numeric AS value, "
            + (f"         ({has_value}) AS has_value, " if keep_null_weights else "")
            + "         obs.value_numeric AS weight, "
            f"        {multiplier_expr} AS multiplier "
            "  FROM curated.indicator_result ir "
            "  JOIN curated.feature child "
            "    ON child.id = ir.feature_id "
            "   AND child.type_slug = ? "
            "   AND child.is_current = TRUE "
            "  JOIN curated.feature_relationship fr "
            "    ON fr.child_feature_id = ir.feature_id "
            "  JOIN curated.feature parent "
            "    ON parent.id = fr.parent_feature_id "
            "  LEFT JOIN curated.observation obs "
            "    ON obs.feature_id = ir.feature_id "
            "   AND obs.attribute_key = ? "
            "   AND obs.is_current = TRUE "
            "  WHERE ir.result_set_id = ? "
            + ("" if keep_null_weights else f"    AND {has_value} ")
            + "    AND fr.is_current = TRUE "
            "    AND fr.scenario_id IS NULL "
            "    AND fr.relationship_kind = ? "
            "    AND parent.is_current = TRUE "
            "    AND parent.type_slug = ? "
            ")"
        )
        base_params: list[Any] = [
            *multiplier_params,
            weight_feature_type_slug,
            weight_attribute_key,
            str(result_set_id),
            relationship_kind,
            parent_type_slug,
        ]

        # Validate and aggregate in one physical join. The former implementation
        # executed ``participating`` twice: once with LIMIT 1 for validation, then
        # again for the weighted aggregate. ``first(... ORDER BY child_id) FILTER``
        # carries one deterministic invalid-row witness per parent alongside the
        # aggregate, so Python can keep using the shared validation/error helpers
        # without a second city-scale scan.
        invalid = (
            "weight IS NULL OR NOT isfinite(weight) OR weight < 0 "
            "OR multiplier IS NULL OR NOT isfinite(multiplier) "
            "OR multiplier < 0 OR multiplier > 1"
        )
        # Both sums in child order: a parallel hash aggregate otherwise adds a
        # group's products in whatever order its threads and the table's layout
        # deliver them. Child order is also the order the Postgres twin's plan
        # has fed them in (its ordered witness presorts the input).
        numerator = (
            "SUM(CASE WHEN has_value THEN value * weight * multiplier END "
            "ORDER BY child_id)"
            if keep_null_weights
            else "SUM(value * weight * multiplier ORDER BY child_id)"
        )
        rows = self._con.execute(
            participating + f" SELECT parent_id, {numerator} "
            "       / NULLIF(SUM(weight * multiplier ORDER BY child_id), 0) "
            "         AS weighted_mean, "
            f"      first(child_id ORDER BY child_id) FILTER (WHERE {invalid}) "
            "         AS invalid_child_id, "
            f"      first(weight ORDER BY child_id) FILTER (WHERE {invalid}) "
            "         AS invalid_weight, "
            f"      first(multiplier ORDER BY child_id) FILTER (WHERE {invalid}) "
            "         AS invalid_multiplier "
            "FROM participating GROUP BY parent_id",
            base_params,
        ).fetchall()
        context = (
            f"aggregate_weighted_by_parent (baseline path), "
            f"result_set_id={result_set_id!r}"
        )
        for _, _, child_id, weight, multiplier in rows:
            if child_id is None:
                continue
            validated_population_weight(weight, feature_id=child_id, context=context)
            validated_multiplier(
                multiplier,
                feature_id=child_id,
                attribute_key=weight_multiplier_feature_attribute
                or "weight multiplier",
                context=context,
            )
        return {FeatureId(r[0]): float(r[1]) for r in rows if r[1] is not None}

    def export_current_results_parquet(self, *, output_path: Path) -> None:
        """See the port. One COPY over the serving view, no Python rows."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError(output_path)
        self._con.execute(
            "COPY (SELECT v.feature_id::VARCHAR AS feature_id, v.indicator_slug,"
            " v.network_mode, v.result_set_id::VARCHAR AS result_set_id,"
            " v.value_numeric FROM serving.indicator_result_current_v v"
            " WHERE v.scenario_id IS NULL"
            " ORDER BY v.indicator_slug, v.network_mode, feature_id"
            f") TO {quote_literal(str(output_path))} WITH ({PARQUET_COPY_OPTIONS})"
        )


__all__ = ["DuckdbIndicatorResultRepository"]
