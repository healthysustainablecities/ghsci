"""Postgres ``ObservationRepository`` — long-format ``curated.observation``.

Current-row uniqueness on ``(feature_id, attribute_key)`` is a partial unique
index here rather than a repository read-modify-write. The retire still runs —
it is what moves the old row out of the index's predicate — but two writers
racing on one pair can no longer both insert.

Every read gates on the FEATURE's currency as well as the observation's. That is
not defensive: an observation can be current while its feature was retired by an
orphaning re-apply, and without the gate indicators read stale values off retired
features.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
from psycopg.types.json import Jsonb

from ghsci.storage._fk import (
    inactive_feature_ids_error,
    unknown_feature_ids_error,
)
from ghsci.storage.ids import (
    FeatureId,
    ProjectId,
    ScenarioId,
    new_row_id,
)
from ghsci.storage.interfaces.observation import (
    ObservationLineage,
    ObservationRow,
    ObservationWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.row_mapping import observation_row
from ghsci.storage.scenario_overlay import (
    apply_observation_overlay,
    paginate_overlaid_rows,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._parquet_stream import stream_query_to_parquet
from ghsci_server.storage_postgres._partitions import analyze_project_partition
from ghsci_server.storage_postgres._rows import aware_identity, dict_cursor, json_or
from ghsci_server.storage_postgres.input_generation import (
    bump_generations,
    feature_term,
    observation_term,
    read_generation,
)

#: The observation row WITHOUT provenance. `lineage_json` moved to
#: `observation_lineage` in migration 0010 — it was 64% of the row and the value
#: paths never read it. Readers that need it add `_LINEAGE_JOIN` below.
_BASE_COLUMNS = (
    "id, feature_id, source_id, ingestion_run_id, attribute_key, value_type, "
    "value_numeric, value_text, value_json, unit, quality_flag, confidence, "
    "valid_from, valid_to, is_current, created_at"
)

#: An absent satellite row and an empty object are the same value to every
#: reader, which is what lets 0010 store only non-empty provenance.
_LINEAGE_SELECT = "COALESCE(ol.lineage_json, '{}'::jsonb) AS lineage_json"
_LINEAGE_JOIN = "LEFT JOIN observation_lineage ol ON ol.observation_id = o.id"

_COLUMNS = (
    ", ".join(f"o.{c}" for c in _BASE_COLUMNS.split(", ")) + f", {_LINEAGE_SELECT}"
)
_O_COLUMNS = _COLUMNS

# The join every read shares: an observation is only readable while BOTH it and
# its feature are current.
_CURRENT_JOIN = (
    "FROM observation o JOIN feature f "
    "ON f.project_id = o.project_id AND f.id = o.feature_id "
    "WHERE o.project_id = %s AND o.is_current AND f.is_current "
    "AND o.attribute_key = %s AND f.type_slug = %s"
)


def _row(d: dict[str, Any]) -> ObservationRow:
    return observation_row(d, json_of=json_or, aware=aware_identity)


class PostgresObservationRepository:
    def __init__(
        self,
        connections: PostgresConnections,
        project_id: ProjectId,
        scenarios: ScenarioRepository | None = None,
    ) -> None:
        self._connections = connections
        self._project_id = project_id
        self._scenarios = scenarios

    # -- write -------------------------------------------------------

    def bulk_upsert_current_observations(
        self, observations: Iterable[ObservationWrite]
    ) -> list[ObservationRow]:
        writes = list(observations)
        if not writes:
            return []
        now = datetime.now(UTC)

        with self._connections.connection() as conn, conn.transaction():
            self._validate_features_current(conn, {str(w.feature_id) for w in writes})
            types = self._feature_types(conn, {str(w.feature_id) for w in writes})

            # An identical current observation is kept, as in the columnar
            # apply: re-issuing it only re-stamped the run that last derived it.
            kept = self._current_identical(conn, writes)
            new_ids = {
                i: str(new_row_id()) for i in range(len(writes)) if i not in kept
            }
            changed = [writes[i] for i in new_ids]
            if changed:
                # Retire in ONE statement over unnested pairs, where the
                # baseline loops per distinct attribute_key. Same predicate, no
                # Python grouping and no chunking — the pair list binds as two
                # arrays.
                conn.execute(
                    "UPDATE observation SET valid_to = %s, is_current = false "
                    "FROM unnest(%s::uuid[], %s::text[]) "
                    "AS t(feature_id, attribute_key) "
                    "WHERE observation.project_id = %s AND observation.is_current "
                    "AND observation.feature_id = t.feature_id "
                    "AND observation.attribute_key = t.attribute_key",
                    (
                        now,
                        [str(w.feature_id) for w in changed],
                        [w.attribute_key for w in changed],
                        self._project_id,
                    ),
                )
                self._insert(conn, list(new_ids.values()), changed, now)
                bump_generations(
                    conn,
                    self._project_id,
                    (
                        observation_term(types[str(w.feature_id)], w.attribute_key)
                        for w in changed
                    ),
                )
            ids = [kept.get(i) or new_ids[i] for i in range(len(writes))]
            with dict_cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_COLUMNS} FROM observation o {_LINEAGE_JOIN} WHERE o.id = ANY(%s)",
                    (ids,),
                )
                by_id = {str(d["id"]): d for d in cur.fetchall()}
        return [_row(by_id[i]) for i in ids]

    def _current_identical(
        self, conn: Any, writes: list[ObservationWrite]
    ) -> dict[int, str]:
        """Write index -> id of the current observation that already says
        exactly what the write says: value, type, unit, flag, confidence,
        source and lineage."""
        rows = conn.execute(
            "SELECT u.idx, o.id FROM unnest(%s::uuid[], %s::text[], %s::uuid[], "
            "%s::value_type[], %s::double precision[], %s::text[], %s::jsonb[], "
            "%s::text[], %s::quality_flag[], %s::double precision[], %s::jsonb[]) "
            "WITH ORDINALITY AS u(feature_id, attribute_key, source_id, value_type, "
            "value_numeric, value_text, value_json, unit, quality_flag, confidence, "
            "lineage_json, idx) "
            "JOIN observation o ON o.project_id = %s AND o.is_current "
            "AND o.feature_id = u.feature_id AND o.attribute_key = u.attribute_key "
            "LEFT JOIN observation_lineage l "
            "ON l.project_id = o.project_id AND l.observation_id = o.id "
            "WHERE o.source_id = u.source_id AND o.value_type = u.value_type "
            "AND o.value_numeric IS NOT DISTINCT FROM u.value_numeric "
            "AND o.value_text IS NOT DISTINCT FROM u.value_text "
            "AND o.value_json IS NOT DISTINCT FROM u.value_json "
            "AND o.unit IS NOT DISTINCT FROM u.unit "
            "AND o.quality_flag IS NOT DISTINCT FROM u.quality_flag "
            "AND o.confidence IS NOT DISTINCT FROM u.confidence "
            "AND coalesce(l.lineage_json, '{}'::jsonb) "
            "  = coalesce(u.lineage_json, '{}'::jsonb)",
            (
                [str(w.feature_id) for w in writes],
                [w.attribute_key for w in writes],
                [str(w.source_id) for w in writes],
                [w.value_type for w in writes],
                [w.value_numeric for w in writes],
                [w.value_text for w in writes],
                [None if w.value_json is None else Jsonb(w.value_json) for w in writes],
                [w.unit for w in writes],
                [w.quality_flag for w in writes],
                [w.confidence for w in writes],
                [Jsonb(w.lineage_json or {}) for w in writes],
                self._project_id,
            ),
        ).fetchall()
        return {int(idx) - 1: str(oid) for idx, oid in rows}

    def retire_current_for_retired_features(self) -> int:
        """Retire current observations whose feature is no longer current.

        `NOT EXISTS` rather than the baseline's `NOT IN` subquery: the two differ
        when the inner set contains a NULL, and an anti-join is the shape the
        planner can drive from the index either way.
        """
        with self._connections.unit_of_work(), self._connections.connection() as conn:
            # The generations of what is retired move with it (read before the update:
            # afterwards the rows no longer match).
            moved = [
                observation_term(type_slug, attribute_key)
                for type_slug, attribute_key in conn.execute(
                    "SELECT DISTINCT f.type_slug, o.attribute_key FROM observation o "
                    "JOIN feature f ON f.project_id = o.project_id "
                    "  AND f.id = o.feature_id "
                    "WHERE o.project_id = %s AND o.is_current AND NOT f.is_current",
                    (self._project_id,),
                ).fetchall()
            ]
            cur = conn.execute(
                "UPDATE observation o SET valid_to = %s, is_current = false "
                "WHERE o.project_id = %s AND o.is_current AND NOT EXISTS ("
                "  SELECT 1 FROM feature f WHERE f.project_id = o.project_id "
                "  AND f.id = o.feature_id AND f.is_current"
                ")",
                (datetime.now(UTC), self._project_id),
            )
            bump_generations(conn, self._project_id, moved)
            return int(cur.rowcount or 0)

    # -- reads -------------------------------------------------------

    def exists_current_observation(
        self, *, attribute_key: str, feature_type_slug: str
    ) -> bool:
        with self._connections.connection() as conn:
            row = conn.execute(
                f"SELECT EXISTS (SELECT 1 {_CURRENT_JOIN})",
                (self._project_id, attribute_key, feature_type_slug),
            ).fetchone()
        return bool(row and row[0])

    def list_current_observation_lineage(
        self, *, attribute_key: str, feature_type_slug: str
    ) -> list[ObservationLineage]:
        with self._connections.connection() as conn:
            rows = conn.execute(
                f"SELECT o.id, o.ingestion_run_id {_CURRENT_JOIN} "
                "ORDER BY o.created_at, o.id",
                (self._project_id, attribute_key, feature_type_slug),
            ).fetchall()
        return [ObservationLineage(id=r[0], ingestion_run_id=r[1]) for r in rows]

    def list_current_observations(
        self,
        *,
        attribute_key: str | None = None,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ObservationRow]:
        if attribute_key is None and scenario_id is not None:
            raise ValueError(
                "attribute_key=None is baseline-only: a scenario overlay is "
                "defined per attribute"
            )
        params: list[Any] = [self._project_id, feature_type_slug]
        sql = (
            f"SELECT {_O_COLUMNS} FROM observation o "
            f"{_LINEAGE_JOIN} "
            "JOIN feature f ON f.project_id = o.project_id AND f.id = o.feature_id "
            "WHERE o.project_id = %s AND o.is_current AND f.is_current "
            "AND f.type_slug = %s"
        )
        if attribute_key is not None:
            sql += " AND o.attribute_key = %s"
            params.append(attribute_key)
        if scenario_id is None and cursor is not None:
            sql += (
                " AND (o.created_at, o.id) > (SELECT created_at, id FROM observation "
                "WHERE project_id = %s AND id = %s)"
            )
            params.extend([self._project_id, cursor])
        sql += " ORDER BY o.created_at, o.id"
        if scenario_id is None and limit is not None:
            sql += " LIMIT %s"
            params.append(int(limit))
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(sql, params)
            rows = [_row(r) for r in cur.fetchall()]

        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_observation_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                attribute_key=attribute_key,
            )
            rows = paginate_overlaid_rows(rows, cursor=cursor, limit=limit)
        return rows

    def list_current_values(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        include_nulls: bool = False,
    ) -> dict[FeatureId, float | None]:
        if scenario_id is not None:
            rows = self.list_current_observations(
                attribute_key=attribute_key,
                feature_type_slug=feature_type_slug,
                scenario_id=scenario_id,
            )
            return {
                r.feature_id: r.value_numeric
                for r in rows
                if include_nulls or r.value_numeric is not None
            }
        null_filter = "" if include_nulls else " AND o.value_numeric IS NOT NULL"
        with self._connections.connection() as conn:
            rows_raw = conn.execute(
                f"SELECT o.feature_id, o.value_numeric {_CURRENT_JOIN}{null_filter}",
                (self._project_id, attribute_key, feature_type_slug),
            ).fetchall()
        return {
            FeatureId(r[0]): (float(r[1]) if r[1] is not None else None)
            for r in rows_raw
        }

    def list_for_feature(
        self, feature_id: FeatureId, *, scenario_id: ScenarioId | None = None
    ) -> list[ObservationRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM observation o {_LINEAGE_JOIN} "
                "WHERE o.project_id = %s AND o.feature_id = %s AND o.is_current",
                (self._project_id, feature_id),
            )
            rows = [_row(r) for r in cur.fetchall()]
        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_observation_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                feature_id=feature_id,
            )
        return sorted(rows, key=lambda r: r.attribute_key)

    # -- digests -----------------------------------------------------

    def digest_current_observations(
        self, *, attribute_key: str, feature_type_slug: str
    ) -> str:
        with self._connections.connection() as conn:
            cached = self._generations(conn, attribute_key, feature_type_slug)
            if cached is not None:
                return cached
            row = conn.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  o.id || ':' || o.ingestion_run_id, '|' ORDER BY o.id)), 'empty') "
                + _CURRENT_JOIN,
                (self._project_id, attribute_key, feature_type_slug),
            ).fetchone()
        assert row is not None
        return f"{row[0]}|{row[1]}"

    def digest_current_values(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        include_nulls: bool = False,
    ) -> str:
        with self._connections.connection() as conn:
            cached = self._generations(conn, attribute_key, feature_type_slug)
            if cached is not None:
                # One observation generation covers both projections. A change
                # that affects only a filtered NULL over-invalidates the non-NULL
                # projection, which is safe and keeps the write contract compact.
                return f"{cached};include_nulls={include_nulls}"
            null_filter = "" if include_nulls else " AND o.value_numeric IS NOT NULL"
            row = conn.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  o.feature_id || ':' || COALESCE(o.value_numeric::text, 'null'), "
                "  '|' ORDER BY o.feature_id)), 'empty') "
                + _CURRENT_JOIN
                + null_filter,
                (self._project_id, attribute_key, feature_type_slug),
            ).fetchone()
        assert row is not None
        return f"{row[0]}|{row[1]}"

    # -- internals ---------------------------------------------------

    def _generations(
        self, conn: Any, attribute_key: str, feature_type_slug: str
    ) -> str | None:
        observation = read_generation(
            conn, self._project_id, observation_term(feature_type_slug, attribute_key)
        )
        feature = read_generation(
            conn, self._project_id, feature_term(feature_type_slug)
        )
        if observation is None or feature is None:
            return None
        return f"generations:observation={observation};feature={feature}"

    def _validate_features_current(self, conn: Any, ids: set[str]) -> None:
        """Every referenced feature must exist AND be current.

        The foreign key covers existence; it says nothing about currency, and
        currency is the half that matters — an observation written against a
        feature an orphaning re-apply just retired would be invisible to every
        read. So the check stays, and it is the same two typed errors the
        baseline raises.
        """
        if not ids:
            return
        rows = conn.execute(
            "SELECT id, is_current FROM feature WHERE project_id = %s AND id = ANY(%s)",
            (self._project_id, sorted(ids)),
        ).fetchall()
        found = {str(r[0]) for r in rows}
        missing = ids - found
        if missing:
            raise unknown_feature_ids_error("observation", missing)
        inactive = {str(fid) for fid, is_current in rows if not is_current}
        if inactive:
            raise inactive_feature_ids_error("observation", inactive)

    def _feature_types(self, conn: Any, ids: set[str]) -> dict[str, str]:
        rows = conn.execute(
            "SELECT id, type_slug FROM feature WHERE project_id = %s AND id = ANY(%s)",
            (self._project_id, sorted(ids)),
        ).fetchall()
        return {str(r[0]): r[1] for r in rows}

    def _insert(
        self,
        conn: Any,
        new_ids: list[str],
        writes: list[ObservationWrite],
        now: datetime,
    ) -> None:
        """One statement over unnested arrays — the counterpart to the baseline's
        Arrow registration, which replaced a per-row bind that cost 23.7 s on a
        290k-observation apply."""
        conn.execute(
            "INSERT INTO observation (id, project_id, feature_id, source_id, "
            "ingestion_run_id, attribute_key, value_type, value_numeric, "
            "value_text, value_json, unit, quality_flag, confidence, "
            "valid_from, valid_to, is_current, created_at) "
            "SELECT u.id, %s, u.feature_id, u.source_id, u.ingestion_run_id, "
            "u.attribute_key, u.value_type, u.value_numeric, u.value_text, "
            "u.value_json, u.unit, u.quality_flag, u.confidence, "
            "u.valid_from, NULL, true, %s "
            "FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], %s::uuid[], %s::text[], "
            "%s::value_type[], %s::double precision[], %s::text[], %s::jsonb[], "
            "%s::text[], %s::quality_flag[], %s::double precision[], %s::jsonb[], "
            "%s::timestamptz[]) AS u(id, feature_id, source_id, ingestion_run_id, "
            "attribute_key, value_type, value_numeric, value_text, value_json, unit, "
            "quality_flag, confidence, lineage_json, valid_from)",
            (
                self._project_id,
                now,
                new_ids,
                [str(w.feature_id) for w in writes],
                [str(w.source_id) for w in writes],
                [str(w.ingestion_run_id) for w in writes],
                [w.attribute_key for w in writes],
                [w.value_type for w in writes],
                [w.value_numeric for w in writes],
                [w.value_text for w in writes],
                [None if w.value_json is None else Jsonb(w.value_json) for w in writes],
                [w.unit for w in writes],
                [w.quality_flag for w in writes],
                [w.confidence for w in writes],
                [Jsonb(w.lineage_json or {}) for w in writes],
                [w.valid_from for w in writes],
            ),
        )
        # Before the first lineage row: its FK check plans against this
        # partition and must see it populated (analyze_project_partition).
        analyze_project_partition(conn, self._project_id, "observation")
        # Provenance lands in its satellite (migration 0010). Empty lineage is
        # not stored: the readers coalesce a missing row to `{}`, so writing one
        # would cost a row per observation to say nothing.
        lineage = [
            (observation_id, w.lineage_json)
            for observation_id, w in zip(new_ids, writes, strict=True)
            if w.lineage_json
        ]
        if lineage:
            conn.execute(
                "INSERT INTO observation_lineage "
                "(observation_id, project_id, lineage_json) "
                "SELECT u.id, %s, u.lineage_json "
                "FROM unnest(%s::uuid[], %s::jsonb[]) AS u(id, lineage_json)",
                (
                    self._project_id,
                    [observation_id for observation_id, _ in lineage],
                    [Jsonb(payload) for _, payload in lineage],
                ),
            )

    def export_current_observations_parquet(self, *, output_path: Path) -> None:
        """See the port. One server-side cursor streamed into parquet."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError(output_path)
        schema = pa.schema(
            [
                pa.field("feature_id", pa.string()),
                pa.field("attribute_key", pa.string()),
                pa.field("value_type", pa.string()),
                pa.field("value_numeric", pa.float64()),
                pa.field("value_text", pa.string()),
                pa.field("value_json", pa.string()),
                pa.field("unit", pa.string()),
                pa.field("quality_flag", pa.string()),
            ]
        )
        with self._connections.connection() as conn:
            stream_query_to_parquet(
                conn,
                sql=(
                    "SELECT o.feature_id::text, o.attribute_key,"
                    " o.value_type::text, o.value_numeric, o.value_text,"
                    " o.value_json::text, o.unit, o.quality_flag::text"
                    " FROM observation o"
                    " WHERE o.project_id = %s AND o.is_current"
                    " ORDER BY o.attribute_key, o.feature_id::text"
                ),
                params=(self._project_id,),
                schema=schema,
                output_path=output_path,
                cursor_name="ghsci_export_observations",
            )


__all__ = ["PostgresObservationRepository"]
