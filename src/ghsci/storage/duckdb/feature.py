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
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from ghsci.storage.duckdb._layer_crs import layer_geometry_crs
from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.duckdb._shared import (
    bulk_insert_arrow,
    coerce_json,
    fetch_all_dicts,
    fetch_one_dict,
    fetch_one_row,
    json_field,
    placeholders,
    retire_current_by_ids,
)
from ghsci.storage.duckdb.input_generation import (
    bump_generations,
    feature_term,
    read_generation,
)
from ghsci.storage.duckdb.tile import DuckdbTileReader
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    FeatureId,
    IngestionRunId,
    ScenarioId,
    new_row_id,
)
from ghsci.storage.interfaces.feature import (
    FeatureCountRow,
    FeatureGeoJSONRow,
    FeatureRow,
    FeatureWrite,
    GridBlock,
    GridPyramidBuild,
    PointFeatures,
    SpatialFeature,
    TileIndicator,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.row_mapping import feature_row
from ghsci.storage.scenario_overlay import (
    apply_feature_get_overlay,
    apply_feature_overlay,
    paginate_overlaid_rows,
)

# We always read the geometry back as a hex string via ST_AsHEXWKB so
# the Pydantic row model is backend-agnostic.
_READ_COLUMNS = (
    "id, feature_type_id, type_slug, source_id, ingestion_run_id, "
    "ST_AsHEXWKB(geometry) AS geometry_hex, name, source_record_ref, "
    "attributes_json, valid_from, valid_to, is_current, created_at"
)


def _numeric_attribute(value: Any) -> float | None:
    """An ``attributes_json`` value as a float, or ``None`` if it isn't one.

    Mirrors what ``TRY_CAST(attributes_json ->> ? AS DOUBLE)`` does on the baseline
    path, so the scenario overlay and the SQL projection agree about what "absent"
    means. Booleans are rejected: ``float(True)`` is 1.0, which would silently make a
    flag look like full coverage."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _row_from_dict(d: dict[str, Any]) -> FeatureRow:
    return feature_row(d, json_of=json_field, aware=_aware)


class DuckdbFeatureRepository:
    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        scenarios: ScenarioRepository | None = None,
    ) -> None:
        self._con = connection
        self._scenarios: ScenarioRepository | None = scenarios
        # MVT tiling is a serving concern with no backend-neutral form — composed and
        # delegated to so this repository stays the canonical feature read/write
        # path. See ``tile.py``.
        self._tiles = DuckdbTileReader(connection)

    def _fetchall(
        self, sql: str, params: list[Any] | None = None
    ) -> list[tuple[Any, ...]]:
        """Run a read and return all rows. ``self._con`` is a
        ``ThreadSafeConnection`` (per-thread cursor + process-wide serialization
        + eager result materialization — see ``threadsafe.py``), so the Explore
        endpoints' concurrent threadpool reads are safe with no per-call cursor."""
        return self._con.execute(sql, params or []).fetchall()

    def bulk_insert_features(
        self, features: Iterable[FeatureWrite]
    ) -> list[FeatureRow]:
        return self.apply_features(features)[0]

    def apply_features(
        self, features: Iterable[FeatureWrite]
    ) -> tuple[list[FeatureRow], list[str]]:
        # Materialize once: the iterable may be a generator.
        writes = list(features)
        if not writes:
            return [], []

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

        # Within-batch identity-tuple collision check (round-2 fresh
        # review CRITICAL): two writes in the same batch with the
        # same (feature_type_id, source_id, source_record_ref) would
        # both find no entry in the pre-fetched existence map and
        # both insert as is_current=TRUE, violating the cardinality
        # invariant. The prior per-row loop had the same gap. Reject
        # at the batch boundary so the caller fixes their own data
        # rather than relying on downstream UPDATE retirement to mask
        # the error.
        identity_seen: dict[tuple[str, str, str], int] = {}
        for idx, w in enumerate(writes):
            key = (
                str(w.feature_type_id),
                str(w.source_id),
                w.source_record_ref,
            )
            if key in identity_seen:
                from ghsci.storage.errors import PreconditionFailedError

                raise PreconditionFailedError(
                    f"FeatureWrite batch has duplicate identity tuples: "
                    f"writes #{identity_seen[key]} and #{idx} share "
                    f"(feature_type_id={key[0]!r}, source_id={key[1]!r}, "
                    f"source_record_ref={key[2]!r})",
                )
            identity_seen[key] = idx

        now = datetime.now(UTC)
        new_ids: list[str] = []

        # Bulk-fetch every existing-current row matching this batch's
        # identity tuples in ONE query per (feature_type_id, source_id)
        # group. Grouping is critical for two reasons:
        #
        # 1. The prior `(CAST(feature_type_id AS VARCHAR), CAST(source_id
        #    AS VARCHAR), source_record_ref) IN (VALUES ...)` formulation
        #    forced DuckDB to cast every UUID in curated.feature to a
        #    string and join against a 30k-tuple VALUES list. Measured
        #    pathologically slow: 30k sample_point inserts spent >40
        #    minutes inside the DuckDB engine on Las Palmas (sample
        #    showed 100% in _duckdb.so). Killed and rewritten.
        #
        # 2. In practice every batch comes from one loader, writing one
        #    feature type, sourced from one slot — so the typical
        #    grouping is N=1 with simple equality on the UUID columns
        #    and a plain IN list on source_record_ref. DuckDB handles
        #    that as a hash-semi-join in milliseconds.
        from collections import defaultdict

        groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for w in writes:
            groups[(str(w.feature_type_id), str(w.source_id))].append(
                w.source_record_ref
            )

        existing_by_identity: dict[tuple[str, str, str], tuple[Any, ...]] = {}
        _LOOKUP_CHUNK = 5000
        for (ftype, src), refs in groups.items():
            for chunk_start in range(0, len(refs), _LOOKUP_CHUNK):
                chunk = refs[chunk_start : chunk_start + _LOOKUP_CHUNK]
                ph = placeholders(len(chunk))
                existing_rows = self._con.execute(
                    "SELECT feature_type_id, source_id, source_record_ref, "
                    "id, type_slug, name, attributes_json, "
                    "ST_AsHEXWKB(geometry) "
                    "FROM curated.feature "
                    "WHERE is_current = TRUE "
                    "AND feature_type_id = ? "
                    "AND source_id = ? "
                    f"AND source_record_ref IN ({ph})",
                    [ftype, src, *chunk],
                ).fetchall()
                for row in existing_rows:
                    key = (str(row[0]), str(row[1]), row[2])
                    existing_by_identity[key] = row

        # Ids a row already owns, current OR retired. A retired row keeps its
        # id forever (id-keyed FKs point at rows), so a caller-provided
        # deterministic id is only usable while nothing holds it: a feature
        # inserted deterministically, retired by branch 3 for a content
        # change, then orphaned leaves that id owned by history while its
        # identity tuple has no current row. Reissuing it would put two rows
        # under one id, and id-keyed FK checks would read the retired twin
        # ("N referenced feature id(s) are not current" on a valid re-apply).
        provided_ids = [str(w.id) for w in writes if w.id is not None]
        taken_ids: set[str] = set()
        for chunk_start in range(0, len(provided_ids), _LOOKUP_CHUNK):
            chunk = provided_ids[chunk_start : chunk_start + _LOOKUP_CHUNK]
            ph = placeholders(len(chunk))
            taken_ids.update(
                str(row[0])
                for row in self._con.execute(
                    f"SELECT id FROM curated.feature WHERE id::VARCHAR IN ({ph})",
                    chunk,
                ).fetchall()
            )

        with atomic(self._con):
            mutated_type_slugs: set[str] = set()
            # Decide each write's fate against the pre-fetched map.
            # Three branches (see commentary block below):
            # 1. existing matches identity + content → no-op, preserve id
            # 2. no existing → INSERT with caller-provided or fresh id
            # 3. existing identity, different content → retire + INSERT
            #    with fresh uuid4 (id reuse is unsafe per M6 fix #28)
            retire_identities: list[tuple[str, str, str]] = []
            # Ids this batch retires, for the caller's dependents sweep.
            retired_ids: list[str] = []
            inserts: list[tuple[str, FeatureWrite]] = []
            for write in writes:
                key = (
                    str(write.feature_type_id),
                    str(write.source_id),
                    write.source_record_ref,
                )
                existing = existing_by_identity.get(key)
                new_attrs = write.attributes_json or {}
                if (
                    existing is not None
                    and existing[4] == write.type_slug
                    and existing[5] == write.name
                    and json.loads(existing[6] or "{}") == new_attrs
                    and (existing[7] or "").upper() == write.geometry_wkb_hex.upper()
                ):
                    # Branch 1: no-op, preserve existing id.
                    new_ids.append(str(existing[3]))
                    continue
                if existing is not None:
                    # Branch 3: retire then insert with FRESH uuid4
                    # (the deterministic id would collide with the
                    # just-retired row's id; scenarios pointing at the
                    # old id see the retired row — documented M6
                    # limitation).
                    retire_identities.append(key)
                    retired_ids.append(str(existing[3]))
                    new_id = str(new_row_id())
                else:
                    # Branch 2: first apply with caller-provided id
                    # (deterministic uuid5 from M6-fix-#28-aware
                    # loaders) or fresh uuid4. "First" is by IDENTITY,
                    # which does not make the deterministic id free —
                    # a retired row may still own it (see taken_ids).
                    new_id = (
                        str(write.id) if write.id is not None else str(new_row_id())
                    )
                    if new_id in taken_ids:
                        new_id = str(new_row_id())
                new_ids.append(new_id)
                inserts.append((new_id, write))

            # Bulk retire — group by (feature_type_id, source_id) for the
            # same DuckDB-row-value-IN pathology documented in the lookup
            # above; retire_current_by_ids chunks the ref list per group.
            retire_groups: dict[tuple[str, str], list[str]] = defaultdict(list)
            for ftype, src, ref in retire_identities:
                retire_groups[(ftype, src)].append(ref)
            for (ftype, src), refs in retire_groups.items():
                retire_current_by_ids(
                    self._con,
                    table="curated.feature",
                    id_column="source_record_ref",
                    ids=refs,
                    now=now,
                    extra_predicate="AND feature_type_id = ? AND source_id = ?",
                    extra_params=[ftype, src],
                )

            # Orphan retirement, keyed on the ingestion run. The incoming
            # batch's ingestion run is authoritative for its (feature_type_id,
            # source_id) group: retire a current row only when it is BOTH
            # absent from this batch's refs AND from a DIFFERENT ingestion run.
            # That retires the orphans of a CHANGED re-apply (new
            # ingestion_run_id → e.g. RasterGridLoader after the AOI changes →
            # new px_{row}_{col} ids), which would otherwise leave the prior
            # grid is_current=TRUE and "double" the map layer, WITHOUT falsely
            # retiring (a) siblings written in the SAME run (chunked/multi-batch
            # writes, or two features authored by one ingestion — the old
            # ref-only sweep nuked these when a batch was a partial set) or
            # (b) branch-1 UNCHANGED features across a content-changed re-apply
            # (old run_id but their ref reappears, so the ref guard keeps them).
            # NOT IN over registered relations — not bound IN lists — sidesteps
            # the row-value binder pathology documented above; correct
            # un-chunked.
            import pyarrow as _pa

            run_groups: dict[tuple[str, str], set[str]] = defaultdict(set)
            for w in writes:
                run_groups[(str(w.feature_type_id), str(w.source_id))].add(
                    str(w.ingestion_run_id)
                )

            for (ftype, src), refs in groups.items():
                ref_table = _pa.table({"ref": list(set(refs))})
                run_table = _pa.table({"run": list(run_groups[(ftype, src)])})
                self._con.register("_feat_keep_refs", ref_table)
                self._con.register("_feat_keep_runs", run_table)
                try:
                    update_result = self._con.execute(
                        "UPDATE curated.feature SET valid_to = ?, "
                        "is_current = FALSE "
                        "WHERE is_current = TRUE "
                        "AND feature_type_id = ? "
                        "AND source_id = ? "
                        "AND source_record_ref NOT IN "
                        "(SELECT ref FROM _feat_keep_refs) "
                        "AND ingestion_run_id::VARCHAR NOT IN "
                        "(SELECT run FROM _feat_keep_runs) "
                        "RETURNING id",
                        [now, ftype, src],
                    )
                    orphans = [str(row[0]) for row in update_result.fetchall()]
                    retired_ids.extend(orphans)
                    if orphans:
                        mutated_type_slugs.update(
                            w.type_slug
                            for w in writes
                            if str(w.feature_type_id) == ftype
                            and str(w.source_id) == src
                        )
                finally:
                    self._con.unregister("_feat_keep_refs")
                    self._con.unregister("_feat_keep_runs")

            # Bulk INSERT via DuckDB's vectorized Arrow ingestion.
            # The geometry column needs ``ST_GeomFromHEXWKB`` applied
            # per row; we register an Arrow table carrying the HEX
            # string and let DuckDB SELECT through the spatial function.
            # See observation.py for the same pattern (3.5x faster at
            # Las Palmas accessibility apply: 23.7s → 6.7s on 290k rows).
            if inserts:
                mutated_type_slugs.update(w.type_slug for _, w in inserts)
                n = len(inserts)
                bulk_insert_arrow(
                    self._con,
                    relation="_feat_bulk_insert",
                    columns={
                        "id": [new_id for new_id, _ in inserts],
                        "feature_type_id": [str(w.feature_type_id) for _, w in inserts],
                        "type_slug": [w.type_slug for _, w in inserts],
                        "source_id": [str(w.source_id) for _, w in inserts],
                        "ingestion_run_id": [
                            str(w.ingestion_run_id) for _, w in inserts
                        ],
                        "geometry_wkb_hex": [w.geometry_wkb_hex for _, w in inserts],
                        "name": [w.name for _, w in inserts],
                        "source_record_ref": [w.source_record_ref for _, w in inserts],
                        "attributes_json": [
                            json.dumps(w.attributes_json or {}) for _, w in inserts
                        ],
                        "valid_from": [w.valid_from for _, w in inserts],
                        "valid_to": [None] * n,
                        "is_current": [True] * n,
                        "created_at": [now] * n,
                    },
                    insert_sql=(
                        "INSERT INTO curated.feature ("
                        " id, feature_type_id, type_slug, source_id, ingestion_run_id, "
                        " geometry, name, source_record_ref, attributes_json, "
                        " valid_from, valid_to, is_current, created_at) "
                        "SELECT id, feature_type_id, type_slug, source_id, "
                        " ingestion_run_id, ST_GeomFromHEXWKB(geometry_wkb_hex), "
                        " name, source_record_ref, attributes_json, "
                        " valid_from, valid_to, is_current, created_at "
                        "FROM _feat_bulk_insert"
                    ),
                )

            bump_generations(
                self._con, (feature_term(slug) for slug in mutated_type_slugs)
            )

        if not new_ids:
            return [], retired_ids
        ph = placeholders(len(new_ids))
        dicts = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_READ_COLUMNS} FROM curated.feature WHERE id IN ({ph})",
                new_ids,
            )
        )
        # Preserve insertion order.
        by_id = {str(d["id"]): d for d in dicts}
        return [_row_from_dict(by_id[i]) for i in new_ids], retired_ids

    def retire_dependents_of(self, feature_ids: Sequence[str]) -> None:
        # The columnar apply's sweep: scoped to these ids, so its cost follows
        # the batch, and it moves the generations of what it retires.
        from ghsci.storage.duckdb.columnar_apply import (
            _retire_dependents_of_retired_features,
        )

        if not feature_ids:
            return
        with atomic(self._con):
            bump_generations(
                self._con,
                _retire_dependents_of_retired_features(
                    self._con, list(feature_ids), datetime.now(UTC)
                ),
            )

    def get(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> FeatureRow:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_READ_COLUMNS} FROM curated.feature WHERE id = ?",
                [str(feature_id)],
            )
        )
        baseline = _row_from_dict(row) if row is not None else None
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

    def retire_current_features_of_type(self, feature_type_slug: str) -> int:
        now = datetime.now(UTC)
        with atomic(self._con):
            retired = [
                str(row[0])
                for row in self._con.execute(
                    "UPDATE curated.feature SET valid_to = ?, is_current = FALSE "
                    "WHERE is_current = TRUE AND type_slug = ? RETURNING id",
                    [now, feature_type_slug],
                ).fetchall()
            ]
            if retired:
                bump_generations(self._con, [feature_term(feature_type_slug)])
                # A retired stop takes its observations and edges with it, as
                # an orphaned one does.
                self.retire_dependents_of(retired)
        return len(retired)

    def exists_current_feature_type(self, feature_type_slug: str) -> bool:
        """Scalar presence probe with no geometry or domain-row materialization."""
        row = self._con.execute(
            "SELECT EXISTS ("
            "SELECT 1 FROM curated.feature "
            "WHERE is_current = TRUE AND type_slug = ?"
            ")",
            [feature_type_slug],
        ).fetchone()
        return bool(row and row[0])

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

        # Baseline pagination belongs in DuckDB. Scenario reads still need the
        # complete baseline before applying add/remove/override deltas, so they
        # retain the bounded-in-Python compatibility path below.
        if scenario_id is None and cursor is not None:
            clauses.append(
                "row(created_at, id) > ("
                "SELECT row(created_at, id) "
                "FROM curated.feature WHERE id = ? LIMIT 1"
                ")"
            )
            params.append(cursor)

        sql = (
            f"SELECT {_READ_COLUMNS} FROM curated.feature "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at, id"
        )
        if scenario_id is None and limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        baseline_dicts = fetch_all_dicts(self._con.execute(sql, params))
        rows = [_row_from_dict(d) for d in baseline_dicts]

        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_feature_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                feature_type_slug=feature_type_slug,
            )

        if scenario_id is not None:
            rows = paginate_overlaid_rows(rows, cursor=cursor, limit=limit)
        else:
            rows.sort(key=lambda r: (r.created_at, str(r.id)))
        return rows

    def digest_current_features(self, *, feature_type_slug: str) -> str:
        """Order-independent identity of the current rows of one type, computed
        inside DuckDB: ``count | md5(sorted (id, ingestion_run_id) pairs)``.

        Baseline only; the predicate mirrors ``list_current_features`` exactly
        (same table, same currency filter) so the digest changes precisely when
        the fingerprint's row-lineage tuples would. Backs the indicators'
        cheap reuse key — no Python row materialization."""
        generation = read_generation(self._con, feature_term(feature_type_slug))
        if generation is not None:
            return f"generation:{generation}"
        row = fetch_one_row(
            self._con.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  id || ':' || ingestion_run_id, '|' ORDER BY id)), 'empty') "
                "FROM curated.feature "
                "WHERE is_current = TRUE AND type_slug = ?",
                [feature_type_slug],
            )
        )
        return f"{row[0]}|{row[1]}"

    def list_current_feature_ids(
        self,
        *,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
    ) -> list[FeatureId]:
        """Project only ids; keep million-row identity reads columnar in DuckDB."""
        if scenario_id is None:
            return [
                FeatureId(row[0])
                for row in self._con.execute(
                    "SELECT id FROM curated.feature "
                    "WHERE is_current = TRUE AND type_slug = ? ORDER BY created_at, id",
                    [feature_type_slug],
                ).fetchall()
            ]
        # Scenario overlays are Python-domain operations in v1. Preserve their
        # semantics, while the production baseline path stays projection-only.
        return [
            row.id
            for row in self.list_current_features(
                feature_type_slug=feature_type_slug, scenario_id=scenario_id
            )
        ]

    def list_current_point_features(
        self, *, feature_type_slug: str, attribute_keys: tuple[str, ...] = ()
    ) -> PointFeatures:
        import numpy as np

        # A key present with a JSON null reads "null", absent reads NULL — the
        # difference a dict lookup of attributes_json sees.
        attribute_sql = "".join(
            ", CASE WHEN json_exists(attributes_json, ?) "
            "THEN coalesce(json_extract_string(attributes_json, ?), 'null') END"
            for _key in attribute_keys
        )
        paths = [f'$."{key}"' for key in attribute_keys for _ in range(2)]
        rows = self._con.execute(
            "SELECT id, ingestion_run_id, ST_X(geometry), ST_Y(geometry)"
            f"{attribute_sql} FROM curated.feature WHERE is_current = TRUE "
            "AND type_slug = ? ORDER BY created_at, id",
            [*paths, feature_type_slug],
        ).fetchall()
        columns = list(zip(*rows, strict=True)) or [()] * (4 + len(attribute_keys))
        return PointFeatures(
            ids=[FeatureId(value) for value in columns[0]],
            ingestion_run_ids=[IngestionRunId(value) for value in columns[1]],
            x=np.array(columns[2], dtype=np.float64),
            y=np.array(columns[3], dtype=np.float64),
            attributes={
                key: list(column)
                for key, column in zip(attribute_keys, columns[4:], strict=True)
            },
        )

    def list_current_spatial_features(
        self,
        *,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
    ) -> list[SpatialFeature]:
        """Read only fields consumed by spatial indicator kernels."""
        if scenario_id is None:
            rows = self._con.execute(
                "SELECT id, ingestion_run_id, type_slug, ST_AsHEXWKB(geometry), "
                "attributes_json "
                "FROM curated.feature WHERE is_current = TRUE AND type_slug = ? "
                "ORDER BY created_at, id",
                [feature_type_slug],
            ).fetchall()
            return [
                SpatialFeature(
                    id=FeatureId(row[0]),
                    ingestion_run_id=IngestionRunId(row[1]),
                    type_slug=row[2],
                    geometry_wkb_hex=row[3],
                    attributes_json=coerce_json(row[4]) or {},
                )
                for row in rows
            ]
        return [
            SpatialFeature(
                id=row.id,
                ingestion_run_id=row.ingestion_run_id,
                type_slug=row.type_slug,
                geometry_wkb_hex=row.geometry_wkb_hex,
                attributes_json=row.attributes_json,
            )
            for row in self.list_current_features(
                feature_type_slug=feature_type_slug, scenario_id=scenario_id
            )
        ]

    def digest_current_feature_attribute(
        self, *, feature_type_slug: str, attribute_key: str
    ) -> str:
        """Identity of one attribute's current VALUES (not lineage) — a
        re-derivation that changes only the number must change this digest.
        Mirrors ``list_current_feature_attribute``'s baseline read: same
        ``->>`` extract, same TRY_CAST, NULL kept distinct from 0.0."""
        generation = read_generation(self._con, feature_term(feature_type_slug))
        if generation is not None:
            return f"generation:{generation}"
        row = fetch_one_row(
            self._con.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  id || ':' || COALESCE(CAST(TRY_CAST(attributes_json ->> ? AS DOUBLE)"
                "    AS VARCHAR), 'null'), '|' ORDER BY id)), 'empty') "
                "FROM curated.feature "
                "WHERE is_current = TRUE AND type_slug = ?",
                [f"$.{attribute_key}", feature_type_slug],
            )
        )
        return f"{row[0]}|{row[1]}"

    def list_current_feature_attribute(
        self,
        *,
        feature_type_slug: str,
        attribute_key: str,
        scenario_id: ScenarioId | None = None,
    ) -> dict[FeatureId, float | None]:
        if scenario_id is None:
            # Baseline: straight to the JSON column, id + scalar only, no WKB. This is
            # the hot path — it backs the coverage multiplier on every regional
            # weighted mean, once per grid cell in the project.
            #
            # `->>` yields NULL when the key is absent; TRY_CAST yields NULL when the
            # value is not a number. Both surface as None, and the aggregation guard
            # raises on either — which is right, since neither is a usable fraction.
            # What matters is that NULL never quietly becomes 0.0.
            rows = self._fetchall(
                "SELECT id, TRY_CAST(attributes_json ->> ? AS DOUBLE) "
                "FROM curated.feature "
                "WHERE is_current = TRUE AND type_slug = ?",
                [f"$.{attribute_key}", feature_type_slug],
            )
            return {
                FeatureId(r[0]): (None if r[1] is None else float(r[1])) for r in rows
            }
        # Scenario: the overlay adds and removes whole features, and a scenario-added
        # cell carries its attributes in the delta payload — so the resolved set has to
        # come from the overlay, which works in FeatureRow terms. Pay the WKB here; a
        # scenario's delta set is small, and correctness beats the projection win.
        return {
            feature.id: _numeric_attribute(feature.attributes_json.get(attribute_key))
            for feature in self.list_current_features(
                feature_type_slug=feature_type_slug, scenario_id=scenario_id
            )
        }

    def count_current_features_by_type(
        self,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> list[FeatureCountRow]:
        if scenario_id is None:
            rows = self._fetchall(
                "SELECT type_slug, COUNT(*) FROM curated.feature "
                "WHERE is_current = TRUE GROUP BY type_slug ORDER BY type_slug"
            )
            return [FeatureCountRow(type_slug=r[0], count=int(r[1])) for r in rows]
        # Scenario overlay can add/remove features → count the resolved set.
        from collections import Counter

        features = self.list_current_features(scenario_id=scenario_id)
        counts = Counter(f.type_slug for f in features)
        return [
            FeatureCountRow(type_slug=slug, count=count)
            for slug, count in sorted(counts.items())
        ]

    def list_current_features_geojson(
        self,
        *,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        limit: int | None = None,
        include_observations: list[str] | None = None,
    ) -> list[FeatureGeoJSONRow]:
        # Choropleth support: resolve each requested observation attribute's
        # current numeric value per feature, once, up front — then merge into
        # each row's properties as it's built (both the SQL and scenario-overlay
        # branches). Empty/None ⇒ no-op (the common, flat-fill case).
        obs_by_feature = (
            self._observation_values_by_feature(include_observations)
            if include_observations
            else {}
        )

        def _merge_obs(fid: FeatureId, base: dict[str, Any]) -> dict[str, Any]:
            extra = obs_by_feature.get(str(fid))
            return {**base, **extra} if extra else base

        if scenario_id is None:
            # Stored CRS: EPSG:4326 for every layer except sample_point (network
            # metric CRS). GeoJSON is always WGS84, so transform the output + the
            # bbox filter when the layer isn't already 4326. The common 4326 path
            # stays byte-identical — no ST_Transform wrapper, so the
            # rt_feature_geometry RTREE still serves the bbox intersect. CRS
            # values are BOUND (never interpolated): CRSReference only checks for
            # an ``AUTHORITY:CODE`` shape, not SQL-safety.
            src_crs = layer_geometry_crs(self._con, feature_type_slug)
            is_4326 = src_crs == "EPSG:4326"
            params: list[Any] = []
            if is_4326:
                geom_out = "geometry"
            else:
                geom_out = "ST_Transform(geometry, ?, 'EPSG:4326', always_xy := true)"
                params.append(src_crs)
            clauses = ["is_current = TRUE", "type_slug = ?"]
            params.append(feature_type_slug)
            if bbox is not None:
                # RTREE-friendly intersect against the stored geometry. The bbox
                # is WGS84; for a non-4326 layer transform the envelope INTO the
                # stored CRS (a single constant geometry) so the comparison runs
                # in the geometry's own space.
                if is_4326:
                    clauses.append(
                        "ST_Intersects(geometry, ST_MakeEnvelope(?, ?, ?, ?))"
                    )
                    params.extend([float(b) for b in bbox])
                else:
                    clauses.append(
                        "ST_Intersects(geometry, ST_Transform("
                        "ST_MakeEnvelope(?, ?, ?, ?), 'EPSG:4326', ?, "
                        "always_xy := true))"
                    )
                    params.extend([float(b) for b in bbox])
                    params.append(src_crs)
            sql = (
                f"SELECT id, type_slug, ST_AsGeoJSON({geom_out}) AS geom_json, "
                "name, attributes_json FROM curated.feature "
                f"WHERE {' AND '.join(clauses)} ORDER BY created_at, id"
            )
            if limit is not None:
                sql += " LIMIT ?"
                params.append(int(limit))
            rows = self._fetchall(sql, params)
            out: list[FeatureGeoJSONRow] = []
            for r in rows:
                geom_json = r[2]
                if geom_json is None:
                    continue
                fid = FeatureId(r[0])
                base_props = json.loads(r[4]) if isinstance(r[4], str) else (r[4] or {})
                out.append(
                    FeatureGeoJSONRow(
                        id=fid,
                        type_slug=r[1],
                        geometry=json.loads(geom_json),
                        name=r[3],
                        properties=_merge_obs(fid, base_props),
                    )
                )
            return out

        # Scenario overlay: resolve via the WKB read path, then convert
        # geometry with shapely (overlay-added features are rare).
        import shapely.geometry
        import shapely.wkb
        from shapely.geometry import box

        # Same CRS contract as the non-scenario branch: stored geometry is
        # EPSG:4326 except sample_point (network metric CRS). GeoJSON output AND
        # the WGS84 bbox filter both need 4326, so reproject the WKB geometry up
        # front for a non-4326 layer. Without this, a sample_point geojson under
        # a scenario would emit raw UTM coords and a bbox filter would compare
        # UTM metres against a lon/lat box and drop every feature.
        src_crs = layer_geometry_crs(self._con, feature_type_slug)
        reproject: Callable[[Any], Any] | None = None
        if src_crs != "EPSG:4326":
            from functools import partial

            from shapely.ops import (
                transform as _shapely_transform,
            )

            from ghsci.spatial.geo import _transformer

            _to_4326 = _transformer(src_crs, "EPSG:4326").transform
            reproject = partial(_shapely_transform, _to_4326)

        feature_rows = self.list_current_features(
            feature_type_slug=feature_type_slug,
            scenario_id=scenario_id,
            limit=limit,
        )
        bbox_geom = box(*bbox) if bbox is not None else None
        resolved: list[FeatureGeoJSONRow] = []
        for row in feature_rows:
            geom = shapely.wkb.loads(bytes.fromhex(row.geometry_wkb_hex))
            if reproject is not None:
                geom = reproject(geom)  # now EPSG:4326, like the stored-4326 layers
            if bbox_geom is not None and not geom.intersects(bbox_geom):
                continue
            resolved.append(
                FeatureGeoJSONRow(
                    id=row.id,
                    type_slug=row.type_slug,
                    # Round-tripped through JSON so this branch hands back
                    # the same container types as the baseline branch above
                    # (lists, not shapely's tuples). Identical once
                    # serialised either way, but a caller that compares the
                    # two reads in Python — or indexes into `coordinates` —
                    # should not have to care which one produced the row.
                    # `json.dumps` writes each float with `repr`, so the
                    # values survive the trip exactly.
                    geometry=json.loads(json.dumps(shapely.geometry.mapping(geom))),
                    name=row.name,
                    properties=_merge_obs(row.id, dict(row.attributes_json)),
                )
            )
        return resolved

    def _observation_values_by_feature(
        self, attribute_keys: list[str]
    ) -> dict[str, dict[str, float]]:
        """``{str(feature_id): {attribute_key: value_numeric}}`` for the current,
        non-null numeric observations of the given ``attribute_keys``.

        One query (no per-feature scan); merged into geojson ``properties`` to
        drive choropleth layers. ``attribute_key`` is the only filter — values
        are keyed by ``feature_id``, so an attribute that lives on one feature
        type (e.g. ``population_total`` on grid cells) only matches those
        features when merged. Bound params (never interpolated)."""
        if not attribute_keys:
            return {}
        ph = placeholders(len(attribute_keys))
        sql = (
            "SELECT feature_id, attribute_key, value_numeric "
            "FROM curated.observation "
            f"WHERE is_current = TRUE AND quality_flag != 'null' "
            f"AND value_numeric IS NOT NULL AND attribute_key IN ({ph})"
        )
        rows = self._fetchall(sql, list(attribute_keys))
        out: dict[str, dict[str, float]] = {}
        for fid, key, value in rows:
            out.setdefault(str(fid), {})[key] = float(value)
        return out

    def read_layer_tile(
        self,
        *,
        type_slug: str,
        z: int,
        x: int,
        y: int,
        scenario_id: ScenarioId | None = None,
        extent: int = 4096,
        buffer: int = 64,
        simplify_tolerance_m: float | None = None,
        include_observation: str | None = None,
        pyramid_key: str | None = None,
        indicator: TileIndicator | None = None,
    ) -> bytes | None:
        """One MVT for a ``(z, x, y)`` slippy tile, or ``None`` for an empty tile.

        Delegated to the composed ``DuckdbTileReader``: the ``ST_AsMVT`` tiling
        SQL is a serving concern with no backend-neutral form (see ``tile.py`` and the
        ``FeatureRepository`` protocol docstring). The repository keeps the
        ``read_layer_tile`` contract so the route + tests are unchanged."""
        return self._tiles.read_layer_tile(
            type_slug=type_slug,
            z=z,
            x=x,
            y=y,
            scenario_id=scenario_id,
            extent=extent,
            buffer=buffer,
            simplify_tolerance_m=simplify_tolerance_m,
            include_observation=include_observation,
            pyramid_key=pyramid_key,
            indicator=indicator,
        )

    def grid_pyramid_exists(self, *, pyramid_key: str) -> bool:
        """Whether the grid block pyramid ``pyramid_key`` names is stored."""
        return self._tiles.grid_pyramid_exists(pyramid_key=pyramid_key)

    def build_grid_pyramid(
        self, *, pyramid_key: str, scope: Collection[FeatureId] | None
    ) -> GridPyramidBuild | None:
        """Store the current grid's block pyramid (see the port)."""
        return self._tiles.build_grid_pyramid(pyramid_key=pyramid_key, scope=scope)

    def grid_block_rows(self, *, pyramid_key: str, z: int) -> list[GridBlock]:
        """The stored blocks of one overview zoom, by block key."""
        return self._tiles.grid_block_rows(pyramid_key=pyramid_key, z=z)

    def baked_indicator_slugs(self, type_slug: str) -> tuple[str, ...]:
        """Indicator slugs available to bake as tile attributes for a layer."""
        return self._tiles.baked_indicator_slugs(type_slug)

    def baked_result_set_ids(self, slugs: tuple[str, ...]) -> dict[str, list[str]]:
        """Bake-key material: current succeeded result_set ids per baked slug."""
        return self._tiles.baked_result_set_ids(slugs)

    def export_layer_flatgeobuf(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> None:
        """Database-native, streaming build-plane export for PMTiles."""
        self._tiles.export_layer_flatgeobuf(
            type_slug=type_slug,
            output_path=output_path,
            include_observation=include_observation,
            include_indicators=include_indicators,
            indicator_scope=indicator_scope,
        )

    def export_layer_overviews_flatgeobuf(
        self,
        *,
        type_slug: str,
        finest_block_m: float,
        output_paths: Sequence[Path],
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> None:
        self._tiles.export_layer_overviews_flatgeobuf(
            type_slug=type_slug,
            finest_block_m=finest_block_m,
            output_paths=output_paths,
            include_observation=include_observation,
            include_indicators=include_indicators,
            indicator_scope=indicator_scope,
        )

    def export_layer_geoparquet(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
        file_metadata: Mapping[str, str] | None = None,
    ) -> None:
        """Database-native, streaming analytics-lane export."""
        self._tiles.export_layer_geoparquet(
            type_slug=type_slug,
            output_path=output_path,
            include_observation=include_observation,
            include_indicators=include_indicators,
            indicator_scope=indicator_scope,
            file_metadata=file_metadata,
        )


__all__ = ["DuckdbFeatureRepository"]
