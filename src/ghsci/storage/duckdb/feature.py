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
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import (
    FeatureCountRow,
    FeatureGeoJSONRow,
    FeatureRow,
    FeatureWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.scenario_overlay import (
    apply_feature_get_overlay,
    apply_feature_overlay,
)

# A SQL-identifier guard for observation attribute_keys that get interpolated
# into MVT struct field names / column aliases (DuckDB can't bind identifiers).
# The keys are trusted registry constants; this is defence-in-depth.
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

# We always read the geometry back as a hex string via ST_AsHEXWKB so
# the Pydantic row model is backend-agnostic.
_READ_COLUMNS = (
    "id, feature_type_id, type_slug, source_id, ingestion_run_id, "
    "ST_AsHEXWKB(geometry) AS geometry_hex, name, source_record_ref, "
    "attributes_json, valid_from, valid_to, is_current, created_at"
)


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
                placeholders = ",".join(["?"] * len(chunk))
                existing_rows = self._con.execute(
                    "SELECT feature_type_id, source_id, source_record_ref, "
                    "id, type_slug, name, attributes_json, "
                    "ST_AsHEXWKB(geometry) "
                    "FROM curated.feature "
                    "WHERE is_current = TRUE "
                    "AND feature_type_id = ? "
                    "AND source_id = ? "
                    f"AND source_record_ref IN ({placeholders})",
                    [ftype, src, *chunk],
                ).fetchall()
                for row in existing_rows:
                    key = (str(row[0]), str(row[1]), row[2])
                    existing_by_identity[key] = row

        with atomic(self._con):
            # Decide each write's fate against the pre-fetched map.
            # Three branches (see commentary block below):
            # 1. existing matches identity + content → no-op, preserve id
            # 2. no existing → INSERT with caller-provided or fresh id
            # 3. existing identity, different content → retire + INSERT
            #    with fresh uuid4 (id reuse is unsafe per M6 fix #28)
            retire_identities: list[tuple[str, str, str]] = []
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
                    new_id = str(uuid4())
                else:
                    # Branch 2: first apply with caller-provided id
                    # (deterministic uuid5 from M6-fix-#28-aware
                    # loaders) or fresh uuid4.
                    new_id = str(write.id) if write.id is not None else str(uuid4())
                new_ids.append(new_id)
                inserts.append((new_id, write))

            # Bulk retire — chunk row-value IN to avoid binder blow-up.
            # Bulk retire — group by (feature_type_id, source_id) for
            # the same DuckDB-row-value-IN-pathology reason documented
            # in the lookup above.
            retire_groups: dict[tuple[str, str], list[str]] = defaultdict(list)
            for ftype, src, ref in retire_identities:
                retire_groups[(ftype, src)].append(ref)
            _RETIRE_CHUNK = 5000
            for (ftype, src), refs in retire_groups.items():
                for start in range(0, len(refs), _RETIRE_CHUNK):
                    chunk_refs = refs[start : start + _RETIRE_CHUNK]
                    placeholders = ",".join(["?"] * len(chunk_refs))
                    self._con.execute(
                        "UPDATE curated.feature SET valid_to = ?, "
                        "is_current = FALSE "
                        "WHERE is_current = TRUE "
                        "AND feature_type_id = ? "
                        "AND source_id = ? "
                        f"AND source_record_ref IN ({placeholders})",
                        [now, ftype, src, *chunk_refs],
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
                    self._con.execute(
                        "UPDATE curated.feature SET valid_to = ?, "
                        "is_current = FALSE "
                        "WHERE is_current = TRUE "
                        "AND feature_type_id = ? "
                        "AND source_id = ? "
                        "AND source_record_ref NOT IN "
                        "(SELECT ref FROM _feat_keep_refs) "
                        "AND ingestion_run_id::VARCHAR NOT IN "
                        "(SELECT run FROM _feat_keep_runs)",
                        [now, ftype, src],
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
                import pyarrow as _pa

                n = len(inserts)
                table = _pa.table(
                    {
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
                    }
                )
                self._con.register("_feat_bulk_insert", table)
                try:
                    self._con.execute(
                        "INSERT INTO curated.feature ("
                        " id, feature_type_id, type_slug, source_id, ingestion_run_id, "
                        " geometry, name, source_record_ref, attributes_json, "
                        " valid_from, valid_to, is_current, created_at) "
                        "SELECT id, feature_type_id, type_slug, source_id, "
                        " ingestion_run_id, ST_GeomFromHEXWKB(geometry_wkb_hex), "
                        " name, source_record_ref, attributes_json, "
                        " valid_from, valid_to, is_current, created_at "
                        "FROM _feat_bulk_insert"
                    )
                finally:
                    self._con.unregister("_feat_bulk_insert")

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
        baseline_rows = self._fetchall(sql, params)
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
            src_crs = self._layer_geometry_crs(feature_type_slug)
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
        src_crs = self._layer_geometry_crs(feature_type_slug)
        reproject: Callable[[Any], Any] | None = None
        if src_crs != "EPSG:4326":
            from functools import partial

            import pyproj
            from shapely.ops import (
                transform as _shapely_transform,
            )

            _to_4326 = pyproj.Transformer.from_crs(
                src_crs, "EPSG:4326", always_xy=True
            ).transform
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
                    geometry=shapely.geometry.mapping(geom),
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
        placeholders = ", ".join("?" for _ in attribute_keys)
        sql = (
            "SELECT feature_id, attribute_key, value_numeric "
            "FROM curated.observation "
            f"WHERE is_current = TRUE AND quality_flag != 'null' "
            f"AND value_numeric IS NOT NULL AND attribute_key IN ({placeholders})"
        )
        rows = self._fetchall(sql, list(attribute_keys))
        out: dict[str, dict[str, float]] = {}
        for fid, key, value in rows:
            out.setdefault(str(fid), {})[key] = float(value)
        return out

    def _layer_geometry_crs(self, type_slug: str) -> str:
        """The CRS the layer's ``curated.feature`` geometry is stored in.

        Canonical curated geometry is EPSG:4326 (region, grid_cell, poi,
        open_space, …) — that's the invariant every read path assumes.
        ``sample_point`` is the lone exception: ``SamplePointLoader`` emits
        points in the network's metric ``target_crs`` (they are generated by
        walking the projected network and are consumed by the accessibility
        indicators in that same metric space — see ``sample_point.py`` "Sample
        points inherit that CRS"). So a sample_point read must transform FROM that
        metric CRS, read from the network sentinel (the same source
        ``_network_layer_tile`` uses). Falls back to EPSG:4326 if no network
        sentinel exists — purely defensive: no sample points can exist without a
        network upstream.
        """
        if type_slug != "sample_point":
            return "EPSG:4326"
        rows = self._fetchall(
            "SELECT attributes_json FROM curated.feature "
            "WHERE is_current = TRUE AND type_slug = 'network' LIMIT 1"
        )
        if not rows:
            return "EPSG:4326"
        raw = rows[0][0]
        attrs = json.loads(raw) if isinstance(raw, str) else (raw or {})
        return str(attrs.get("target_crs") or "EPSG:4326")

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
    ) -> bytes | None:
        # Network edges live in an on-disk GeoParquet referenced by the sentinel
        # feature, not in curated.feature — a separate read path.
        if type_slug == "network":
            return self._network_layer_tile(z=z, x=x, y=y, extent=extent, buffer=buffer)
        # Choropleth: bake a per-feature observation value into the tile so the
        # client can colour by it (the geojson path does the same via
        # ``include_observations``). The attribute is a trusted registry constant,
        # not user input, but guard it as a SQL identifier since it's interpolated
        # into the struct field + alias (DuckDB can't bind identifiers).
        obs_join = ""
        obs_field = ""
        obs_params: list[Any] = []
        if include_observation is not None:
            if not _IDENT_RE.match(include_observation):
                raise ValueError(
                    f"invalid observation attribute: {include_observation!r}"
                )
            obs_join = (
                " LEFT JOIN curated.observation o "
                "ON o.feature_id = f.id AND o.is_current = TRUE "
                "AND o.quality_flag != 'null' AND o.attribute_key = ?"
            )
            obs_field = f", o.value_numeric AS {include_observation}"
            obs_params = [include_observation]
        # Reads go through ``self._con`` (a ``ThreadSafeConnection`` — per-thread
        # cursor + process-wide serialization), so concurrent Explore tile reads
        # from FastAPI's threadpool are safe with no per-call cursor.
        # Source CRS of the stored geometry. Canonically EPSG:4326, but
        # ``sample_point`` is stored in the network's metric CRS — transform
        # FROM that, or the tile-intersect (UTM metres vs a 4326 envelope)
        # matches nothing and every sample_point tile silently 204s.
        src_crs = self._layer_geometry_crs(type_slug)
        # ``always_xy := true`` keeps lon/lat (x,y) order — without it
        # ST_Transform emits EPSG:4326 authority order (lat,lon) and the
        # tile-intersect never matches. ST_TileEnvelope → ST_Extent gives the
        # BOX_2D ST_AsMVTGeom needs. The WHERE intersect (in the geometry's
        # own CRS) uses the rt_feature_geometry RTREE. COUNT(*) distinguishes
        # a truly-empty tile (ST_AsMVT over 0 rows still returns a ~22-byte
        # empty-layer blob) → None → HTTP 204.
        mvt_struct = "{geom: mvtgeom, id: id, name: name" + (
            f", {include_observation}: {include_observation}}}"
            if include_observation is not None
            else "}"
        )
        sql = (
            "WITH tile AS (SELECT ST_TileEnvelope(?, ?, ?) AS g3857), "
            "bounds AS (SELECT ST_Extent(g3857) AS b FROM tile), "
            "src AS ("
            "  SELECT ST_AsMVTGeom("
            "           ST_Transform(f.geometry, ?, 'EPSG:3857',"
            "                        always_xy := true),"
            "           (SELECT b FROM bounds), ?, ?, true) AS mvtgeom,"
            "         f.id::VARCHAR AS id, f.name AS name" + obs_field + " "
            "  FROM curated.feature f" + obs_join + " "
            "  WHERE f.is_current = TRUE AND f.type_slug = ? "
            "    AND ST_Intersects("
            "          f.geometry,"
            "          ST_Transform((SELECT g3857 FROM tile), 'EPSG:3857',"
            "                       ?, always_xy := true))"
            ") "
            f"SELECT ST_AsMVT({mvt_struct}, ?, ?, 'geom') "
            "AS tile, COUNT(*) AS nfeat FROM src WHERE mvtgeom IS NOT NULL"
        )
        row = self._con.execute(
            sql,
            [
                z,
                x,
                y,
                src_crs,
                extent,
                buffer,
                *obs_params,
                type_slug,
                src_crs,
                type_slug,
                extent,
            ],
        ).fetchone()
        if row is None or not row[1]:
            return None
        blob = row[0]
        return bytes(blob) if blob is not None else None

    def _network_layer_tile(
        self, *, z: int, x: int, y: int, extent: int, buffer: int
    ) -> bytes | None:
        """MVT for the pedestrian network. Edges are NOT curated.feature rows —
        they live in the ``network`` sentinel's on-disk GeoParquet
        (``edges_path``) in the project's metric ``target_crs``. Everything
        (sentinel lookup + parquet read + MVT) runs through ``self._con`` (a
        ``ThreadSafeConnection``), so concurrent tile reads are safe.

        Both GeoParquet encodings are handled: GeoArrow LineString reads as a
        ``STRUCT(x,y)[]`` (rebuilt via ``ST_MakeLine``); the WKB fallback reads
        as a native ``GEOMETRY``.
        """
        sentinel = self._con.execute(
            "SELECT attributes_json FROM curated.feature "
            "WHERE is_current = TRUE AND type_slug = 'network' LIMIT 1"
        ).fetchone()
        if sentinel is None:
            return None
        attrs_raw = sentinel[0]
        attrs = (
            json.loads(attrs_raw) if isinstance(attrs_raw, str) else (attrs_raw or {})
        )
        edges_path = attrs.get("edges_path")
        if not edges_path:
            return None
        if not Path(str(edges_path)).is_file():
            raise NotFoundError(
                f"network edges artifact missing on disk: {edges_path}",
                context={"edges_path": str(edges_path)},
            )
        target_crs = str(attrs.get("target_crs") or "EPSG:3857")

        coltype_row = self._con.execute(
            "SELECT typeof(geometry) FROM read_parquet(?) LIMIT 1",
            [str(edges_path)],
        ).fetchone()
        if coltype_row is None:
            return None
        coltype = str(coltype_row[0])
        if coltype.startswith("GEOMETRY"):
            geom_expr = "geometry"
        elif coltype.startswith("STRUCT"):
            # GeoArrow LineString → STRUCT(x DOUBLE, y DOUBLE)[]; rebuild it.
            geom_expr = "ST_MakeLine(list_transform(geometry, p -> ST_Point(p.x, p.y)))"
        else:
            raise NotImplementedError(
                f"unsupported network edge geometry encoding: {coltype}"
            )

        sql = (
            "WITH tile AS (SELECT ST_TileEnvelope(?, ?, ?) AS g3857), "
            "bounds AS (SELECT ST_Extent(g3857) AS b FROM tile), "
            "edges AS ("
            f"  SELECT ST_Transform({geom_expr}, ?, 'EPSG:3857',"
            "          always_xy := true) AS g,"
            "         (u::VARCHAR || '-' || v::VARCHAR || '-' || key::VARCHAR) AS id "
            "  FROM read_parquet(?)"
            "), "
            "src AS ("
            "  SELECT ST_AsMVTGeom(g, (SELECT b FROM bounds), ?, ?, true) AS mvtgeom,"
            "         id FROM edges WHERE ST_Intersects(g, (SELECT g3857 FROM tile))"
            ") "
            "SELECT ST_AsMVT({geom: mvtgeom, id: id}, 'network', ?, 'geom') AS tile, "
            "COUNT(*) AS nfeat FROM src WHERE mvtgeom IS NOT NULL"
        )
        row = self._con.execute(
            sql, [z, x, y, target_crs, str(edges_path), extent, buffer, extent]
        ).fetchone()
        if row is None or not row[1]:
            return None
        blob = row[0]
        return bytes(blob) if blob is not None else None


__all__ = ["DuckdbFeatureRepository"]
