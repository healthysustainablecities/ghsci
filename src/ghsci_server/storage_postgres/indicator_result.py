"""Postgres ``IndicatorResultRepository`` — result-set lifecycle + bulk rows.

The duplicate-run guard the baseline enforces with a repository read is a
partial unique index here (``ux_result_set_live_identity``). The read-first
check STAYS — it is what produces the typed ``DuplicateRunError`` with its
context payload — and the index is the backstop that closes the race two
writers still have between the read and the insert. A backstop hit maps to
the same error, so callers see one behavior.

``feature_id`` carries no foreign key (migration 0014 says why). As on the
baseline, the pre-insert validation query, run in the transaction that
inserts, is what refuses a result row for a nonexistent feature, with a
``NotFoundError`` naming the ids.

NaN/Infinity: Postgres float8 stores them, and — unlike IEEE — orders them
(``NaN`` above ``Infinity``). There is no ``isfinite()``; the aggregation
predicates use the pair of strict comparisons against the two infinities,
which excludes NaN precisely because NaN sorts above ``'Infinity'``.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path
from typing import Any, Literal

import psycopg
import pyarrow as pa
from psycopg.types.json import Jsonb

from ghsci.performance import task_performance_phase
from ghsci.storage._fk import unknown_feature_ids_error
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
    ProjectId,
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
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._parquet_stream import stream_query_to_parquet
from ghsci_server.storage_postgres._rows import aware_identity, dict_cursor, json_or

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

# NaN sorts above 'Infinity' in Postgres, so both strict comparisons together
# are exactly "finite". Spelled once; the aggregate queries interpolate it.
_FINITE = (
    "(ir.value_numeric > '-Infinity'::float8 AND ir.value_numeric < 'Infinity'::float8)"
)


def _scenario_predicate(scenario_id: ScenarioId | None) -> tuple[str, list[Any]]:
    """WHERE-fragment + bind params for the nullable ``scenario_id`` dimension,
    shared by the result-set finders (paired with
    ``network_mode IS NOT DISTINCT FROM %s``)."""
    if scenario_id is None:
        return "scenario_id IS NULL", []
    return "scenario_id = %s", [str(scenario_id)]


def _set_row(d: dict[str, Any]) -> IndicatorResultSetRow:
    return indicator_result_set_row(d, json_of=json_or, aware=aware_identity)


def _result_row(d: dict[str, Any]) -> IndicatorResultRow:
    return indicator_result_row(d, json_of=json_or, aware=aware_identity)


class PostgresIndicatorResultRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    def validate_feature_ids(self, feature_ids: Iterable[FeatureId]) -> None:
        with self._connections.connection() as conn:
            for chunk in batched(feature_ids, _RESULT_WRITE_CHUNK_SIZE):
                self._validate_features_exist(conn, {str(fid) for fid in chunk})

    # -- result-set lifecycle ----------------------------------------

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
        with self._connections.connection() as conn, conn.transaction():
            # On the held connection: a second checkout here deadlocks a
            # max_size=1 pool, and would read a different snapshot besides.
            existing = self._find_active(
                conn,
                indicator_slug=indicator_slug,
                input_fingerprint=input_fingerprint,
                scenario_id=scenario_id,
                network_mode=network_mode,
            )
            if existing is not None:
                raise self._duplicate_error(
                    indicator_slug=indicator_slug,
                    input_fingerprint=input_fingerprint,
                    scenario_id=scenario_id,
                    network_mode=network_mode,
                    existing_id=str(existing.id),
                )
            try:
                with dict_cursor(conn) as cur:
                    cur.execute(
                        "INSERT INTO indicator_result_set (id, project_id, "
                        "indicator_slug, task_run_id, scenario_id, "
                        "source_ingestion_run_id, config_snapshot_id, "
                        "parameters_hash, parameters_json, input_fingerprint, "
                        "code_version, status, lineage_json, created_at, "
                        "completed_at, network_mode) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                        "'running', %s, %s, NULL, %s) "
                        f"RETURNING {_SET_COLUMNS}",
                        (
                            str(new_row_id()),
                            self._project_id,
                            indicator_slug,
                            str(task_run_id),
                            str(scenario_id) if scenario_id is not None else None,
                            str(source_ingestion_run_id)
                            if source_ingestion_run_id is not None
                            else None,
                            str(config_snapshot_id),
                            parameters_hash,
                            Jsonb(parameters_json or {}),
                            input_fingerprint,
                            code_version,
                            Jsonb(lineage_json or {}),
                            datetime.now(UTC),
                            network_mode,
                        ),
                    )
                    inserted = cur.fetchone()
            except psycopg.errors.UniqueViolation as exc:
                if exc.diag.constraint_name != "ux_result_set_live_identity":
                    raise
                # The race the read-first check cannot close: a concurrent
                # writer landed between the SELECT and this INSERT.
                raise self._duplicate_error(
                    indicator_slug=indicator_slug,
                    input_fingerprint=input_fingerprint,
                    scenario_id=scenario_id,
                    network_mode=network_mode,
                    existing_id=None,
                ) from exc
        assert inserted is not None
        return _set_row(inserted)

    def _duplicate_error(
        self,
        *,
        indicator_slug: str,
        input_fingerprint: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None,
        existing_id: str | None,
    ) -> DuplicateRunError:
        return DuplicateRunError(
            f"indicator_result_set already exists for slug={indicator_slug!r} "
            f"fingerprint={input_fingerprint!r} scenario={scenario_id} "
            f"mode={network_mode}",
            context={
                "indicator_slug": indicator_slug,
                "input_fingerprint": input_fingerprint,
                "scenario_id": str(scenario_id) if scenario_id else None,
                "network_mode": network_mode,
                "existing_id": existing_id,
            },
        )

    def complete_result_set(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        with self._connections.connection() as conn:
            return self._complete_on(
                conn,
                result_set_id,
                status=status,
                completed_at=completed_at,
                lineage_json=lineage_json,
            )

    def _complete_on(
        self,
        conn: Any,
        result_set_id: IndicatorResultSetId,
        *,
        status: str,
        completed_at: datetime,
        lineage_json: dict[str, Any] | None,
    ) -> IndicatorResultSetRow:
        """The UPDATE on a caller-held connection, so the write-and-complete
        paths keep rows and status transition in ONE transaction — the
        interface's whole point — instead of a second pooled connection."""
        lineage_sql = "" if lineage_json is None else ", lineage_json = %s"
        lineage_params: list[Any] = (
            [] if lineage_json is None else [Jsonb(lineage_json)]
        )
        with dict_cursor(conn) as cur:
            cur.execute(
                "UPDATE indicator_result_set "
                f"SET status = %s::result_set_status, completed_at = %s{lineage_sql} "
                "WHERE project_id = %s AND id = %s "
                f"RETURNING {_SET_COLUMNS}",
                (
                    status,
                    completed_at,
                    *lineage_params,
                    self._project_id,
                    str(result_set_id),
                ),
            )
            updated = cur.fetchone()
        if updated is None:
            raise NotFoundError(str(result_set_id))
        return _set_row(updated)

    def get_result_set(
        self, result_set_id: IndicatorResultSetId
    ) -> IndicatorResultSetRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SET_COLUMNS} FROM indicator_result_set "
                "WHERE project_id = %s AND id = %s",
                (self._project_id, str(result_set_id)),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(str(result_set_id))
        return _set_row(row)

    def find_active_result_set(
        self,
        *,
        indicator_slug: str,
        input_fingerprint: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        with self._connections.connection() as conn:
            return self._find_active(
                conn,
                indicator_slug=indicator_slug,
                input_fingerprint=input_fingerprint,
                scenario_id=scenario_id,
                network_mode=network_mode,
            )

    def _find_active(
        self,
        conn: Any,
        *,
        indicator_slug: str,
        input_fingerprint: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        scen_clause, scen_params = _scenario_predicate(scenario_id)
        with dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SET_COLUMNS} FROM indicator_result_set "
                "WHERE project_id = %s AND indicator_slug = %s "
                f"AND input_fingerprint = %s AND {scen_clause} "
                "AND network_mode IS NOT DISTINCT FROM %s "
                "AND status IN ('running', 'succeeded') LIMIT 1",
                (
                    self._project_id,
                    indicator_slug,
                    input_fingerprint,
                    *scen_params,
                    network_mode,
                ),
            )
            row = cur.fetchone()
        return _set_row(row) if row is not None else None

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
        with self._connections.connection() as conn, conn.transaction():
            existing = self._generation(conn, generation_id)
            if existing is not None:
                if (
                    existing.scenario_id != scenario_id
                    or existing.network_mode != network_mode
                    or existing.config_snapshot_id != config_snapshot_id
                    or {str(value) for value in existing.result_set_ids.values()}
                    != set(ids)
                ):
                    raise PreconditionFailedError(
                        f"indicator result generation {generation_id} already exists "
                        "with different metadata or members"
                    )
                self._point_generation(
                    conn,
                    generation_id=generation_id,
                    scenario_id=scenario_id,
                    network_mode=network_mode,
                    published_at=existing.published_at,
                )
                return existing

            members: list[IndicatorResultSetRow] = []
            if ids:
                with dict_cursor(conn) as cur:
                    cur.execute(
                        f"SELECT {_SET_COLUMNS} FROM indicator_result_set "
                        "WHERE project_id = %s AND id = ANY(%s::uuid[])",
                        (self._project_id, ids),
                    )
                    members = [_set_row(row) for row in cur.fetchall()]
            if len(members) != len(ids):
                raise NotFoundError(
                    "indicator result generation references unknown set"
                )
            if len({member.indicator_slug for member in members}) != len(members):
                raise PreconditionFailedError(
                    "indicator result generation has more than one set for an indicator"
                )
            if any(
                member.status != "succeeded"
                or member.scenario_id != scenario_id
                or member.network_mode != network_mode
                for member in members
            ):
                raise PreconditionFailedError(
                    "indicator result generation members must be succeeded and match "
                    "its scenario/network mode"
                )

            conn.execute(
                "INSERT INTO indicator_result_generation "
                "(id, project_id, scenario_id, network_mode, config_snapshot_id, "
                "published_at) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    str(generation_id),
                    self._project_id,
                    str(scenario_id) if scenario_id is not None else None,
                    network_mode,
                    str(config_snapshot_id),
                    published_at,
                ),
            )
            if members:
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO indicator_result_generation_member "
                        "(project_id, generation_id, indicator_slug, result_set_id) "
                        "VALUES (%s, %s, %s, %s)",
                        [
                            (
                                self._project_id,
                                str(generation_id),
                                member.indicator_slug,
                                str(member.id),
                            )
                            for member in members
                        ],
                    )
            self._point_generation(
                conn,
                generation_id=generation_id,
                scenario_id=scenario_id,
                network_mode=network_mode,
                published_at=published_at,
            )
            published = self._generation(conn, generation_id)
            assert published is not None
            return published

    def _point_generation(
        self,
        conn: Any,
        *,
        generation_id: IndicatorResultGenerationId,
        scenario_id: ScenarioId | None,
        network_mode: str | None,
        published_at: datetime,
    ) -> None:
        conn.execute(
            "DELETE FROM indicator_result_publication "
            "WHERE project_id = %s AND scenario_id IS NOT DISTINCT FROM %s "
            "AND network_mode IS NOT DISTINCT FROM %s",
            (
                self._project_id,
                str(scenario_id) if scenario_id is not None else None,
                network_mode,
            ),
        )
        conn.execute(
            "INSERT INTO indicator_result_publication "
            "(project_id, scenario_id, network_mode, generation_id, published_at) "
            "VALUES (%s, %s, %s, %s, %s)",
            (
                self._project_id,
                str(scenario_id) if scenario_id is not None else None,
                network_mode,
                str(generation_id),
                published_at,
            ),
        )

    def _generation(
        self, conn: Any, generation_id: IndicatorResultGenerationId
    ) -> IndicatorResultGenerationRow | None:
        with dict_cursor(conn) as cur:
            cur.execute(
                "SELECT id, scenario_id, network_mode, config_snapshot_id, "
                "published_at FROM indicator_result_generation "
                "WHERE project_id = %s AND id = %s",
                (self._project_id, str(generation_id)),
            )
            row = cur.fetchone()
        if row is None:
            return None
        members = conn.execute(
            "SELECT indicator_slug, result_set_id "
            "FROM indicator_result_generation_member "
            "WHERE project_id = %s AND generation_id = %s ORDER BY indicator_slug",
            (self._project_id, str(generation_id)),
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
            published_at=aware_identity(row["published_at"]),
        )

    def find_current_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        scen_clause, scen_params = _scenario_predicate(scenario_id)
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SET_COLUMNS} FROM indicator_result_set_v "
                f"WHERE project_id = %s AND indicator_slug = %s AND {scen_clause} "
                "AND network_mode IS NOT DISTINCT FROM %s "
                "LIMIT 1",
                (self._project_id, indicator_slug, *scen_params, network_mode),
            )
            row = cur.fetchone()
        return _set_row(row) if row is not None else None

    def find_latest_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        scen_clause, scen_params = _scenario_predicate(scenario_id)
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SET_COLUMNS} FROM indicator_result_set "
                f"WHERE project_id = %s AND indicator_slug = %s AND {scen_clause} "
                "AND network_mode IS NOT DISTINCT FROM %s "
                "AND status = 'succeeded' "
                "ORDER BY completed_at DESC NULLS LAST, created_at DESC, id DESC "
                "LIMIT 1",
                (self._project_id, indicator_slug, *scen_params, network_mode),
            )
            row = cur.fetchone()
        return _set_row(row) if row is not None else None

    def current_succeeded_sets_by_slug(
        self,
        *,
        network_mode: str,
        scenario_id: ScenarioId | None = None,
    ) -> dict[str, IndicatorResultSetRow]:
        # One query over the deduped serving view (≤1 current row per
        # slug/scenario/mode) — no per-slug loop, as on DuckDB.
        scen_clause, scen_params = _scenario_predicate(scenario_id)
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SET_COLUMNS} FROM indicator_result_set_v "
                f"WHERE project_id = %s AND {scen_clause} "
                "AND network_mode IS NOT DISTINCT FROM %s",
                (self._project_id, *scen_params, network_mode),
            )
            rows = cur.fetchall()
        return {d["indicator_slug"]: _set_row(d) for d in rows}

    def reconcile_orphaned(self) -> int:
        with self._connections.connection() as conn:
            cur = conn.execute(
                "UPDATE indicator_result_set "
                "SET status = 'failed', completed_at = %s, "
                'lineage_json = \'{"reason":"orphaned"}\' '
                "WHERE project_id = %s AND status = 'running'",
                (datetime.now(UTC), self._project_id),
            )
            return cur.rowcount

    def delete_all(self) -> int:
        # Children first — the FK is real here, not merely "semantically
        # correct" ordering as on the baseline.
        with self._connections.connection() as conn, conn.transaction():
            conn.execute(
                "DELETE FROM indicator_result_publication WHERE project_id = %s",
                (self._project_id,),
            )
            conn.execute(
                "DELETE FROM indicator_result_generation_member WHERE project_id = %s",
                (self._project_id,),
            )
            conn.execute(
                "DELETE FROM indicator_result_generation WHERE project_id = %s",
                (self._project_id,),
            )
            conn.execute(
                "DELETE FROM indicator_result WHERE project_id = %s",
                (self._project_id,),
            )
            cur = conn.execute(
                "DELETE FROM indicator_result_set WHERE project_id = %s",
                (self._project_id,),
            )
            return cur.rowcount

    # Keep-set predicate mirroring the DuckDB adapter (docstring on the
    # interface): published-generation members ∪ newest succeeded per
    # (slug, scenario, mode) ∪ non-terminal sets — project-scoped here.
    _KEEP_SETS_SQL = """
        SELECT member.result_set_id AS id
        FROM indicator_result_publication AS publication
        JOIN indicator_result_generation_member AS member
          ON member.generation_id = publication.generation_id
         AND member.project_id = publication.project_id
        WHERE publication.project_id = %(project_id)s
        UNION
        SELECT id FROM (
            SELECT id, ROW_NUMBER() OVER (
                PARTITION BY indicator_slug, scenario_id, network_mode
                ORDER BY completed_at DESC NULLS LAST, created_at DESC, id DESC
            ) AS _rank
            FROM indicator_result_set
            WHERE project_id = %(project_id)s AND status = 'succeeded'
        ) ranked WHERE _rank = 1
        UNION
        SELECT id FROM indicator_result_set
        WHERE project_id = %(project_id)s
          AND status NOT IN ('succeeded', 'failed', 'cancelled')
    """

    def prune_result_history(
        self,
        *,
        ephemeral_slugs_to_grain: Mapping[str, str],
        dry_run: bool = False,
    ) -> ResultRetentionReport:
        slugs = sorted(ephemeral_slugs_to_grain)
        params: dict[str, Any] = {
            "project_id": self._project_id,
            "slugs": slugs,
        }

        with self._connections.connection() as conn:

            def one(sql: str) -> int:
                row = conn.execute(sql, params).fetchone()
                return int(row[0]) if row is not None else 0

            superseded_rows = one(
                "SELECT COUNT(*) FROM indicator_result "
                "WHERE project_id = %(project_id)s "
                f"AND result_set_id NOT IN ({self._KEEP_SETS_SQL})"
            )
            superseded_sets = one(
                "SELECT COUNT(*) FROM indicator_result_set "
                "WHERE project_id = %(project_id)s "
                f"AND id NOT IN ({self._KEEP_SETS_SQL})"
            )
            orphan_generations = one(
                "SELECT COUNT(*) FROM indicator_result_generation "
                "WHERE project_id = %(project_id)s AND id NOT IN "
                "(SELECT generation_id FROM indicator_result_publication "
                " WHERE project_id = %(project_id)s)"
            )
            ephemeral_rows = 0
            stamped = 0
            if slugs:
                ephemeral_rows = one(
                    "SELECT COUNT(*) FROM indicator_result "
                    "WHERE project_id = %(project_id)s AND result_set_id IN "
                    "(SELECT id FROM indicator_result_set "
                    " WHERE project_id = %(project_id)s "
                    " AND indicator_slug = ANY(%(slugs)s) "
                    f" AND id IN ({self._KEEP_SETS_SQL}))"
                )
                stamped = one(
                    "SELECT COUNT(*) FROM indicator_result_set "
                    "WHERE project_id = %(project_id)s "
                    "AND indicator_slug = ANY(%(slugs)s) "
                    f"AND id IN ({self._KEEP_SETS_SQL}) "
                    "AND NOT (COALESCE(lineage_json, '{}'::jsonb) ? "
                    f"'{EPHEMERAL_GRAIN_LINEAGE_KEY}')"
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

            with conn.transaction():
                # Orphan generation manifests first: the member table carries a
                # real FK to result_set here, so the manifest rows must go
                # before the sets they reference.
                conn.execute(
                    "DELETE FROM indicator_result_generation_member "
                    "WHERE project_id = %(project_id)s AND generation_id NOT IN "
                    "(SELECT generation_id FROM indicator_result_publication "
                    " WHERE project_id = %(project_id)s)",
                    params,
                )
                conn.execute(
                    "DELETE FROM indicator_result_generation "
                    "WHERE project_id = %(project_id)s AND id NOT IN "
                    "(SELECT generation_id FROM indicator_result_publication "
                    " WHERE project_id = %(project_id)s)",
                    params,
                )
                conn.execute(
                    "DELETE FROM indicator_result "
                    "WHERE project_id = %(project_id)s "
                    f"AND result_set_id NOT IN ({self._KEEP_SETS_SQL})",
                    params,
                )
                conn.execute(
                    "DELETE FROM indicator_result_set "
                    "WHERE project_id = %(project_id)s "
                    f"AND id NOT IN ({self._KEEP_SETS_SQL})",
                    params,
                )
                if slugs:
                    conn.execute(
                        "DELETE FROM indicator_result "
                        "WHERE project_id = %(project_id)s AND result_set_id IN "
                        "(SELECT id FROM indicator_result_set "
                        " WHERE project_id = %(project_id)s "
                        " AND indicator_slug = ANY(%(slugs)s))",
                        params,
                    )
                    for slug in slugs:
                        conn.execute(
                            "UPDATE indicator_result_set "
                            "SET lineage_json = COALESCE(lineage_json, '{}'::jsonb) "
                            "|| %(patch)s::jsonb "
                            "WHERE project_id = %(project_id)s "
                            "AND indicator_slug = %(slug)s "
                            "AND NOT (COALESCE(lineage_json, '{}'::jsonb) ? "
                            f"'{EPHEMERAL_GRAIN_LINEAGE_KEY}')",
                            {
                                **params,
                                "slug": slug,
                                "patch": json.dumps(
                                    {
                                        EPHEMERAL_GRAIN_LINEAGE_KEY: (
                                            ephemeral_slugs_to_grain[slug]
                                        )
                                    }
                                ),
                            },
                        )
            return report

    # -- result-row writes -------------------------------------------

    def write_indicator_results(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
    ) -> int:
        with self._connections.connection() as conn, conn.transaction():
            self._ensure_result_set_exists(conn, result_set_id)
            return self._write_results_iter(conn, result_set_id, rows)

    def write_results_and_complete(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
        *,
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        with self._connections.connection() as conn, conn.transaction():
            self._ensure_result_set_exists(conn, result_set_id)
            self._write_results_iter(conn, result_set_id, rows)
            return self._complete_on(
                conn,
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
        with self._connections.connection() as conn, conn.transaction():
            self._ensure_result_set_exists(conn, result_set_id)
            self._write_batch(conn, result_set_id, batch)
            return self._complete_on(
                conn,
                result_set_id,
                status="succeeded",
                completed_at=completed_at,
                lineage_json=lineage_json,
            )

    def _ensure_result_set_exists(
        self, conn: Any, result_set_id: IndicatorResultSetId
    ) -> None:
        row = conn.execute(
            "SELECT 1 FROM indicator_result_set WHERE project_id = %s AND id = %s",
            (self._project_id, str(result_set_id)),
        ).fetchone()
        if row is None:
            raise NotFoundError(str(result_set_id))

    def _write_results_iter(
        self,
        conn: Any,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
    ) -> int:
        seen_feature_ids: set[str] = set()
        chunk: list[IndicatorResultRow] = []
        written = 0
        for row in rows:
            chunk.append(row)
            if len(chunk) >= _RESULT_WRITE_CHUNK_SIZE:
                written += self._write_chunk(
                    conn, result_set_id, chunk, seen_feature_ids
                )
                chunk = []
        if chunk:
            written += self._write_chunk(conn, result_set_id, chunk, seen_feature_ids)
        if written:
            # Once per result set, after its last chunk, not after every chunk:
            # nothing reads this partition between the chunks of one write
            # (their foreign-key checks read ``feature``), and statistics
            # refreshed inside the transaction reach other sessions at commit
            # either way. Per chunk it was 17 whole-partition samples for a
            # 160k-row London grid set, 108 per run.
            self._analyze_partition(conn)
        return written

    def _write_chunk(
        self,
        conn: Any,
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
        with task_performance_phase("persist_results.validate_features"):
            self._validate_features_exist(
                conn, {str(r.feature_id) for r in materialized}
            )

        n = len(materialized)
        with task_performance_phase("persist_results.insert"):
            conn.execute(
                f"INSERT INTO indicator_result ({_RESULT_COLUMNS}, project_id) "
                "SELECT u.id, %s, u.feature_id, u.value_type, u.value_numeric, "
                "u.value_text, u.value_json, u.unit, u.quality_flag, u.confidence, "
                "u.status, u.lineage_json, u.computed_at, %s "
                "FROM unnest(%s::uuid[], %s::uuid[], %s::value_type[], "
                "%s::double precision[], %s::text[], %s::jsonb[], %s::text[], "
                "%s::quality_flag[], %s::double precision[], "
                "%s::indicator_result_status[], %s::jsonb[], %s::timestamptz[]) "
                "AS u(id, feature_id, value_type, value_numeric, value_text, "
                "value_json, unit, quality_flag, confidence, status, lineage_json, "
                "computed_at)",
                (
                    str(result_set_id),
                    self._project_id,
                    [str(new_row_id()) for _ in materialized],
                    [str(r.feature_id) for r in materialized],
                    [r.value_type for r in materialized],
                    [r.value_numeric for r in materialized],
                    [r.value_text for r in materialized],
                    [
                        None if r.value_json is None else Jsonb(r.value_json)
                        for r in materialized
                    ],
                    [r.unit for r in materialized],
                    [r.quality_flag for r in materialized],
                    [r.confidence for r in materialized],
                    [r.status for r in materialized],
                    [Jsonb(r.lineage_json or {}) for r in materialized],
                    [r.computed_at for r in materialized],
                ),
            )
        return n

    def _write_batch(
        self,
        conn: Any,
        result_set_id: IndicatorResultSetId,
        batch: IndicatorResultBatch,
    ) -> int:
        """One uniform columnar batch, without row models.

        The baseline registers Arrow tables so DuckDB can validate as set
        operations; here the arrays bind directly. ``values`` arrives as a
        numpy float64 array from the result writer — ``.tolist()`` is the
        cheap path to bindable Python floats, with the comprehension as the
        fallback for plain sequences.
        """
        feature_ids = [str(fid) for fid in batch.feature_ids]
        with task_performance_phase("persist_results.validate_batch"):
            if len(set(feature_ids)) != len(feature_ids):
                dupes = [f for f, c in Counter(feature_ids).items() if c > 1]
                examples = sorted(dupes)[:5]
                raise PreconditionFailedError(
                    "indicator_result batch feature_ids must be unique; "
                    f"examples: {examples}",
                    context={"duplicate_feature_ids": examples},
                )
            self._validate_features_exist(conn, set(feature_ids))

        values = (
            batch.values.tolist()
            if hasattr(batch.values, "tolist")
            else [None if v is None else float(v) for v in batch.values]
        )
        quality_is_scalar = isinstance(batch.quality_flags, str)
        if quality_is_scalar:
            quality_sql = "%s::quality_flag"
            quality_param: Any = batch.quality_flags
        else:
            quality_sql = "q.quality_flag"
            flags: Any = batch.quality_flags
            quality_param = flags.tolist() if hasattr(flags, "tolist") else list(flags)

        # Server-side v4 ids, as in the curated columnar apply: no id is
        # needed before insertion here, so no city-sized uuid list is built
        # in Python. The UUIDv7 locality argument (storage/ids.py) loses to
        # not materialising the list at all.
        with task_performance_phase("persist_results.insert_batch"):
            conn.execute(
                f"INSERT INTO indicator_result ({_RESULT_COLUMNS}, project_id) "
                "SELECT gen_random_uuid(), %s, u.feature_id, %s::value_type, "
                f"u.value_numeric, NULL, NULL, %s, {quality_sql}, %s, "
                "'ok', %s::jsonb, %s, %s "
                "FROM unnest(%s::uuid[], %s::double precision[]"
                + ("" if quality_is_scalar else ", %s::quality_flag[]")
                + ") AS u(feature_id, value_numeric"
                + ("" if quality_is_scalar else ", quality_flag")
                + ")",
                (
                    str(result_set_id),
                    batch.value_type,
                    batch.unit,
                    quality_param,
                    batch.confidence,
                    json.dumps(batch.lineage_json),
                    batch.computed_at,
                    self._project_id,
                    feature_ids,
                    values,
                )
                if quality_is_scalar
                else (
                    str(result_set_id),
                    batch.value_type,
                    batch.unit,
                    batch.confidence,
                    json.dumps(batch.lineage_json),
                    batch.computed_at,
                    self._project_id,
                    feature_ids,
                    values,
                    quality_param,
                ),
            )
        self._analyze_partition(conn)
        return len(feature_ids)

    def _analyze_partition(self, conn: Any) -> None:
        """Refresh this project's ``indicator_result`` statistics, in the
        transaction that just wrote them.

        A project's partition is created empty with the project, and the
        planner keeps believing that until an autoanalyze happens to come
        round. Publication reads these rows the moment the indicator phase
        ends, so it plans against an empty relation and picks a shape that is
        right for zero rows and catastrophic for a city's worth: measured on
        the deployment, the former tile bake's slug query was planned at 09:19:32 with
        no statistics for a 149,982-row partition, autoanalyze arrived 32
        seconds too late, and the query was still burning CPU 4m40s later —
        the same statement takes 193 ms once the statistics exist.

        The same guard the curated apply makes for ``feature`` and
        ``observation`` (``analyze_project_partition``), for the same reason
        and at the same cost: one bounded sample, scoped to this project's own
        partition, so its lock serialises nothing another tenant does.
        """
        from ghsci_server.storage_postgres._partitions import (
            analyze_project_partition,
        )

        analyze_project_partition(conn, self._project_id, "indicator_result")

    def _validate_features_exist(self, conn: Any, ids: set[str]) -> None:
        """Refuse the write unless every feature exists: the only check, since
        ``feature_id`` has no foreign key (see module docstring)."""
        if not ids:
            return
        rows = conn.execute(
            "SELECT id FROM feature WHERE project_id = %s AND id = ANY(%s)",
            (self._project_id, sorted(ids)),
        ).fetchall()
        missing = ids - {str(r[0]) for r in rows}
        if missing:
            raise unknown_feature_ids_error("indicator_result", missing)

    # -- result-row reads --------------------------------------------

    def list_results(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[IndicatorResultRow]:
        params: list[Any] = [self._project_id, str(result_set_id)]
        sql = (
            f"SELECT {_RESULT_COLUMNS} FROM indicator_result "
            "WHERE project_id = %s AND result_set_id = %s"
        )
        if cursor is not None:
            # Subquery, not a bare comparison: an unknown cursor yields NULL
            # and therefore no rows, matching the baseline.
            sql += (
                " AND feature_id > (SELECT feature_id FROM indicator_result "
                "WHERE project_id = %s AND result_set_id = %s AND feature_id = %s "
                "LIMIT 1)"
            )
            params.extend([self._project_id, str(result_set_id), cursor])
        sql += " ORDER BY feature_id"
        if limit is not None:
            sql += " LIMIT %s"
            params.append(int(limit))
        with self._connections.connection() as conn:
            self._ensure_result_set_exists(conn, result_set_id)
            with dict_cursor(conn) as cur:
                cur.execute(sql, params)
                return [_result_row(d) for d in cur.fetchall()]

    def list_values_for_set(
        self,
        result_set_id: Any,
        *,
        include_nulls: bool = False,
    ) -> dict[Any, float | None]:
        null_filter = "" if include_nulls else " AND value_numeric IS NOT NULL"
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT feature_id, value_numeric FROM indicator_result "
                f"WHERE project_id = %s AND result_set_id = %s{null_filter}",
                (self._project_id, str(result_set_id)),
            ).fetchall()
        return {
            FeatureId(r[0]): (float(r[1]) if r[1] is not None else None) for r in rows
        }

    # -- SQL-pushdown aggregation ------------------------------------

    def aggregate_by_parent(
        self,
        result_set_id: Any,
        *,
        parent_type_slug: str,
        relationship_kind: str = "spatial_containment",
        agg: str = "mean",
        scenario_id: Any = None,
    ) -> dict[Any, float]:
        """Per-parent mean of ``value_numeric`` through current containment
        edges: one aggregate query, then one ``math.fsum`` per parent. Same
        v1 scope as the baseline: ``mean`` only, baseline only."""
        if agg != "mean":
            raise PreconditionFailedError(
                f"aggregate_by_parent: agg={agg!r} not implemented; "
                "v1 supports 'mean' only"
            )
        if scenario_id is not None:
            raise PreconditionFailedError(
                "aggregate_by_parent: scenario_id != None not supported in v1; "
                "the worker falls back to the row-materialisation path under "
                "scenarios."
            )
        with self._connections.connection() as conn, conn.transaction():
            self._ensure_result_set_exists(conn, result_set_id)
            # Scoped plan correction, with the measurements that justify it
            # (melbourne certification fixture, 1.38M rows, PG 17.10):
            # the planner drives this join as a 1.38M-iteration nested loop
            # (874 ms) because it estimates the ir↔fr join at ~4.1k rows —
            # 334x under the actual 1.38M — and the standard fix, raising the
            # join columns' statistics target to 1000 and re-ANALYZEing, does
            # not flip the choice. The parallel hash join it refuses runs the
            # same query in 271 ms. SET LOCAL pins that plan for exactly this
            # transaction (the pool sees nothing after commit); work_mem is
            # raised so the hash build stays in memory at city scale.
            conn.execute("SET LOCAL enable_nestloop = off")
            conn.execute("SET LOCAL work_mem = '64MB'")
            # The parent's values, summed in Python with math.fsum: AVG's
            # partial aggregates combined in whatever order the parallel
            # workers finished, so two runs on identical inputs differed in the
            # last bit. A correctly rounded sum has no order to depend on.
            # Binary transfer, reduced row by row: the float8[] arrays are the
            # bulk of the result, and only one parent's become Python floats at
            # a time.
            rows = conn.execute(
                "SELECT fr.parent_feature_id, array_agg(ir.value_numeric) "
                "FROM indicator_result ir "
                "JOIN feature_relationship fr "
                "  ON fr.project_id = ir.project_id "
                " AND fr.child_feature_id = ir.feature_id "
                "JOIN feature parent "
                "  ON parent.project_id = ir.project_id "
                " AND parent.id = fr.parent_feature_id "
                "WHERE ir.project_id = %s AND ir.result_set_id = %s "
                "  AND ir.value_numeric IS NOT NULL "
                f"  AND {_FINITE} "
                "  AND fr.is_current AND fr.scenario_id IS NULL "
                "  AND fr.relationship_kind = %s "
                "  AND parent.is_current AND parent.type_slug = %s "
                "GROUP BY fr.parent_feature_id",
                (
                    self._project_id,
                    str(result_set_id),
                    relationship_kind,
                    parent_type_slug,
                ),
                binary=True,
            )
            return {FeatureId(r[0]): math.fsum(r[1]) / len(r[1]) for r in rows}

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
        """Per-parent ``SUM(v·w·m) / SUM(w·m)`` in one fused statement.

        Exactly two statements — the existence guard and the fused
        validate-and-aggregate — the same count the contract pins on the
        baseline, because the participating join is city-scale and must not
        run twice. The LEFT JOIN to observation is what makes a *missing*
        weight visible at all; the invalid-row witness rides along as the
        first element of an ordered, filtered ``array_agg`` (Postgres has no
        ``first()`` aggregate), all three witness columns ordered by
        ``child_id`` so they describe the same row.

        The multiplier reads the child's ``attributes_json`` only when the
        key holds a JSON number — the ``jsonb_typeof`` guard is the stand-in
        for DuckDB's ``TRY_CAST``, mapping absent or non-numeric to NULL for
        the shared validators to reject.
        """
        from ghsci.indicators._weights import (
            validated_multiplier,
            validated_population_weight,
        )

        if scenario_id is not None:
            raise PreconditionFailedError(
                "aggregate_weighted_by_parent: scenario_id != None not supported in v1"
            )
        multiplier_expr = (
            "CASE WHEN jsonb_typeof(child.attributes_json -> %s) = 'number' "
            "THEN (child.attributes_json ->> %s)::double precision END"
            if weight_multiplier_feature_attribute is not None
            else "1.0"
        )
        multiplier_params: list[Any] = (
            [weight_multiplier_feature_attribute, weight_multiplier_feature_attribute]
            if weight_multiplier_feature_attribute is not None
            else []
        )
        # ``keep_null_weights`` (legacy's denominator): a child with no value stays in
        # the participating set, flagged, so its weight reaches the denominator and
        # its numerator term is left out. Off, the set is the valued children only,
        # and the statement is what it always was.
        has_value = f"ir.value_numeric IS NOT NULL AND {_FINITE}"
        invalid = (
            "weight IS NULL "
            "OR NOT (weight > '-Infinity'::float8 AND weight < 'Infinity'::float8) "
            "OR weight < 0 "
            "OR multiplier IS NULL "
            "OR NOT (multiplier > '-Infinity'::float8 "
            "        AND multiplier < 'Infinity'::float8) "
            "OR multiplier < 0 OR multiplier > 1"
        )
        with self._connections.connection() as conn, conn.transaction():
            self._ensure_result_set_exists(conn, result_set_id)
            # Same misestimate, same pin as aggregate_by_parent: the planner
            # sizes ir↔fr at a few rows and drives a nested loop that scans
            # the result set per edge — 3584 s on a 183k-cell city.
            conn.execute("SET LOCAL enable_nestloop = off")
            conn.execute("SET LOCAL work_mem = '64MB'")
            rows = conn.execute(
                "WITH participating AS ("
                "  SELECT ir.feature_id AS child_id, "
                "         fr.parent_feature_id AS parent_id, "
                "         ir.value_numeric AS value, "
                + (
                    f"         ({has_value}) AS has_value, "
                    if keep_null_weights
                    else ""
                )
                + "         obs.value_numeric AS weight, "
                f"        {multiplier_expr} AS multiplier "
                "  FROM indicator_result ir "
                "  JOIN feature child "
                "    ON child.project_id = ir.project_id "
                "   AND child.id = ir.feature_id "
                "   AND child.type_slug = %s AND child.is_current "
                "  JOIN feature_relationship fr "
                "    ON fr.project_id = ir.project_id "
                "   AND fr.child_feature_id = ir.feature_id "
                "  JOIN feature parent "
                "    ON parent.project_id = ir.project_id "
                "   AND parent.id = fr.parent_feature_id "
                "  LEFT JOIN observation obs "
                "    ON obs.project_id = ir.project_id "
                "   AND obs.feature_id = ir.feature_id "
                "   AND obs.attribute_key = %s AND obs.is_current "
                "  WHERE ir.project_id = %s AND ir.result_set_id = %s "
                + ("" if keep_null_weights else f"    AND {has_value} ")
                + "    AND fr.is_current AND fr.scenario_id IS NULL "
                "    AND fr.relationship_kind = %s "
                "    AND parent.is_current AND parent.type_slug = %s "
                ") "
                # Both sums in child order. The ordered witnesses already make
                # the planner presort the input that way; stating it keeps the
                # sums deterministic whatever plan the planner picks.
                "SELECT parent_id, "
                + (
                    "       SUM(CASE WHEN has_value THEN value * weight * multiplier END "
                    "ORDER BY child_id) "
                    if keep_null_weights
                    else "       SUM(value * weight * multiplier ORDER BY child_id) "
                )
                + "       / NULLIF(SUM(weight * multiplier ORDER BY child_id), 0) "
                "         AS weighted_mean, "
                "       (array_agg(child_id ORDER BY child_id) "
                f"        FILTER (WHERE {invalid}))[1] AS invalid_child_id, "
                "       (array_agg(weight ORDER BY child_id) "
                f"        FILTER (WHERE {invalid}))[1] AS invalid_weight, "
                "       (array_agg(multiplier ORDER BY child_id) "
                f"        FILTER (WHERE {invalid}))[1] AS invalid_multiplier "
                "FROM participating GROUP BY parent_id",
                (
                    *multiplier_params,
                    weight_feature_type_slug,
                    weight_attribute_key,
                    self._project_id,
                    str(result_set_id),
                    relationship_kind,
                    parent_type_slug,
                ),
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
        """See the port. One server-side cursor streamed into parquet."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError(output_path)
        schema = pa.schema(
            [
                pa.field("feature_id", pa.string()),
                pa.field("indicator_slug", pa.string()),
                pa.field("network_mode", pa.string()),
                pa.field("result_set_id", pa.string()),
                pa.field("value_numeric", pa.float64()),
            ]
        )
        with self._connections.connection() as conn:
            stream_query_to_parquet(
                conn,
                sql=(
                    "SELECT v.feature_id::text, v.indicator_slug,"
                    " v.network_mode, v.result_set_id::text, v.value_numeric"
                    " FROM indicator_result_current_v v"
                    " WHERE v.project_id = %s AND v.scenario_id IS NULL"
                    " ORDER BY v.indicator_slug, v.network_mode,"
                    " v.feature_id::text"
                ),
                params=(self._project_id,),
                schema=schema,
                output_path=output_path,
                cursor_name="ghsci_export_indicator_results",
            )


__all__ = ["PostgresIndicatorResultRepository"]
