"""Postgres ``FeatureRepository`` — ``curated.feature`` writes + scenario reads.

Current-row uniqueness on ``(feature_type_id, source_id, source_record_ref)``
is a partial unique INDEX here, not a repository read-modify-write. The baseline
has to do it in Python — "DuckDB v1.5 has no partial unique indexes" — and its
own migration promises Postgres would get the index. The RMW still runs, because
it decides WHICH of three things happens to each write; the index is what makes
the decision safe when two writers reach it at once.

Geometry crosses the port as plain WKB hex, as it does on DuckDB, so this reads
``upper(encode(ST_AsBinary(...), 'hex'))`` and writes ``ST_GeomFromWKB(decode(...))``.
Uppercase to match ``ST_AsHEXWKB``: the value is round-tripped to callers that
compare it to what they wrote.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import (
    FeatureId,
    IngestionRunId,
    ProjectId,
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
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.row_mapping import feature_row
from ghsci.storage.scenario_overlay import (
    apply_feature_get_overlay,
    apply_feature_overlay,
    paginate_overlaid_rows,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._partitions import analyze_project_partition
from ghsci_server.storage_postgres._rows import aware_identity, dict_cursor, json_or
from ghsci_server.storage_postgres.input_generation import (
    bump_generations,
    feature_term,
    read_generation,
)

_GEOM_OUT = "upper(encode(ST_AsBinary(geometry), 'hex')) AS geometry_hex"

_READ_COLUMNS = (
    "id, feature_type_id, type_slug, source_id, ingestion_run_id, "
    f"{_GEOM_OUT}, name, source_record_ref, attributes_json, valid_from, "
    "valid_to, is_current, created_at"
)

# One numeric scalar out of attributes_json, matching `_numeric_attribute` in the
# DuckDB adapter exactly: a JSON number becomes a float, everything else — absent,
# string, boolean — becomes NULL. `jsonb_typeof` is what excludes booleans, which
# matters: `(x ->> 'flag')::float8` would turn `true` into an error and a bare
# cast of `1` into full coverage. There is no TRY_CAST in Postgres, and this is
# more exact than one anyway.
_NUMERIC_ATTR = (
    "CASE WHEN jsonb_typeof(attributes_json -> %s) = 'number' "
    "THEN (attributes_json ->> %s)::double precision END"
)


def _row(d: dict[str, Any]) -> FeatureRow:
    return feature_row(d, json_of=json_or, aware=aware_identity)


class PostgresFeatureRepository:
    def __init__(
        self,
        connections: PostgresConnections,
        project_id: ProjectId,
        scenarios: ScenarioRepository | None = None,
    ) -> None:
        self._connections = connections
        self._project_id = project_id
        self._scenarios = scenarios
        from ghsci_server.storage_postgres.tile import PostgresTileReader

        self._tiles = PostgresTileReader(connections, project_id)

    # -- write -------------------------------------------------------

    def bulk_insert_features(
        self, features: Iterable[FeatureWrite]
    ) -> list[FeatureRow]:
        return self.apply_features(features)[0]

    def apply_features(
        self, features: Iterable[FeatureWrite]
    ) -> tuple[list[FeatureRow], list[str]]:
        writes = list(features)
        if not writes:
            return [], []
        self._reject_duplicate_batch_keys(writes)

        with self._connections.connection() as conn, conn.transaction():
            existing = self._current_by_identity(conn, writes)
            taken = self._taken_ids(conn, writes)

            retire: list[tuple[str, str, str]] = []
            # Ids this batch retires, for the caller's dependents sweep.
            retired_ids: list[str] = []
            inserts: list[tuple[str, FeatureWrite]] = []
            new_ids: list[str] = []
            mutated: set[str] = set()

            for write in writes:
                key = (
                    str(write.feature_type_id),
                    str(write.source_id),
                    write.source_record_ref,
                )
                prior = existing.get(key)
                if prior is not None and _unchanged(prior, write):
                    # Branch 1: no-op, keep the existing id.
                    new_ids.append(str(prior["id"]))
                    continue
                if prior is not None:
                    # Branch 3: retire, then insert under a FRESH id. Reusing the
                    # deterministic one would put two rows under it, and an
                    # id-keyed check would read the retired twin.
                    retire.append(key)
                    retired_ids.append(str(prior["id"]))
                    new_id = str(new_row_id())
                else:
                    # Branch 2: first apply by IDENTITY — which does not make a
                    # caller-supplied id free, since a retired row may still own it.
                    new_id = (
                        str(write.id) if write.id is not None else str(new_row_id())
                    )
                    if new_id in taken:
                        new_id = str(new_row_id())
                new_ids.append(new_id)
                inserts.append((new_id, write))

            if retire:
                self._retire(conn, retire)
                mutated.update(
                    w.type_slug
                    for w in writes
                    if (str(w.feature_type_id), str(w.source_id), w.source_record_ref)
                    in set(retire)
                )
            orphan_slugs, orphan_ids = self._retire_orphans(conn, writes)
            mutated.update(orphan_slugs)
            retired_ids.extend(orphan_ids)
            if inserts:
                mutated.update(w.type_slug for _, w in inserts)
                self._insert(conn, inserts)
                analyze_project_partition(conn, self._project_id, "feature")
            bump_generations(
                conn, self._project_id, (feature_term(slug) for slug in mutated)
            )

            with dict_cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_READ_COLUMNS} FROM feature WHERE id = ANY(%s)",
                    (new_ids,),
                )
                by_id = {str(d["id"]): d for d in cur.fetchall()}
        return [_row(by_id[i]) for i in new_ids], retired_ids

    def retire_dependents_of(self, feature_ids: Sequence[str]) -> None:
        if not feature_ids:
            return
        with self._connections.connection() as conn, conn.transaction():
            bump_generations(
                conn,
                self._project_id,
                self._retire_dependents(conn, list(feature_ids), datetime.now(UTC)),
            )

    def _retire_dependents(
        self, conn: Any, feature_ids: list[str], now: datetime
    ) -> list[Any]:
        """The columnar apply's sweep, as in the DuckDB edition: scoped to these
        ids; returns the generation terms it moved."""
        from ghsci_server.storage_postgres.columnar_apply import (
            _retire_dependents_of_retired_features,
        )

        return _retire_dependents_of_retired_features(
            conn, self._project_id, feature_ids, now
        )

    # -- reads -------------------------------------------------------

    def get(
        self, feature_id: FeatureId, *, scenario_id: ScenarioId | None = None
    ) -> FeatureRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_READ_COLUMNS} FROM feature "
                "WHERE project_id = %s AND id = %s",
                (self._project_id, feature_id),
            )
            found = cur.fetchone()
        baseline = None if found is None else _row(found)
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
        with self._connections.connection() as conn, conn.transaction():
            retired = [
                str(row[0])
                for row in conn.execute(
                    "UPDATE feature SET valid_to = %s, is_current = false "
                    "WHERE project_id = %s AND is_current AND type_slug = %s "
                    "RETURNING id",
                    (now, self._project_id, feature_type_slug),
                ).fetchall()
            ]
            if retired:
                bump_generations(
                    conn,
                    self._project_id,
                    [
                        feature_term(feature_type_slug),
                        *self._retire_dependents(conn, retired, now),
                    ],
                )
        return len(retired)

    def exists_current_feature_type(self, feature_type_slug: str) -> bool:
        with self._connections.connection() as conn:
            row = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM feature WHERE project_id = %s "
                "AND is_current AND type_slug = %s)",
                (self._project_id, feature_type_slug),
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
        clauses = ["project_id = %s", "is_current"]
        params: list[Any] = [self._project_id]
        if feature_type_slug is not None:
            clauses.append("type_slug = %s")
            params.append(feature_type_slug)
        # Baseline pagination belongs in the database. Scenario reads need the
        # complete baseline before add/remove/override deltas are applied, so
        # they keep the bounded-in-Python path below.
        if scenario_id is None and cursor is not None:
            clauses.append(
                "(created_at, id) > (SELECT created_at, id FROM feature "
                "WHERE project_id = %s AND id = %s)"
            )
            params.extend([self._project_id, cursor])
        sql = (
            f"SELECT {_READ_COLUMNS} FROM feature WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at, id"
        )
        if scenario_id is None and limit is not None:
            sql += " LIMIT %s"
            params.append(int(limit))
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(sql, params)
            rows = [_row(r) for r in cur.fetchall()]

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

    def list_current_feature_ids(
        self, *, feature_type_slug: str, scenario_id: ScenarioId | None = None
    ) -> list[FeatureId]:
        if scenario_id is not None:
            return [
                r.id
                for r in self.list_current_features(
                    feature_type_slug=feature_type_slug, scenario_id=scenario_id
                )
            ]
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM feature WHERE project_id = %s AND is_current "
                "AND type_slug = %s ORDER BY created_at, id",
                (self._project_id, feature_type_slug),
            ).fetchall()
        return [FeatureId(r[0]) for r in rows]

    def list_current_spatial_features(
        self, *, feature_type_slug: str, scenario_id: ScenarioId | None = None
    ) -> list[SpatialFeature]:
        if scenario_id is not None:
            return [
                SpatialFeature(
                    id=r.id,
                    ingestion_run_id=r.ingestion_run_id,
                    type_slug=r.type_slug,
                    geometry_wkb_hex=r.geometry_wkb_hex,
                    attributes_json=r.attributes_json,
                )
                for r in self.list_current_features(
                    feature_type_slug=feature_type_slug, scenario_id=scenario_id
                )
            ]
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT id, ingestion_run_id, type_slug, "
                "upper(encode(ST_AsBinary(geometry), 'hex')), attributes_json "
                "FROM feature WHERE project_id = %s AND is_current "
                "AND type_slug = %s ORDER BY created_at, id",
                (self._project_id, feature_type_slug),
            ).fetchall()
        return [
            SpatialFeature(
                id=FeatureId(r[0]),
                ingestion_run_id=IngestionRunId(r[1]),
                type_slug=r[2],
                geometry_wkb_hex=r[3],
                attributes_json=r[4] or {},
            )
            for r in rows
        ]

    def list_current_point_features(
        self, *, feature_type_slug: str, attribute_keys: tuple[str, ...] = ()
    ) -> PointFeatures:
        import numpy as np

        # A key present with a JSON null reads "null", absent reads NULL — the
        # difference a dict lookup of attributes_json sees.
        attribute_sql = "".join(
            ", CASE WHEN attributes_json ? %s "
            "THEN coalesce(attributes_json ->> %s, 'null') END"
            for _key in attribute_keys
        )
        with self._connections.connection() as conn:
            cursor = conn.cursor(binary=True)
            cursor.execute(
                "SELECT id, ingestion_run_id, ST_X(geometry), ST_Y(geometry)"
                f"{attribute_sql} FROM feature WHERE project_id = %s AND is_current "
                "AND type_slug = %s ORDER BY created_at, id",
                (
                    *(key for key in attribute_keys for _ in range(2)),
                    self._project_id,
                    feature_type_slug,
                ),
            )
            rows = cursor.fetchall()
        columns = list(zip(*rows, strict=True)) or [()] * (4 + len(attribute_keys))
        return PointFeatures(
            ids=list(columns[0]),
            ingestion_run_ids=list(columns[1]),
            x=np.array(columns[2], dtype=np.float64),
            y=np.array(columns[3], dtype=np.float64),
            attributes={
                key: list(column)
                for key, column in zip(attribute_keys, columns[4:], strict=True)
            },
        )

    def list_current_feature_attribute(
        self,
        *,
        feature_type_slug: str,
        attribute_key: str,
        scenario_id: ScenarioId | None = None,
    ) -> dict[FeatureId, float | None]:
        if scenario_id is not None:
            # The overlay adds and removes whole features, and an added cell
            # carries its attributes in the delta payload — so the resolved set
            # has to come from the overlay, which works in FeatureRow terms.
            return {
                f.id: _numeric(f.attributes_json.get(attribute_key))
                for f in self.list_current_features(
                    feature_type_slug=feature_type_slug, scenario_id=scenario_id
                )
            }
        with self._connections.connection() as conn:
            rows = conn.execute(
                f"SELECT id, {_NUMERIC_ATTR} FROM feature "
                "WHERE project_id = %s AND is_current AND type_slug = %s",
                (attribute_key, attribute_key, self._project_id, feature_type_slug),
            ).fetchall()
        return {FeatureId(r[0]): (None if r[1] is None else float(r[1])) for r in rows}

    def count_current_features_by_type(
        self, *, scenario_id: ScenarioId | None = None
    ) -> list[FeatureCountRow]:
        if scenario_id is not None:
            from collections import Counter

            counts = Counter(
                f.type_slug for f in self.list_current_features(scenario_id=scenario_id)
            )
            return [
                FeatureCountRow(type_slug=slug, count=count)
                for slug, count in sorted(counts.items())
            ]
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT type_slug, count(*) FROM feature "
                "WHERE project_id = %s AND is_current "
                "GROUP BY type_slug ORDER BY type_slug",
                (self._project_id,),
            ).fetchall()
        return [FeatureCountRow(type_slug=r[0], count=int(r[1])) for r in rows]

    # -- digests -----------------------------------------------------

    def digest_current_features(self, *, feature_type_slug: str) -> str:
        with self._connections.connection() as conn:
            generation = read_generation(
                conn, self._project_id, feature_term(feature_type_slug)
            )
            if generation is not None:
                return f"generation:{generation}"
            row = conn.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  id || ':' || ingestion_run_id, '|' ORDER BY id)), 'empty') "
                "FROM feature WHERE project_id = %s AND is_current AND type_slug = %s",
                (self._project_id, feature_type_slug),
            ).fetchone()
        assert row is not None
        return f"{row[0]}|{row[1]}"

    def digest_current_feature_attribute(
        self, *, feature_type_slug: str, attribute_key: str
    ) -> str:
        with self._connections.connection() as conn:
            generation = read_generation(
                conn, self._project_id, feature_term(feature_type_slug)
            )
            if generation is not None:
                return f"generation:{generation}"
            row = conn.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                f"  id || ':' || COALESCE(({_NUMERIC_ATTR})::text, 'null'), "
                "  '|' ORDER BY id)), 'empty') "
                "FROM feature WHERE project_id = %s AND is_current AND type_slug = %s",
                (attribute_key, attribute_key, self._project_id, feature_type_slug),
            ).fetchone()
        assert row is not None
        return f"{row[0]}|{row[1]}"

    # -- geojson -----------------------------------------------------

    def list_current_features_geojson(
        self,
        *,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        limit: int | None = None,
        include_observations: list[str] | None = None,
    ) -> list[FeatureGeoJSONRow]:
        observations = (
            self._observation_values(include_observations)
            if include_observations
            else {}
        )

        def merged(fid: FeatureId, base: dict[str, Any]) -> dict[str, Any]:
            extra = observations.get(str(fid))
            return {**base, **extra} if extra else base

        if scenario_id is not None:
            rows = self.list_current_features(
                feature_type_slug=feature_type_slug, scenario_id=scenario_id
            )
            if limit is not None:
                rows = rows[: int(limit)]
            # One statement for the page, not one per feature. The overlay
            # runs in Python and a scenario-added feature exists only after
            # it, so the geometry cannot be converted in the main query the
            # way the baseline branch below does it — but it can still be
            # converted in ONE round trip instead of len(rows).
            geometries = self._geojson_of_many([r.geometry_wkb_hex for r in rows])
            return [
                FeatureGeoJSONRow(
                    id=r.id,
                    type_slug=r.type_slug,
                    geometry=geometry,
                    name=r.name,
                    properties=merged(r.id, r.attributes_json),
                )
                for r, geometry in zip(rows, geometries, strict=True)
            ]

        # Stored CRS is EPSG:4326 for every layer except sample_point, which
        # holds the network's metric CRS — and every value carries its SRID,
        # so both the transform and the bbox intersect are the plain PostGIS
        # forms. The intersect runs in the layer's own CRS either way, so the
        # partial GiST index serves it.
        with self._connections.connection() as conn:
            src_srid = self._layer_srid(conn, feature_type_slug)
        is_4326 = src_srid == 4326
        params: list[Any] = [self._project_id, feature_type_slug]
        geom_out = "geometry" if is_4326 else "ST_Transform(geometry, 4326)"
        clauses = ["project_id = %s", "is_current", "type_slug = %s"]
        if bbox is not None:
            if is_4326:
                clauses.append(
                    "ST_Intersects(geometry, ST_MakeEnvelope(%s, %s, %s, %s, 4326))"
                )
                params.extend(float(b) for b in bbox)
            else:
                clauses.append(
                    "ST_Intersects(geometry, ST_Transform("
                    "ST_MakeEnvelope(%s, %s, %s, %s, 4326), %s))"
                )
                params.extend(float(b) for b in bbox)
                params.append(src_srid)
        sql = (
            f"SELECT id, type_slug, ST_AsGeoJSON({geom_out}) AS geom_json, name, "
            f"attributes_json FROM feature WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at, id"
        )
        if limit is not None:
            sql += " LIMIT %s"
            params.append(int(limit))
        with self._connections.connection() as conn:
            projected = conn.execute(sql, params).fetchall()
        return [
            FeatureGeoJSONRow(
                id=FeatureId(r[0]),
                type_slug=r[1],
                geometry=json.loads(r[2]),
                name=r[3],
                properties=merged(FeatureId(r[0]), r[4] or {}),
            )
            for r in projected
        ]

    # -- MVT tiles (delegated, as on the baseline) --------------------

    def read_layer_tile(self, **kwargs: Any) -> bytes | None:
        return self._tiles.read_layer_tile(**kwargs)

    def grid_pyramid_exists(self, *, pyramid_key: str) -> bool:
        return self._tiles.grid_pyramid_exists(pyramid_key=pyramid_key)

    def build_grid_pyramid(
        self, *, pyramid_key: str, scope: Collection[FeatureId] | None
    ) -> GridPyramidBuild | None:
        return self._tiles.build_grid_pyramid(pyramid_key=pyramid_key, scope=scope)

    def grid_block_rows(self, *, pyramid_key: str, z: int) -> list[GridBlock]:
        return self._tiles.grid_block_rows(pyramid_key=pyramid_key, z=z)

    def baked_indicator_slugs(self, type_slug: str) -> tuple[str, ...]:
        return self._tiles.baked_indicator_slugs(type_slug)

    def baked_result_set_ids(self, slugs: tuple[str, ...]) -> dict[str, list[str]]:
        return self._tiles.baked_result_set_ids(slugs)

    def export_layer_geoparquet(self, **kwargs: Any) -> None:
        self._tiles.export_layer_geoparquet(**kwargs)

    def export_layer_flatgeobuf(self, **kwargs: Any) -> None:
        self._tiles.export_layer_flatgeobuf(**kwargs)

    def export_layer_overviews_flatgeobuf(self, **kwargs: Any) -> None:
        self._tiles.export_layer_overviews_flatgeobuf(**kwargs)

    # -- internals ---------------------------------------------------

    def _reject_duplicate_batch_keys(self, writes: list[FeatureWrite]) -> None:
        """Two front-loaded checks the baseline also does, kept because both
        report a caller's own bad data and both are cheaper than a failed
        transaction. Duplicate ids collide on the primary key mid-batch;
        duplicate identity tuples would each find no current row and both insert
        as current, which the partial unique index now catches — but with a
        constraint name rather than the write indices."""
        provided = [w.id for w in writes if w.id is not None]
        if len(set(provided)) != len(provided):
            from collections import Counter

            dups = [k for k, v in Counter(provided).items() if v > 1]
            raise PreconditionFailedError(
                f"FeatureWrite batch has duplicate ids: {sorted(map(str, dups))}"
            )
        seen: dict[tuple[str, str, str], int] = {}
        for index, w in enumerate(writes):
            key = (str(w.feature_type_id), str(w.source_id), w.source_record_ref)
            if key in seen:
                raise PreconditionFailedError(
                    f"FeatureWrite batch has duplicate identity tuples: "
                    f"writes #{seen[key]} and #{index} share "
                    f"(feature_type_id={key[0]!r}, source_id={key[1]!r}, "
                    f"source_record_ref={key[2]!r})",
                )
            seen[key] = index

    def _current_by_identity(
        self, conn: Any, writes: list[FeatureWrite]
    ) -> dict[tuple[str, str, str], dict[str, Any]]:
        """Current rows matching this batch's identity tuples.

        Grouped by (feature_type_id, source_id) so the predicate matches
        ux_feature_current_identity, but NOT chunked: the baseline splits the ref
        list at 5000 because DuckDB's binder turned a large IN list into a scan
        that took over 40 minutes on 30k sample points. `= ANY(%s)` binds the
        whole list as one array parameter, so there is nothing to chunk.
        """
        from collections import defaultdict

        groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for w in writes:
            groups[(str(w.feature_type_id), str(w.source_id))].append(
                w.source_record_ref
            )
        found: dict[tuple[str, str, str], dict[str, Any]] = {}
        with dict_cursor(conn) as cur:
            for (ftype, source), refs in groups.items():
                cur.execute(
                    "SELECT feature_type_id, source_id, source_record_ref, id, "
                    f"type_slug, name, attributes_json, {_GEOM_OUT} FROM feature "
                    "WHERE project_id = %s AND is_current AND feature_type_id = %s "
                    "AND source_id = %s AND source_record_ref = ANY(%s)",
                    (self._project_id, ftype, source, list(set(refs))),
                )
                for row in cur.fetchall():
                    key = (
                        str(row["feature_type_id"]),
                        str(row["source_id"]),
                        row["source_record_ref"],
                    )
                    found[key] = row
        return found

    def _taken_ids(self, conn: Any, writes: list[FeatureWrite]) -> set[str]:
        """Ids a row already owns, current OR retired.

        A retired row keeps its id forever, so a caller-supplied deterministic id
        is only usable while nothing holds it. Reissuing one would put two rows
        under a single id — which the primary key now refuses outright, where the
        baseline could only detect it downstream as "N referenced feature id(s)
        are not current".
        """
        provided = [w.id for w in writes if w.id is not None]
        if not provided:
            return set()
        rows = conn.execute(
            "SELECT id FROM feature WHERE project_id = %s AND id = ANY(%s)",
            (self._project_id, provided),
        ).fetchall()
        return {str(r[0]) for r in rows}

    def _retire(self, conn: Any, identities: list[tuple[str, str, str]]) -> None:
        from collections import defaultdict

        groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for ftype, source, ref in identities:
            groups[(ftype, source)].append(ref)
        for (ftype, source), refs in groups.items():
            conn.execute(
                "UPDATE feature SET valid_to = now(), is_current = false "
                "WHERE project_id = %s AND is_current AND feature_type_id = %s "
                "AND source_id = %s AND source_record_ref = ANY(%s)",
                (self._project_id, ftype, source, refs),
            )

    def _retire_orphans(
        self, conn: Any, writes: list[FeatureWrite]
    ) -> tuple[set[str], list[str]]:
        """Retire current rows this batch's ingestion run has superseded.

        The rule is the baseline's, unchanged, and it is subtle enough to restate:
        retire a current row only when it is BOTH absent from this batch's refs
        AND from a DIFFERENT ingestion run. That clears the orphans of a CHANGED
        re-apply — a new run emitting new ids, e.g. RasterGridLoader after the AOI
        moves — without falsely retiring siblings written in the SAME run (a
        chunked write is a partial set) or branch-1 unchanged features whose ref
        reappears.

        The baseline registers two Arrow tables and writes NOT IN against them,
        to sidestep its binder. `<> ALL(%s)` says the same thing with two array
        parameters and no temporary relations.
        """
        from collections import defaultdict

        refs: dict[tuple[str, str], set[str]] = defaultdict(set)
        runs: dict[tuple[str, str], set[str]] = defaultdict(set)
        slugs: dict[tuple[str, str], set[str]] = defaultdict(set)
        for w in writes:
            key = (str(w.feature_type_id), str(w.source_id))
            refs[key].add(w.source_record_ref)
            runs[key].add(str(w.ingestion_run_id))
            slugs[key].add(w.type_slug)

        mutated: set[str] = set()
        retired: list[str] = []
        for key, keep_refs in refs.items():
            ftype, source = key
            ids = [
                str(row[0])
                for row in conn.execute(
                    "UPDATE feature SET valid_to = now(), is_current = false "
                    "WHERE project_id = %s AND is_current AND feature_type_id = %s "
                    "AND source_id = %s AND source_record_ref <> ALL(%s) "
                    "AND ingestion_run_id <> ALL(%s) RETURNING id",
                    (
                        self._project_id,
                        ftype,
                        source,
                        list(keep_refs),
                        list(runs[key]),
                    ),
                ).fetchall()
            ]
            if ids:
                mutated.update(slugs[key])
                retired.extend(ids)
        return mutated, retired

    def _insert(self, conn: Any, inserts: list[tuple[str, FeatureWrite]]) -> None:
        """One statement for the whole batch, over unnested arrays.

        The Postgres counterpart to the baseline's Arrow registration, and for the
        same reason: both ship the batch columnar in one shot rather than binding
        a row at a time. `ST_GeomFromWKB(decode(...))` is applied in the SELECT,
        which is exactly why a plain multi-row VALUES list is not enough — the
        geometry needs a function per row.
        """
        # Each value is stamped with its layer's true SRID at the door (the
        # migration CHECK refuses SRID 0), resolved once per distinct slug —
        # on the transaction's own connection.
        srid_of = {
            slug: self._layer_srid(conn, slug)
            for slug in {w.type_slug for _, w in inserts}
        }
        conn.execute(
            "INSERT INTO feature (id, project_id, feature_type_id, type_slug, "
            "source_id, ingestion_run_id, geometry, name, source_record_ref, "
            "attributes_json, valid_from, valid_to, is_current, created_at) "
            "SELECT u.id, %s, u.feature_type_id, u.type_slug, u.source_id, "
            "u.ingestion_run_id, "
            "ST_SetSRID(ST_GeomFromWKB(decode(u.geometry_hex, 'hex')), u.srid), "
            "u.name, u.source_record_ref, u.attributes_json, u.valid_from, "
            "NULL, true, now() "
            "FROM unnest(%s::uuid[], %s::uuid[], %s::text[], %s::uuid[], "
            "%s::uuid[], %s::text[], %s::int[], %s::text[], %s::text[], "
            "%s::jsonb[], %s::timestamptz[]) AS u(id, feature_type_id, "
            "type_slug, source_id, ingestion_run_id, geometry_hex, srid, name, "
            "source_record_ref, attributes_json, valid_from)",
            (
                self._project_id,
                [i for i, _ in inserts],
                [str(w.feature_type_id) for _, w in inserts],
                [w.type_slug for _, w in inserts],
                [str(w.source_id) for _, w in inserts],
                [str(w.ingestion_run_id) for _, w in inserts],
                [w.geometry_wkb_hex for _, w in inserts],
                [srid_of[w.type_slug] for _, w in inserts],
                [w.name for _, w in inserts],
                [w.source_record_ref for _, w in inserts],
                [Jsonb(w.attributes_json or {}) for _, w in inserts],
                [w.valid_from for _, w in inserts],
            ),
        )

    def _observation_values(
        self, attribute_keys: list[str]
    ) -> dict[str, dict[str, float]]:
        """`{feature_id: {attribute_key: value}}` for current numeric
        observations of the given keys — one query, merged into geojson
        properties to drive choropleth layers."""
        if not attribute_keys:
            return {}
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT feature_id, attribute_key, value_numeric FROM observation "
                "WHERE project_id = %s AND is_current AND quality_flag <> 'null' "
                "AND value_numeric IS NOT NULL AND attribute_key = ANY(%s)",
                (self._project_id, list(attribute_keys)),
            ).fetchall()
        out: dict[str, dict[str, float]] = {}
        for fid, key, value in rows:
            out.setdefault(str(fid), {})[key] = float(value)
        return out

    def _layer_crs(self, conn: Any, type_slug: str) -> str:
        """The CRS this layer's geometry is stored in.

        `sample_point` is the documented exception to canonical 4326: the points
        are generated by walking the projected network and are consumed by the
        accessibility indicators in that same metric space. Read from the network
        sentinel, exactly as `storage/duckdb/_layer_crs.py` does.

        Takes the caller's connection rather than borrowing one: `_insert`
        reaches here while already holding a pooled connection inside a write
        transaction, and a second checkout there deadlocks a `max_size=1` pool
        (and reads a different snapshot besides).
        """
        if type_slug != "sample_point":
            return "EPSG:4326"
        row = conn.execute(
            "SELECT attributes_json FROM feature WHERE project_id = %s "
            "AND is_current AND type_slug = 'network' LIMIT 1",
            (self._project_id,),
        ).fetchone()
        if row is None or not row[0]:
            return "EPSG:4326"
        crs = (row[0] or {}).get("target_crs")
        return str(crs) if crs else "EPSG:4326"

    def _layer_srid(self, conn: Any, type_slug: str) -> int:
        from ghsci_server.storage_postgres.tile import _srid

        return _srid(self._layer_crs(conn, type_slug))

    def _geojson_of_many(self, wkb_hexes: list[str]) -> list[dict[str, Any]]:
        """Convert a page of WKB hex geometries in one statement.

        `WITH ORDINALITY` is what makes this a drop-in for the per-row loop it
        replaces: `unnest` alone does not promise input order, so pairing the
        results back to their features by position would be relying on an
        implementation detail. Ordering by the ordinality column makes the
        correspondence explicit, and the caller's `zip(..., strict=True)`
        fails loudly rather than silently misaligning if it ever stops holding.
        """
        if not wkb_hexes:
            return []
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT ST_AsGeoJSON(ST_GeomFromWKB(decode(h, 'hex'))) "
                "FROM unnest(%s::text[]) WITH ORDINALITY AS t(h, ord) "
                "ORDER BY ord",
                (wkb_hexes,),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]


def _unchanged(prior: dict[str, Any], write: FeatureWrite) -> bool:
    return (
        prior["type_slug"] == write.type_slug
        and prior["name"] == write.name
        and (prior["attributes_json"] or {}) == (write.attributes_json or {})
        and (prior["geometry_hex"] or "").upper() == write.geometry_wkb_hex.upper()
    )


def _numeric(value: Any) -> float | None:
    """A JSON value as a float, or None. Booleans are rejected: `float(True)` is
    1.0, which would silently make a flag look like full coverage."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


__all__ = ["PostgresFeatureRepository"]
