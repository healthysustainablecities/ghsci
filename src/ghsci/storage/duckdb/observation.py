"""DuckDB-backed ``ObservationRepository``.

Current-row uniqueness on ``(feature_id, attribute_key)`` enforced
via repository-level read-modify-write. The retire-then-insert
sequence runs inside ``ghsci.storage.duckdb.transactions.atomic()``
so a partial failure rolls back rather than leaving an identity
with no current row.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.duckdb._shared import (
    bulk_insert_arrow,
    fetch_all_dicts,
    fetch_one_row,
    json_field,
    quote_literal,
    registered,
    validate_feature_ids_current,
)
from ghsci.storage.duckdb.geoparquet import PARQUET_COPY_OPTIONS
from ghsci.storage.duckdb.input_generation import (
    bump_generations,
    feature_term,
    feature_types_for_ids,
    observation_term,
    read_generation,
)
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    ScenarioId,
    new_row_id,
)
from ghsci.storage.interfaces.observation import (
    ObservationRow,
    ObservationWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.row_mapping import observation_row
from ghsci.storage.scenario_overlay import (
    apply_observation_overlay,
    paginate_overlaid_rows,
)

#: The observation row WITHOUT provenance. `lineage_json` moved to
#: `curated.observation_lineage` in migration 0015 (Postgres 0010 is the same
#: change in the other dialect) — it was 64% of the row and the value paths
#: never read it. Readers that want it add `_LINEAGE_JOIN`.
_BASE_COLUMNS = (
    "id, feature_id, source_id, ingestion_run_id, "
    "attribute_key, value_type, value_numeric, value_text, value_json, "
    "unit, quality_flag, confidence, "
    "valid_from, valid_to, is_current, created_at"
)

#: An absent satellite row and an empty object are the same value to every
#: reader, which is what lets 0015 store only non-empty provenance.
_LINEAGE_SELECT = "COALESCE(ol.lineage_json, '{}') AS lineage_json"
_LINEAGE_JOIN = "LEFT JOIN curated.observation_lineage ol ON ol.observation_id = o.id"

#: Qualified with `o.` because every read now joins the satellite.
_COLUMNS = (
    ", ".join(f"o.{c}" for c in _BASE_COLUMNS.split(", ")) + f", {_LINEAGE_SELECT}"
)


def _row_from_dict(d: dict[str, Any]) -> ObservationRow:
    return observation_row(d, json_of=json_field, aware=_aware)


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
        return self.list_observations_by_ids(
            self.write_current_observations(observations)
        )

    def write_current_observations(
        self, observations: Iterable[ObservationWrite]
    ) -> list[str]:
        writes = list(observations)
        if not writes:
            return []

        now = datetime.now(UTC)

        with atomic(self._con):
            # App-layer FK validation: feature_id must exist in
            # curated.feature (SQL FK dropped in migration 0002 —
            # DuckDB v1.x UPDATE-on-FK-referenced-parent blocker).
            validate_feature_ids_current(
                self._con,
                {str(w.feature_id) for w in writes},
                entity="observation",
            )
            feature_types = feature_types_for_ids(
                self._con, (w.feature_id for w in writes)
            )

            # An identical current observation is kept, as in the columnar
            # apply: re-issuing it only re-stamped the run that last derived it.
            kept = _current_identical(self._con, writes)
            new_id_of = {
                i: str(new_row_id()) for i in range(len(writes)) if i not in kept
            }
            ids = [kept.get(i) or new_id_of[i] for i in range(len(writes))]
            writes_in = writes
            writes = [writes_in[i] for i in new_id_of]

            # Retire in ONE statement over the changed (feature, key) pairs, as
            # Postgres does: the per-key loop of 1,000-id IN lists was 384
            # UPDATEs, 2.1 s, on Turin's 376k heat values (0.2 s joined).
            pairs = dict.fromkeys((str(w.feature_id), w.attribute_key) for w in writes)
            if pairs:
                with registered(
                    self._con,
                    "_obs_retire",
                    {
                        "feature_id": [f for f, _ in pairs],
                        "attribute_key": [k for _, k in pairs],
                    },
                ):
                    self._con.execute(
                        "UPDATE curated.observation SET valid_to = ?, is_current = FALSE "
                        "FROM _obs_retire t "
                        "WHERE curated.observation.is_current "
                        "AND curated.observation.feature_id = CAST(t.feature_id AS UUID) "
                        "AND curated.observation.attribute_key = t.attribute_key",
                        [now],
                    )

            # Bulk INSERT via DuckDB's vectorized DataFrame ingestion.
            # The prior parameterized ``INSERT INTO ... VALUES (?,...),(?,...)``
            # path was ~80 µs/row at Las Palmas scale (290k observations
            # = 23.7 s apply time). DuckDB binds + parses each row
            # individually under that path. Registering a Python list as
            # a relation and INSERTing via SELECT lets DuckDB ingest in
            # vectorized C with one bind per column instead of one per
            # row-tuple — 5-10x faster on Las Palmas-scale bulk loads.
            n = len(writes)
            chunk_ids = list(new_id_of.values())
            if n:
                bulk_insert_arrow(
                    self._con,
                    relation="_obs_bulk_insert",
                    columns={
                        "id": chunk_ids,
                        "feature_id": [str(w.feature_id) for w in writes],
                        "source_id": [str(w.source_id) for w in writes],
                        "ingestion_run_id": [str(w.ingestion_run_id) for w in writes],
                        "attribute_key": [w.attribute_key for w in writes],
                        "value_type": [w.value_type for w in writes],
                        "value_numeric": [w.value_numeric for w in writes],
                        "value_text": [w.value_text for w in writes],
                        "value_json": [
                            json.dumps(w.value_json)
                            if w.value_json is not None
                            else None
                            for w in writes
                        ],
                        "unit": [w.unit for w in writes],
                        "quality_flag": [w.quality_flag for w in writes],
                        "confidence": [w.confidence for w in writes],
                        "lineage_json": [
                            json.dumps(w.lineage_json or {}) for w in writes
                        ],
                        "valid_from": [w.valid_from for w in writes],
                        "valid_to": [None] * n,
                        "is_current": [True] * n,
                        "created_at": [now] * n,
                    },
                    insert_sql=(
                        f"INSERT INTO curated.observation ({_BASE_COLUMNS}) "
                        f"SELECT {_BASE_COLUMNS} FROM _obs_bulk_insert"
                    ),
                )
            # Provenance lands in its satellite (migration 0015). Empty lineage
            # is not stored: the readers coalesce a missing row to `{}`, so a row
            # per observation would cost a write to say nothing.
            lineage_pairs = [
                (observation_id, json.dumps(write.lineage_json))
                for observation_id, write in zip(chunk_ids, writes, strict=True)
                if write.lineage_json
            ]
            if lineage_pairs:
                bulk_insert_arrow(
                    self._con,
                    relation="_obs_lineage_bulk_insert",
                    columns={
                        "observation_id": [oid for oid, _ in lineage_pairs],
                        "lineage_json": [payload for _, payload in lineage_pairs],
                    },
                    insert_sql=(
                        "INSERT INTO curated.observation_lineage "
                        "(observation_id, lineage_json) "
                        "SELECT observation_id, lineage_json "
                        "FROM _obs_lineage_bulk_insert"
                    ),
                )

            bump_generations(
                self._con,
                (
                    observation_term(
                        feature_types[str(write.feature_id)], write.attribute_key
                    )
                    for write in writes
                ),
            )

        return ids

    def list_observations_by_ids(self, ids: Sequence[str]) -> list[ObservationRow]:
        if not ids:
            return []
        with registered(
            self._con, "_obs_by_id", {"id": list(ids), "ord": list(range(len(ids)))}
        ):
            dicts = fetch_all_dicts(
                self._con.execute(
                    f"SELECT {_COLUMNS} FROM _obs_by_id t "
                    "JOIN curated.observation o ON o.id = CAST(t.id AS UUID) "
                    f"{_LINEAGE_JOIN} ORDER BY t.ord"
                )
            )
        return [_row_from_dict(d) for d in dicts]

    def retire_current_for_retired_features(self) -> int:
        """Retire current observations whose feature row is no longer current;
        returns the count (0 == zero-orphan invariant holds). The generations of what
        was retired move with it."""
        with atomic(self._con):
            moved = [
                observation_term(type_slug, attribute_key)
                for type_slug, attribute_key in self._con.execute(
                    "SELECT DISTINCT f.type_slug, o.attribute_key "
                    "FROM curated.observation o "
                    "JOIN curated.feature f ON f.id = o.feature_id "
                    "WHERE o.is_current = TRUE AND f.is_current = FALSE"
                ).fetchall()
            ]
            row = self._con.execute(
                "UPDATE curated.observation "
                "SET valid_to = ?, is_current = FALSE "
                "WHERE is_current = TRUE "
                "AND feature_id NOT IN "
                "(SELECT id FROM curated.feature WHERE is_current = TRUE)",
                [datetime.now(UTC)],
            ).fetchone()
            bump_generations(self._con, moved)
        return int(row[0]) if row else 0

    def retire_current_observations_of_key(self, attribute_key: str) -> int:
        with atomic(self._con):
            # Read before the update: afterwards the rows no longer match.
            moved = [
                observation_term(type_slug, attribute_key)
                for (type_slug,) in self._con.execute(
                    "SELECT DISTINCT f.type_slug FROM curated.observation o "
                    "JOIN curated.feature f ON f.id = o.feature_id "
                    "WHERE o.is_current = TRUE AND o.attribute_key = ?",
                    [attribute_key],
                ).fetchall()
            ]
            row = self._con.execute(
                "UPDATE curated.observation SET valid_to = ?, is_current = FALSE "
                "WHERE is_current = TRUE AND attribute_key = ?",
                [datetime.now(UTC), attribute_key],
            ).fetchone()
            bump_generations(self._con, moved)
        return int(row[0]) if row else 0

    def list_current_observation_scopes(
        self, *, source_id: DataSourceId
    ) -> set[tuple[str, str]]:
        rows = self._con.execute(
            "SELECT DISTINCT f.type_slug, o.attribute_key "
            "FROM curated.observation o "
            "JOIN curated.feature f ON f.id = o.feature_id "
            "WHERE o.is_current = TRUE AND f.is_current = TRUE AND o.source_id = ?",
            [str(source_id)],
        ).fetchall()
        return {(str(type_slug), str(key)) for type_slug, key in rows}

    def exists_current_observation(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
    ) -> bool:
        """Scalar presence probe with no observation-row materialization."""
        row = self._con.execute(
            "SELECT EXISTS ("
            "SELECT 1 FROM curated.observation o "
            "JOIN curated.feature f ON f.id = o.feature_id "
            "WHERE o.is_current = TRUE AND f.is_current = TRUE "
            "AND o.attribute_key = ? AND f.type_slug = ?"
            ")",
            [attribute_key, feature_type_slug],
        ).fetchone()
        return bool(row and row[0])

    def digest_current_observations(
        self, *, attribute_key: str, feature_type_slug: str
    ) -> str:
        """Order-independent identity of the current observation rows'
        ``(id, ingestion_run_id)`` lineage — the same pairs the fingerprint's
        row branch hashes, with the same currency predicate (including the
        feature-currency gate) as ``list_current_observations``. Baseline
        only. Backs the indicators' cheap reuse key."""
        observation_generation = read_generation(
            self._con, observation_term(feature_type_slug, attribute_key)
        )
        feature_generation = read_generation(self._con, feature_term(feature_type_slug))
        if observation_generation is not None and feature_generation is not None:
            return (
                f"generations:observation={observation_generation};"
                f"feature={feature_generation}"
            )
        row = fetch_one_row(
            self._con.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  o.id || ':' || o.ingestion_run_id, '|' ORDER BY o.id)), 'empty') "
                "FROM curated.observation o "
                "JOIN curated.feature f ON f.id = o.feature_id "
                "WHERE o.is_current = TRUE AND f.is_current = TRUE "
                "AND o.attribute_key = ? AND f.type_slug = ?",
                [attribute_key, feature_type_slug],
            )
        )
        return f"{row[0]}|{row[1]}"

    def digest_current_values(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        include_nulls: bool = False,
    ) -> str:
        """Identity of the projected ``(feature_id, value_numeric)`` items —
        exactly what the fingerprint's values branch hashes, with
        ``list_current_values``'s baseline predicate (feature-currency gate,
        optional NULL filter). NULL kept distinct from 0.0."""
        observation_generation = read_generation(
            self._con, observation_term(feature_type_slug, attribute_key)
        )
        feature_generation = read_generation(self._con, feature_term(feature_type_slug))
        if observation_generation is not None and feature_generation is not None:
            # One observation generation covers both projections. A change that
            # affects only a filtered NULL over-invalidates the non-NULL projection,
            # which is safe and keeps the write contract compact.
            return (
                f"generations:observation={observation_generation};"
                f"feature={feature_generation};include_nulls={include_nulls}"
            )
        null_filter = "" if include_nulls else " AND o.value_numeric IS NOT NULL"
        row = fetch_one_row(
            self._con.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  o.feature_id || ':' || COALESCE(CAST(o.value_numeric AS VARCHAR),"
                "    'null'), '|' ORDER BY o.feature_id)), 'empty') "
                "FROM curated.observation o "
                "JOIN curated.feature f ON f.id = o.feature_id "
                "WHERE o.is_current = TRUE AND f.is_current = TRUE "
                f"AND o.attribute_key = ? AND f.type_slug = ?{null_filter}",
                [attribute_key, feature_type_slug],
            )
        )
        return f"{row[0]}|{row[1]}"

    def list_current_observations(
        self,
        *,
        attribute_key: str | None = None,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        feature_ids: Collection[FeatureId] | None = None,
    ) -> list[ObservationRow]:
        if attribute_key is None and scenario_id is not None:
            raise ValueError(
                "attribute_key=None is baseline-only: a scenario overlay is "
                "defined per attribute"
            )
        if feature_ids is not None and not feature_ids:
            return []
        clauses = [
            "o.is_current = TRUE",
            # Gate on the FEATURE's currency too: an observation can be
            # current while its feature was retired by an orphaning
            # re-apply (different source_record_ref set). Without this,
            # indicators read stale values off retired features.
            "f.is_current = TRUE",
            "f.type_slug = ?",
        ]
        params: list[Any] = [feature_type_slug]
        if attribute_key is not None:
            clauses.append("o.attribute_key = ?")
            params.append(attribute_key)
        if feature_ids is not None:
            clauses.append("o.feature_id IN (SELECT unnest(?::UUID[]))")
            params.append(list(feature_ids))
        # Baseline keyset pagination is evaluated by DuckDB. Scenario overlays
        # require the complete baseline and retain their compatibility path.
        if scenario_id is None and cursor is not None:
            clauses.append(
                "row(o.created_at, o.id) > ("
                "SELECT row(created_at, id) "
                "FROM curated.observation WHERE id = ? LIMIT 1"
                ")"
            )
            params.append(cursor)
        column_list = _COLUMNS
        sql = (
            f"SELECT {column_list} "
            "FROM curated.observation o "
            f"{_LINEAGE_JOIN} "
            "JOIN curated.feature f ON f.id = o.feature_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY o.created_at, o.id"
        )
        if scenario_id is None and limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))

        baseline_dicts = fetch_all_dicts(self._con.execute(sql, params))
        rows = [_row_from_dict(d) for d in baseline_dicts]

        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_observation_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                attribute_key=attribute_key,
                feature_ids=feature_ids,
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

    def export_current_observations_parquet(self, *, output_path: Path) -> None:
        """See the port. One COPY, no Python rows."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError(output_path)
        self._con.execute(
            "COPY (SELECT o.feature_id::VARCHAR AS feature_id, o.attribute_key,"
            " o.value_type, o.value_numeric, o.value_text,"
            " CAST(o.value_json AS VARCHAR) AS value_json, o.unit,"
            " o.quality_flag FROM curated.observation o"
            " WHERE o.is_current = TRUE"
            " ORDER BY o.attribute_key, feature_id"
            f") TO {quote_literal(str(output_path))} WITH ({PARQUET_COPY_OPTIONS})"
        )


def _current_identical(con: Any, writes: list[ObservationWrite]) -> dict[int, str]:
    """Write index -> id of the current observation that already says exactly
    what the write says: value, type, unit, flag, confidence, source and
    lineage. Values and lineage compare as the JSON text this writer stores, so
    a key order that differs re-issues the row, which is the safe direction."""
    import pyarrow as pa

    con.register(
        "_obs_cmp",
        pa.table(
            {
                "idx": list(range(len(writes))),
                "feature_id": [str(w.feature_id) for w in writes],
                "attribute_key": [w.attribute_key for w in writes],
                "source_id": [str(w.source_id) for w in writes],
                "value_type": [w.value_type for w in writes],
                "value_numeric": pa.array(
                    [w.value_numeric for w in writes], type=pa.float64()
                ),
                "value_text": pa.array(
                    [w.value_text for w in writes], type=pa.string()
                ),
                "value_json": pa.array(
                    [
                        json.dumps(w.value_json) if w.value_json is not None else None
                        for w in writes
                    ],
                    type=pa.string(),
                ),
                "unit": pa.array([w.unit for w in writes], type=pa.string()),
                "quality_flag": [w.quality_flag for w in writes],
                "confidence": pa.array(
                    [w.confidence for w in writes], type=pa.float64()
                ),
                "lineage_json": [json.dumps(w.lineage_json or {}) for w in writes],
            }
        ),
    )
    try:
        rows = con.execute(
            "SELECT c.idx, CAST(o.id AS VARCHAR) FROM _obs_cmp c "
            "JOIN curated.observation o ON o.is_current = TRUE "
            "AND o.feature_id = CAST(c.feature_id AS UUID) "
            "AND o.attribute_key = c.attribute_key "
            "LEFT JOIN curated.observation_lineage l ON l.observation_id = o.id "
            "WHERE CAST(o.source_id AS VARCHAR) = c.source_id "
            "AND o.value_type = c.value_type "
            "AND o.value_numeric IS NOT DISTINCT FROM c.value_numeric "
            "AND o.value_text IS NOT DISTINCT FROM c.value_text "
            "AND CAST(o.value_json AS VARCHAR) IS NOT DISTINCT FROM c.value_json "
            "AND o.unit IS NOT DISTINCT FROM c.unit "
            "AND o.quality_flag IS NOT DISTINCT FROM c.quality_flag "
            "AND o.confidence IS NOT DISTINCT FROM c.confidence "
            "AND coalesce(CAST(l.lineage_json AS VARCHAR), '{}') = c.lineage_json"
        ).fetchall()
    finally:
        con.unregister("_obs_cmp")
    return {int(idx): oid for idx, oid in rows}


__all__ = ["DuckdbObservationRepository"]
