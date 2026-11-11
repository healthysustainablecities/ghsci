"""MVT vector-tile reads for curated feature layers, PostGIS edition.

The same tiling the baseline does in DuckDB-spatial — ``ST_TileEnvelope`` /
``ST_AsMVTGeom`` / ``ST_AsMVT`` all exist in PostGIS, with two dialect
differences worth naming:

* ``ST_AsMVT`` is an AGGREGATE over a row set here, not a scalar over a
  struct, so the query shape is a subquery feeding ``ST_AsMVT(src.*, ...)``.
* Every stored geometry carries its true SRID (stamped by the write path;
  the migration CHECK refuses SRID 0), so transforms are the plain
  ``ST_Transform(geometry, 3857)`` and the intersect envelope is transformed
  into the layer's own CRS — the same SQL a pg_tileserv or Martin function
  layer runs. The envelope takes ``margin => buffer/extent``, the pg_tileserv
  convention, so features entering only the buffer ring still render.

Network tiles are the genuinely different path: edges live in the sentinel's
on-disk GeoParquet, which Postgres cannot read. The tiling for that artifact
is DuckDB's, shared as ``network_tile_from_parquet`` — this reader resolves
the sentinel from Postgres, then runs the same function over a lazily opened
scratch DuckDB connection. One tiling implementation, not two dialects.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pyarrow as pa
from psycopg import sql
from pyogrio.raw import write_arrow

from ghsci.spatial.geoparquet import GEOMETRY_COLUMN, layer_file_metadata
from ghsci.storage.errors import NotFoundError, TileReadTimeout
from ghsci.storage.ids import FeatureId, ProjectId, ScenarioId
from ghsci.storage.interfaces.feature import (
    BlockRule,
    GridBlock,
    GridPyramidBuild,
    TileIndicator,
    block_rule,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._layer_crs import crs_srid as _srid
from ghsci_server.storage_postgres._layer_crs import layer_geometry_crs
from ghsci_server.storage_postgres._parquet_stream import FETCH_BATCH
from ghsci_server.storage_postgres._partitions import analyze_project_partition

# ONE scratch DuckDB connection per process, shared by every tile reader.
# `open_project_backend` builds a fresh reader per call and the close() chain
# is a no-op by design, so a per-reader connection leaked one in-memory
# DuckDB (spatial extension loaded) per network-tile request until GC.
# Process-lifetime and never closed — the same lifetime class as the DuckDB
# edition's process-global spatial state.
# ponytail: one connection behind one lock; per-thread connections if
# concurrent network-tile reads ever measure as a bottleneck.
_SCRATCH_DUCK: Any = None
_SCRATCH_DUCK_LOCK = threading.Lock()


def _scratch_duckdb() -> Any:
    # Callers hold _SCRATCH_DUCK_LOCK for the whole query, which also
    # serialises this lazy init; the assertion trips a future caller that
    # forgets (the lock is not reentrant, so taking it here would deadlock
    # the current callers instead).
    assert _SCRATCH_DUCK_LOCK.locked(), "call under _SCRATCH_DUCK_LOCK"
    global _SCRATCH_DUCK
    if _SCRATCH_DUCK is None:
        from ghsci.storage.duckdb.tile import scratch_spatial_connection

        _SCRATCH_DUCK = scratch_spatial_connection()
    return _SCRATCH_DUCK


# Same identifier guard as the baseline: observation attribute_keys are trusted
# registry constants, but they are interpolated as column aliases. ``\Z``, not
# ``$``: ``$`` also matches before a trailing newline.
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*\Z")


def _record_batches(cur: Any, schema: pa.Schema) -> Iterator[pa.RecordBatch]:
    """An executed server-side cursor's rows, one fetch per ``RecordBatch``,
    so a layer export reads Postgres a batch at a time."""
    while batch := cur.fetchmany(FETCH_BATCH):
        yield pa.record_batch(
            [
                pa.array([row[index] for row in batch], type=field.type)
                for index, field in enumerate(schema)
            ],
            schema=schema,
        )


class PostgresTileReader:
    """Vector-tile reads over ``feature`` (+ the network sentinel's on-disk
    GeoParquet via a scratch DuckDB connection)."""

    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    # -- curated layers ----------------------------------------------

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
        if type_slug == "network":
            return self._network_layer_tile(
                z=z,
                x=x,
                y=y,
                extent=extent,
                buffer=buffer,
                simplify_tolerance_m=simplify_tolerance_m,
            )

        obs_join = ""
        obs_field = ""
        obs_agg = ""
        member_obs = ""
        obs_params: list[Any] = []
        if include_observation is not None:
            if not _IDENT_RE.match(include_observation):
                raise ValueError(
                    f"invalid observation attribute: {include_observation!r}"
                )
            obs_join = (
                " LEFT JOIN observation o "
                "ON o.project_id = f.project_id AND o.feature_id = f.id "
                "AND o.is_current AND o.quality_flag != 'null' "
                "AND o.attribute_key = %s"
            )
            obs_field = f", o.value_numeric AS {include_observation}"
            member_obs = ", o.value_numeric AS obs_value"
            obs_agg = f", avg(obs_value) AS {include_observation}"
            obs_params = [include_observation]

        from ghsci.spatial.pmtiles import (
            MAX_DYNAMIC_TILE_FEATURES,
            PYRAMID_LAYERS,
            PYRAMID_NATIVE_Z,
            pyramid_block_m,
        )

        src_srid = _srid(self._layer_crs(type_slug))
        aggregate = type_slug in PYRAMID_LAYERS and z < PYRAMID_NATIVE_Z

        # The intersect runs in the stored geometry's own CRS, so the GiST
        # index drives it; the envelope is transformed INTO that CRS. Its
        # `margin` widens the intersect by the tile's buffer fraction — the
        # pg_tileserv convention — so a feature entering only the buffer ring
        # still renders instead of popping at the tile edge.
        envelope_own_crs = "ST_Transform(ST_TileEnvelope(%s, %s, %s, margin => %s), %s)"
        margin = float(buffer) / float(extent)

        # A stored pyramid holds the blocks themselves, population included:
        # select the ones the tile touches, by their own geometry. Never by a
        # key range from the tile bounds — a custom cell up to 1 km wide can
        # reach past the block its centroid names.
        from_pyramid = (
            aggregate
            and pyramid_key is not None
            and type_slug == "grid_cell"
            and include_observation in (None, "population_total")
        )
        # An indicator's overview aggregate joins every member of the tile's
        # blocks to its value: a hash join over the result set's index range,
        # never a probe per member (measured 2.2 s per whole-city tile on Rome).
        pin_hash_join = False
        params: list[Any]
        if indicator is not None:
            if pyramid_key is None or type_slug != "grid_cell":
                raise ValueError(
                    "an indicator tile reads a grid layer's stored pyramid"
                )
            # The baseline's guard, here too: `sql.Identifier` quotes the slug
            # for the server, but a `%` in it would still read as a placeholder.
            if not _IDENT_RE.match(indicator.slug):
                raise ValueError(f"invalid indicator slug: {indicator.slug!r}")
            src, params = self._indicator_tile_src(
                indicator=indicator,
                pyramid_key=pyramid_key,
                z=z,
                x=x,
                y=y,
                extent=extent,
                buffer=buffer,
                margin=margin,
                with_population=include_observation is not None,
                aggregate=aggregate,
                src_srid=src_srid,
            )
            pin_hash_join = aggregate
            from_pyramid = True  # no dissolve: the blocks are stored
        elif from_pyramid:
            src = (
                "SELECT ST_AsMVTGeom(b.geometry, ST_TileEnvelope(%s, %s, %s),"
                "       %s, %s, true) AS geom, b.id AS id, b.name AS name"
                + (
                    ", b.population_total AS population_total"
                    if include_observation is not None
                    else ""
                )
                + " FROM grid_block b"
                " WHERE b.project_id = %s AND b.pyramid_key = %s AND b.z = %s"
                "   AND b.geometry && ST_TileEnvelope(%s, %s, %s, margin => %s)"
                " ORDER BY hashtextextended(b.id, 0) LIMIT %s"
            )
            params = [
                z,
                x,
                y,
                extent,
                buffer,
                self._project_id,
                pyramid_key,
                z,
                z,
                x,
                y,
                margin,
                MAX_DYNAMIC_TILE_FEATURES,
            ]
        elif not aggregate:
            src = (
                "SELECT ST_AsMVTGeom("
                "         ST_Transform(f.geometry, 3857),"
                "          ST_TileEnvelope(%s, %s, %s), %s, %s, true) AS geom,"
                "       f.id::text AS id, f.name AS name"
                + obs_field
                + " FROM feature f"
                + obs_join
                + " WHERE f.project_id = %s AND f.is_current AND f.type_slug = %s"
                f"  AND f.geometry && {envelope_own_crs}"
                # Deterministic, spatially unbiased sampling, as on the
                # baseline: a hash of the id samples the tile evenly.
                "  ORDER BY hashtextextended(f.id::text, 0) LIMIT %s"
            )
            params = [
                z,
                x,
                y,
                extent,
                buffer,
                *obs_params,
                self._project_id,
                type_slug,
                z,
                x,
                y,
                margin,
                src_srid,
                MAX_DYNAMIC_TILE_FEATURES,
            ]
        else:
            block = pyramid_block_m(z)
            # Same representation the archive builds: dissolve the block's
            # geometry, keep one member's REAL id so hover still resolves, and
            # average the observation so it stays on the per-feature scale the
            # manifest's percentiles came from.
            # ST_CoverageUnion first, ST_Union as the fallback: pyramid
            # layers are grids, and a grid is a polygonal coverage
            # (edge-matched, non-overlapping) — the precondition the coverage
            # algorithm trades for its speed. Measured on a 200k-cell block
            # pass: 1.88 s -> 0.40 s for byte-identical tile output. The
            # precondition is usual, not guaranteed (the layer-transport
            # contract seeds two coincident cells on purpose), and PostGIS
            # raises a TopologyException on overlap rather than degrading, so
            # the read retries once with plain ST_Union — same dissolve,
            # GEOS-overlay price. ST_Collect was tried and rejected:
            # edge-adjacent members make an OGC-invalid MultiPolygon that
            # ST_AsMVTGeom nulls at low zooms (empty tile), and its
            # undissolved edges made surviving tiles 63% larger.
            # ST_CoverageUnion needs PostGIS >= 3.4.
            src = (
                "WITH member AS ("
                "  SELECT f.id::text AS id, f.name AS name"
                + member_obs
                + ",       f.geometry AS geometry,"
                "        ST_Centroid(ST_Transform(f.geometry, 3857)) AS ctr"
                "  FROM feature f"
                + obs_join
                + "  WHERE f.project_id = %s AND f.is_current AND f.type_slug = %s"
                f"   AND f.geometry && {envelope_own_crs}"
                "), block AS ("
                "  SELECT min(id) AS id, min(name) AS name"
                + obs_agg
                # ST_SetSRID around the dissolve because ST_CoverageUnion
                # RETURNS SRID 0 where ST_Union preserves the input's — found
                # in production serving, not review: the layer-transport
                # contract seeds coincident cells, which always trip the
                # overlap fallback, so the fast path's output had never met
                # the ST_Transform that follows it. The fallback's ST_Union
                # keeps its SRID and the wrapper is then a no-op, so one
                # expression serves both.
                + ",       ST_SetSRID({dissolve}(geometry), "
                + str(int(src_srid))
                + ") AS geometry"
                "  FROM member"
                f"  GROUP BY floor(ST_X(ctr) / {block!r}),"
                f"           floor(ST_Y(ctr) / {block!r})"
                # Deterministic, spatially unbiased truncation, mirroring the
                # high-zoom branch: without an ORDER BY the LIMIT keeps
                # whichever blocks the plan produced first — an arbitrary and
                # plan-dependent subset when a dense tile overflows the cap.
                "  ORDER BY hashtextextended(min(id), 0)"
                "  LIMIT %s"
                ") "
                "SELECT ST_AsMVTGeom("
                "          ST_Transform(geometry, 3857),"
                "          ST_TileEnvelope(%s, %s, %s), %s, %s, true) AS geom,"
                "       id, name"
                + (f", {include_observation}" if include_observation else "")
                + " FROM block"
            )
            params = [
                *obs_params,
                self._project_id,
                type_slug,
                z,
                x,
                y,
                margin,
                src_srid,
                MAX_DYNAMIC_TILE_FEATURES,
                z,
                x,
                y,
                extent,
                buffer,
            ]

        params.extend([type_slug, extent])
        dissolving = aggregate and not from_pyramid
        dissolves = ("ST_CoverageUnion", "ST_Union") if dissolving else (None,)
        timeout_ms = self._connections.tile_statement_timeout_ms
        row = None
        for dissolve in dissolves:
            selected = src.format(dissolve=dissolve) if dissolving else src
            sql = (
                f"WITH src AS ({selected}) "
                "SELECT ST_AsMVT(src.*, %s, %s, 'geom') AS tile, COUNT(*) AS nfeat "
                "FROM src WHERE geom IS NOT NULL"
            )
            try:
                with self._connections.connection() as conn, conn.transaction():
                    if timeout_ms:
                        # Transaction-local: reverts at commit or rollback, so
                        # the pooled session keeps its own setting. The route is
                        # the only caller and never runs inside a unit of work,
                        # where the setting would last to the outer commit. A
                        # utility SET cannot take a bind parameter; set_config can.
                        conn.execute(
                            "SELECT set_config('statement_timeout', %s, true)",
                            (str(timeout_ms),),
                        )
                    if pin_hash_join:
                        conn.execute(
                            "SELECT set_config('enable_nestloop', 'off', true)"
                        )
                    # An indicator tile is planned per read: measured, Postgres
                    # turned its prepared form generic after a handful of tiles
                    # (pg_prepared_statements.generic_plans), blind to the
                    # envelope that decides how many members a tile joins.
                    row = conn.execute(
                        sql, params, prepare=False if indicator is not None else None
                    ).fetchone()
                break
            except psycopg.errors.QueryCanceled as error:
                if "statement timeout" not in str(error):
                    raise
                raise TileReadTimeout(
                    f"tile {type_slug}/{z}/{x}/{y} exceeded {timeout_ms} ms",
                    context={"type_slug": type_slug, "z": z, "x": x, "y": y},
                ) from error
            except psycopg.errors.InternalError_ as error:
                if dissolve == "ST_CoverageUnion" and "CoverageUnion" in str(error):
                    continue  # overlapping members — retry with the fallback
                raise
        if row is None or not row[1]:
            return None
        blob = row[0]
        return bytes(blob) if blob is not None else None

    def _indicator_tile_src(
        self,
        *,
        indicator: TileIndicator,
        pyramid_key: str,
        z: int,
        x: int,
        y: int,
        extent: int,
        buffer: int,
        margin: float,
        with_population: bool,
        aggregate: bool,
        src_srid: int,
    ) -> tuple[str, list[Any]]:
        """The SELECT of an indicator tile and its parameters, in text order.

        Values follow the bake (``_projection`` and ``_overview_sql``): only
        ``ok`` values of cells inside the reporting scope count, a native cell
        carries its own, a block the sum over count of its members — or, for a
        weighted slug, the population-weighted mean, plain when the weight is
        zero, and for a count its largest member. Population comes from the
        pyramid, keyed to the same grid."""
        from ghsci.spatial.pmtiles import MAX_DYNAMIC_TILE_FEATURES, PYRAMID_NATIVE_Z

        # The slug names the attribute, as on the baked archive; quoted as an
        # identifier, never interpolated as text.
        value_col = sql.Identifier(indicator.slug).as_string()
        if not aggregate:
            return (
                "SELECT ST_AsMVTGeom(ST_Transform(f.geometry, 3857),"
                "       ST_TileEnvelope(%s, %s, %s), %s, %s, true) AS geom,"
                "       f.id::text AS id, f.name AS name"
                + (", c.population AS population_total" if with_population else "")
                # Scope decides whether the value shows, not whether the join
                # matches: an equality-only join is one both engines hash.
                + f", CASE WHEN c.in_scope THEN r.value_numeric END AS {value_col}"
                " FROM feature f"
                " JOIN grid_cell_block c ON c.project_id = f.project_id"
                "  AND c.pyramid_key = %s AND c.feature_id = f.id"
                " LEFT JOIN indicator_result r"
                "  ON r.project_id = %s AND r.result_set_id = %s"
                "  AND r.feature_id = f.id AND r.status = 'ok'"
                " WHERE f.project_id = %s AND f.is_current AND f.type_slug = 'grid_cell'"
                "  AND f.geometry && ST_Transform(ST_TileEnvelope(%s, %s, %s,"
                "      margin => %s), %s)"
                " ORDER BY hashtextextended(f.id::text, 0) LIMIT %s",
                [
                    z,
                    x,
                    y,
                    extent,
                    buffer,
                    pyramid_key,
                    self._project_id,
                    indicator.result_set_id,
                    self._project_id,
                    z,
                    x,
                    y,
                    margin,
                    src_srid,
                    MAX_DYNAMIC_TILE_FEATURES,
                ],
            )
        # A member's finest key over a power of two is its block's key at this
        # zoom: floor of a float division, which integer division is not for
        # the negative keys west and south of (0, 0).
        divisor = 1 << (PYRAMID_NATIVE_Z - 1 - z)
        mean = "sum(r.value_numeric) / nullif(count(r.value_numeric), 0)"
        if indicator.block == "peak":
            value = "max(r.value_numeric)"
        elif indicator.block == "weighted":
            weight = "sum(coalesce(c.population, 0)) FILTER (WHERE r.value_numeric IS NOT NULL)"
            weighted = (
                "sum(r.value_numeric * coalesce(c.population, 0))"
                " FILTER (WHERE r.value_numeric IS NOT NULL)"
            )
            value = f"CASE WHEN {weight} > 0 THEN {weighted} / {weight} ELSE {mean} END"
        else:
            value = mean
        return (
            "WITH blocks AS ("
            "  SELECT b.kx, b.ky, b.id, b.name, b.population_total, b.geometry"
            "  FROM grid_block b"
            "  WHERE b.project_id = %s AND b.pyramid_key = %s AND b.z = %s"
            "    AND b.geometry && ST_TileEnvelope(%s, %s, %s, margin => %s)"
            "  ORDER BY hashtextextended(b.id, 0) LIMIT %s"
            "), vals AS ("
            "  SELECT floor(c.kx / %s::float8)::bigint AS kx,"
            "         floor(c.ky / %s::float8)::bigint AS ky, " + value + " AS v"
            "  FROM grid_cell_block c"
            "  JOIN indicator_result r ON r.project_id = c.project_id"
            "   AND r.result_set_id = %s AND r.feature_id = c.feature_id"
            "   AND r.status = 'ok'"
            "  WHERE c.project_id = %s AND c.pyramid_key = %s AND c.in_scope"
            # The members of the selected blocks, by the key ranges those
            # blocks imply: exact, and the index on (kx, ky) serves it.
            "    AND c.kx BETWEEN (SELECT min(kx) FROM blocks) * %s"
            "                 AND ((SELECT max(kx) FROM blocks) + 1) * %s - 1"
            "    AND c.ky BETWEEN (SELECT min(ky) FROM blocks) * %s"
            "                 AND ((SELECT max(ky) FROM blocks) + 1) * %s - 1"
            "  GROUP BY 1, 2"
            ") "
            "SELECT ST_AsMVTGeom(b.geometry, ST_TileEnvelope(%s, %s, %s), %s, %s, true)"
            "       AS geom, b.id AS id, b.name AS name"
            + (", b.population_total AS population_total" if with_population else "")
            + f", v.v AS {value_col}"
            " FROM blocks b LEFT JOIN vals v ON v.kx = b.kx AND v.ky = b.ky",
            [
                self._project_id,
                pyramid_key,
                z,
                z,
                x,
                y,
                margin,
                MAX_DYNAMIC_TILE_FEATURES,
                divisor,
                divisor,
                indicator.result_set_id,
                self._project_id,
                pyramid_key,
                divisor,
                divisor,
                divisor,
                divisor,
                z,
                x,
                y,
                extent,
                buffer,
            ],
        )

    # -- grid block pyramid -------------------------------------------

    def grid_pyramid_exists(self, *, pyramid_key: str) -> bool:
        with self._connections.connection() as conn:
            row = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM grid_cell_block "
                "WHERE project_id = %s AND pyramid_key = %s)",
                (self._project_id, pyramid_key),
            ).fetchone()
        return bool(row and row[0])

    def build_grid_pyramid(
        self, *, pyramid_key: str, scope: Collection[FeatureId] | None
    ) -> GridPyramidBuild | None:
        from ghsci.spatial.pmtiles import PYRAMID_NATIVE_Z, pyramid_block_m

        with self._connections.unit_of_work(), self._connections.connection() as conn:
            # Two publishers can run the same build (two API processes have
            # dispatched one run twice before): one stores, the other finds it.
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"grid_pyramid:{self._project_id}",),
            )
            row = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM grid_cell_block "
                "WHERE project_id = %s AND pyramid_key = %s)",
                (self._project_id, pyramid_key),
            ).fetchone()
            if row and row[0]:
                return None
            cells = self._insert_grid_cell_blocks(
                conn, pyramid_key, pyramid_block_m(PYRAMID_NATIVE_Z - 1), scope
            )
            blocks = self._insert_grid_blocks(conn, pyramid_key, PYRAMID_NATIVE_Z)
            for table in ("grid_cell_block", "grid_block"):
                conn.execute(
                    sql.SQL(
                        "DELETE FROM {} WHERE project_id = %s AND pyramid_key <> %s"
                    ).format(sql.Identifier(table)),
                    (self._project_id, pyramid_key),
                )
                analyze_project_partition(conn, self._project_id, table)
        return GridPyramidBuild(cells=cells, blocks=blocks)

    def _insert_grid_cell_blocks(
        self,
        conn: Any,
        pyramid_key: str,
        finest_block_m: float,
        scope: Collection[FeatureId] | None,
    ) -> int:
        """Each current grid cell keyed to its finest block, with population and
        scope. The centroid and key are the bake's own expressions
        (``_overview_sql``), so a cell lands in the block the bake puts it in."""
        scope_join = (
            " LEFT JOIN unnest(%s::uuid[]) AS s(id) ON s.id = f.id"
            if scope is not None
            else ""
        )
        cursor = conn.execute(
            "INSERT INTO grid_cell_block (project_id, pyramid_key, feature_id, "
            "kx, ky, population, in_scope) "
            "SELECT f.project_id, %s, f.id, "
            "       floor(ST_X(c.ctr) / %s)::bigint, floor(ST_Y(c.ctr) / %s)::bigint,"
            "       o.value_numeric, "
            + ("s.id IS NOT NULL" if scope is not None else "TRUE")
            + " FROM feature f"
            " CROSS JOIN LATERAL ("
            "   SELECT ST_Centroid(ST_Transform(f.geometry, 3857)) AS ctr) c"
            " LEFT JOIN observation o ON o.project_id = f.project_id"
            "   AND o.feature_id = f.id AND o.is_current"
            "   AND o.quality_flag != 'null' AND o.attribute_key = 'population_total'"
            + scope_join
            + " WHERE f.project_id = %s AND f.is_current AND f.type_slug = 'grid_cell'",
            (
                pyramid_key,
                finest_block_m,
                finest_block_m,
                *(([list(scope)]) if scope is not None else []),
                self._project_id,
            ),
        )
        return int(cursor.rowcount)

    def _insert_grid_blocks(self, conn: Any, pyramid_key: str, levels: int) -> int:
        """Every overview block, finest level first, each coarser level built
        from the one below as ``_overview_sql`` builds the bake's: keys halve
        exactly (``floor(k / 2.0)``, never integer division, which truncates
        negative keys toward zero), population carries sums and counts, and the
        geometry is the union of the finer blocks' unions, stored in 3857."""
        finest_z = levels - 1
        ctes = [
            "member AS (SELECT c.kx, c.ky, f.id::text AS id, f.name AS name,"
            " c.population, ST_Transform(f.geometry, 3857) AS geom"
            " FROM grid_cell_block c JOIN feature f"
            " ON f.project_id = c.project_id AND f.id = c.feature_id"
            " WHERE c.project_id = %(p)s AND c.pyramid_key = %(key)s)",
            "lvl0 AS (SELECT kx, ky, min(id) AS id, min(name) AS name,"
            " sum(population) AS pop_s, count(population) AS pop_n,"
            " {dissolve}(geom) AS geom FROM member GROUP BY kx, ky)",
        ]
        for i in range(1, levels):
            ctes.append(
                f"lvl{i} AS (SELECT floor(kx / 2.0)::bigint AS kx,"
                " floor(ky / 2.0)::bigint AS ky, min(id) AS id, min(name) AS name,"
                " sum(pop_s) AS pop_s, sum(pop_n)::bigint AS pop_n,"
                f" {{dissolve}}(geom) AS geom FROM lvl{i - 1} GROUP BY 1, 2)"
            )
        selects = " UNION ALL ".join(
            f"SELECT {finest_z - i}, kx, ky, id, name, pop_s / nullif(pop_n, 0),"
            f" ST_SetSRID(geom, 3857) FROM lvl{i}"
            for i in range(levels)
        )
        statement = (
            "INSERT INTO grid_block (project_id, pyramid_key, z, kx, ky, id, name,"
            " population_total, geometry) "
            "SELECT %(p)s, %(key)s, * FROM ("
            "WITH " + ", ".join(ctes) + " " + selects + ") AS levels"
        )
        params = {"p": self._project_id, "key": pyramid_key}
        # ST_CoverageUnion first, ST_Union as the fallback: the reasons and the
        # measurement are at the dynamic tile's dissolve above. A savepoint keeps
        # the failed attempt from aborting the build's transaction.
        for dissolve in ("ST_CoverageUnion", "ST_Union"):
            try:
                with conn.transaction():
                    cursor = conn.execute(
                        statement.replace("{dissolve}", dissolve), params
                    )
                return int(cursor.rowcount)
            except psycopg.errors.InternalError_ as error:
                if dissolve == "ST_CoverageUnion" and "CoverageUnion" in str(error):
                    continue
                raise
        raise AssertionError("unreachable: ST_Union has no fallback")

    def grid_block_rows(self, *, pyramid_key: str, z: int) -> list[GridBlock]:
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT z, kx, ky, id, name, population_total FROM grid_block "
                "WHERE project_id = %s AND pyramid_key = %s AND z = %s "
                "ORDER BY kx, ky",
                (self._project_id, pyramid_key, z),
            ).fetchall()
        return [
            GridBlock(int(r[0]), int(r[1]), int(r[2]), r[3], r[4], r[5]) for r in rows
        ]

    def baked_result_set_ids(self, slugs: tuple[str, ...]) -> dict[str, list[str]]:
        """Current succeeded baseline result_set ids per baked slug — the bake
        key. Sorted rows; any supersession changes the mapping."""
        if not slugs:
            return {}
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT indicator_slug, id::text "
                "FROM indicator_result_set_v "
                "WHERE project_id = %s AND scenario_id IS NULL "
                "AND indicator_slug = ANY(%s) ORDER BY 1, 2",
                (self._project_id, list(slugs)),
            ).fetchall()
        out: dict[str, list[str]] = {}
        for slug, set_id in rows:
            out.setdefault(str(slug), []).append(str(set_id))
        return out

    def baked_indicator_slugs(self, type_slug: str) -> tuple[str, ...]:
        # A slug qualifies when one of its published baseline sets holds an
        # `ok`, non-null value on a current feature of this type, which is
        # what `indicator_result_current_v` joined to `feature` asks. That
        # DISTINCT read every result row of the project (1.89M on London,
        # 7.9 s). This asks each published set for its FIRST such row instead
        # (60 ms). OFFSET 0 keeps the set's own rows driving the probe: left
        # to itself the planner walked all 196k grid cells once per set.
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT s.indicator_slug FROM indicator_result_set_v s "
                "CROSS JOIN LATERAL ("
                "  SELECT 1 FROM ("
                "    SELECT r.feature_id FROM indicator_result r"
                "    WHERE r.project_id = s.project_id AND r.result_set_id = s.id"
                "    AND r.status = 'ok' AND r.value_numeric IS NOT NULL OFFSET 0"
                "  ) r JOIN feature f ON f.project_id = s.project_id"
                "  AND f.id = r.feature_id"
                "  WHERE f.is_current AND f.type_slug = %s LIMIT 1"
                ") hit "
                "WHERE s.project_id = %s AND s.scenario_id IS NULL "
                "GROUP BY 1 ORDER BY 1",
                (type_slug, self._project_id),
            ).fetchall()
        slugs = [str(r[0]) for r in rows if _IDENT_RE.match(str(r[0]))]
        return tuple(slugs)

    # -- FlatGeobuf export --------------------------------------------

    def export_layer_flatgeobuf(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> None:
        """Stream a current baseline layer to EPSG:4326 FlatGeobuf.

        PostGIS has no FlatGeobuf writer, so the work splits along what
        each engine owns — the way the standard ogr2ogr-from-PostGIS
        pipeline splits it: Postgres does ALL the relational and spatial
        work (the indicator pivot, the observation join, the CRS transform) and returns pure columns with
        EPSG:4326 WKB; GDAL — via pyogrio, the binding the project already
        uses for vector I/O — writes the FlatGeobuf from those raw WKB
        arrays. No domain rows and no Python geometry objects are
        materialised, the same contract the interface demands of the
        baseline. The network artifact alone still goes through the shared
        DuckDB function, because its source of truth is a GeoParquet file —
        DuckDB's native lane, not Postgres's.
        """
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError(output_path)

        if type_slug == "network":
            from ghsci.storage.duckdb.tile import (
                network_flatgeobuf_from_parquet,
                parquet_geometry_expr,
            )

            attrs = self._network_sentinel_attrs()
            if attrs is None:
                raise NotFoundError("network source artifact is not available")
            edges_path = Path(str(attrs.get("edges_path") or ""))
            if not edges_path.is_file():
                raise NotFoundError(
                    f"network edges artifact missing on disk: {edges_path}",
                    context={"edges_path": str(edges_path)},
                )
            target_crs = str(attrs.get("target_crs") or "EPSG:3857")
            with _SCRATCH_DUCK_LOCK:
                con = _scratch_duckdb()
                geom_expr = parquet_geometry_expr(con, edges_path)
                if geom_expr is None:
                    raise NotFoundError("network source artifact is not available")
                network_flatgeobuf_from_parquet(
                    con,
                    edges_path=edges_path,
                    target_crs=target_crs,
                    geom_expr=geom_expr,
                    output_path=output_path,
                )
            return

        for slug in include_indicators:
            if not _IDENT_RE.match(slug):
                raise ValueError(f"invalid indicator slug: {slug!r}")
        if include_observation is not None and not _IDENT_RE.match(include_observation):
            raise ValueError(f"invalid observation attribute: {include_observation!r}")

        src_srid = _srid(self._layer_crs(type_slug))
        columns, sql, params = self._export_sql(
            type_slug=type_slug,
            src_srid=src_srid,
            include_observation=include_observation,
            include_indicators=include_indicators,
            indicator_scope=indicator_scope,
        )
        # Bounded batches through GDAL's Arrow write path: each server-side
        # fetch becomes one RecordBatch, so peak memory is the batch, never
        # the layer. The WKB stays raw binary end to end — GDAL parses it;
        # no Python geometry object is built anywhere.
        schema = self._export_schema(columns, geometry_name=GEOMETRY_COLUMN)
        with (
            self._connections.connection() as conn,
            conn.cursor(name=f"ghsci_export_fgb_{uuid4().hex[:12]}") as cur,
        ):
            cur.itersize = FETCH_BATCH
            cur.execute(sql, params)
            write_arrow(
                pa.RecordBatchReader.from_batches(schema, _record_batches(cur, schema)),
                str(output_path),
                driver="FlatGeobuf",
                geometry_name=GEOMETRY_COLUMN,
                geometry_type="Unknown",
                crs="EPSG:4326",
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
        include_attributes: tuple[str, ...] = (),
    ) -> None:
        """Write a layer as EPSG:4326 GeoParquet. See the port docstring.

        The same split as the FlatGeobuf export — Postgres does all the
        relational and spatial work and returns raw EPSG:4326 WKB — and the
        file is the DuckDB edition's: ``write_arrow_geoparquet`` is the one
        writer, so both editions emit the same GeoParquet in the same Hilbert
        order. The rows leave Postgres in bounded batches with the WKB
        untouched, and no Python geometry object is built; the in-memory
        DuckDB holds the layer while it orders it.
        """
        from ghsci.storage.duckdb.geoparquet import write_arrow_geoparquet

        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError(output_path)
        if type_slug == "network":
            raise ValueError(
                "network is not exported to GeoParquet: its geometry already "
                "lives in an immutable GeoParquet artifact, which a snapshot "
                "references rather than copies"
            )
        for slug in include_indicators:
            if not _IDENT_RE.match(slug):
                raise ValueError(f"invalid indicator slug: {slug!r}")
        if include_observation is not None and not _IDENT_RE.match(include_observation):
            raise ValueError(f"invalid observation attribute: {include_observation!r}")
        for key in include_attributes:
            if not _IDENT_RE.match(key):
                raise ValueError(f"invalid feature attribute: {key!r}")
        metadata = layer_file_metadata(file_metadata)

        columns, sql, params = self._export_sql(
            type_slug=type_slug,
            src_srid=_srid(self._layer_crs(type_slug)),
            include_observation=include_observation,
            include_indicators=include_indicators,
            indicator_scope=indicator_scope,
            include_attributes=include_attributes,
        )
        # The geometry column carries the name the writer expects, not the SQL
        # alias; the batches map columns positionally.
        schema = self._export_schema(
            columns, geometry_name=GEOMETRY_COLUMN, text=include_attributes
        )
        with (
            self._connections.connection() as conn,
            conn.cursor(name=f"ghsci_export_layer_{uuid4().hex[:12]}") as cur,
        ):
            cur.itersize = FETCH_BATCH
            cur.execute(sql, params)
            write_arrow_geoparquet(
                pa.RecordBatchReader.from_batches(schema, _record_batches(cur, schema)),
                file_metadata=metadata,
                output_path=output_path,
            )

    def _block_rules(self, slugs: tuple[str, ...]) -> dict[str, BlockRule]:
        """Each of ``slugs``'s :func:`block_rule`: the DuckDB twin's policy (its
        docstring carries the rationale), against this project's definition
        base table (not the status-filtered view, so a deprecated-but-baked
        slug keeps its rule). The method is a Postgres ENUM, read as text."""
        if not slugs:
            return {}
        slug_ph = ", ".join("%s" for _ in slugs)
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT slug, unit, aggregation_method::text "
                f"FROM indicator_definition WHERE slug IN ({slug_ph})",
                [*slugs],
            ).fetchall()
        return {str(slug): block_rule(unit, method) for slug, unit, method in rows}

    def _projection(
        self,
        include_observation: str | None,
        include_indicators: tuple[str, ...],
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> tuple[str, str, str, list[Any]]:
        """``(ind_cte, ind_join, obs_join, params)`` shared by the exports: the
        indicator pivot and the observation join, with their bind parameters
        in SQL-text order (the CTE's, then the join's). Identifiers are
        pre-validated by the caller."""
        params: list[Any] = []
        ind_cte = ""
        ind_join = ""
        if include_indicators:
            pivot = "".join(
                f", max(CASE WHEN v.indicator_slug = '{slug}' "
                f"THEN v.value_numeric END) AS {slug}"
                for slug in include_indicators
            )
            slug_list = ", ".join(f"'{slug}'" for slug in include_indicators)
            # Grouped by feature_id alone and filtered to the requested slugs,
            # as on the baseline: an unfiltered join drags in every result row
            # to build one column.
            ind_cte = (
                "ind AS (SELECT v.feature_id AS ind_feature_id"
                + pivot
                + " FROM indicator_result_current_v v"
                " WHERE v.project_id = %s AND v.scenario_id IS NULL"
                f" AND v.indicator_slug IN ({slug_list})"
                + (
                    " AND v.feature_id = ANY(%s::uuid[])"
                    if indicator_scope is not None
                    else ""
                )
                + " GROUP BY v.feature_id)"
            )
            ind_join = " LEFT JOIN ind ON ind.ind_feature_id = f.id"
            params.append(self._project_id)
            if indicator_scope is not None:
                params.append(list(indicator_scope))
        obs_join = ""
        if include_observation is not None:
            obs_join = (
                " LEFT JOIN observation o "
                "ON o.project_id = f.project_id AND o.feature_id = f.id "
                "AND o.is_current AND o.quality_flag != 'null' "
                "AND o.attribute_key = %s"
            )
            params.append(include_observation)
        return ind_cte, ind_join, obs_join, params

    def _export_sql(
        self,
        *,
        type_slug: str,
        src_srid: int,
        include_observation: str | None,
        include_indicators: tuple[str, ...],
        indicator_scope: Collection[FeatureId] | None = None,
        include_attributes: tuple[str, ...] = (),
    ) -> tuple[list[str], str, list[Any]]:
        """One Postgres query returning the export's attribute columns plus
        EPSG:4326 WKB — as (columns, sql, params), UNEXECUTED, so both
        exporters can feed it to a server-side cursor and stream instead of
        materialising the layer. Identifiers are pre-validated by the caller."""
        ind_cte, ind_join, obs_join, params = self._projection(
            include_observation, include_indicators, indicator_scope
        )
        columns = ["id", "name"]
        if include_observation is not None:
            columns.append(include_observation)
        columns.extend(include_indicators)
        columns.extend(include_attributes)
        columns.append("wkb")
        sql = (
            ("WITH " + ind_cte + " " if ind_cte else "")
            + "SELECT f.id::text AS id, f.name AS name"
            + (
                f", o.value_numeric AS {include_observation}"
                if include_observation is not None
                else ""
            )
            + "".join(f", ind.{slug}" for slug in include_indicators)
            # validated names: each key's value as JSON text, as DuckDB writes it
            + "".join(
                f", (f.attributes_json -> '{key}')::text AS {key}"
                for key in include_attributes
            )
            + ", ST_AsBinary(ST_Transform(f.geometry, 4326)) AS wkb"
            + " FROM feature f"
            + obs_join
            + ind_join
            + " WHERE f.project_id = %s AND f.is_current AND f.type_slug = %s"
            # Ordered by the id's TEXT form, the DuckDB export's `f.id::VARCHAR`.
            # The GeoParquet writer re-orders by Hilbert index and breaks ties
            # on this same text, so both editions emit one row sequence.
            + " ORDER BY id"
        )
        params.extend([self._project_id, type_slug])
        return columns, sql, params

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
        """Every overview level from ONE statement, streamed level by level.

        London's grid took 12 exports, one per zoom, and each re-ran the
        12-indicator pivot and the member join: 62.6 s of its 93 s tile build.
        ``_overview_sql`` runs them once and builds each level from the one
        below. Rows arrive ordered by level, and each level's run of rows
        goes through GDAL's Arrow writer into its own file, one bounded batch
        at a time, as in ``export_layer_flatgeobuf``."""
        if type_slug == "network":
            raise ValueError("overview levels are not supported for network")
        block = float(finest_block_m)
        if not block > 0:
            raise ValueError(f"finest_block_m must be positive: {block!r}")
        for slug in include_indicators:
            if not _IDENT_RE.match(slug):
                raise ValueError(f"invalid indicator slug: {slug!r}")
        if include_observation is not None and not _IDENT_RE.match(include_observation):
            raise ValueError(f"invalid observation attribute: {include_observation!r}")
        paths = list(output_paths)
        for path in paths:
            if path.exists():
                raise FileExistsError(path)
        if not paths:
            return
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)

        columns, sql, params = self._overview_sql(
            type_slug=type_slug,
            finest_block_m=block,
            levels=len(paths),
            include_observation=include_observation,
            include_indicators=include_indicators,
            indicator_scope=indicator_scope,
        )
        schema = self._export_schema(columns, geometry_name=GEOMETRY_COLUMN)
        with (
            self._connections.connection() as conn,
            conn.cursor(name=f"ghsci_export_overviews_{uuid4().hex[:12]}") as cur,
        ):
            cur.itersize = FETCH_BATCH
            cur.execute(sql, params)
            # Rows fetched past the end of one level, held for the next.
            ahead: list[Any] = []

            def level_batches(level: int) -> Iterator[pa.RecordBatch]:
                nonlocal ahead
                while rows := ahead or cur.fetchmany(FETCH_BATCH):
                    ahead = []
                    end = 0
                    while end < len(rows) and rows[end][0] == level:
                        end += 1
                    if end:
                        yield pa.record_batch(
                            [
                                pa.array(
                                    [row[index + 1] for row in rows[:end]],
                                    type=field.type,
                                )
                                for index, field in enumerate(schema)
                            ],
                            schema=schema,
                        )
                    if end < len(rows):
                        ahead = rows[end:]
                        return

            for level, path in enumerate(paths):
                write_arrow(
                    pa.RecordBatchReader.from_batches(schema, level_batches(level)),
                    str(path),
                    driver="FlatGeobuf",
                    geometry_name=GEOMETRY_COLUMN,
                    geometry_type="Unknown",
                    crs="EPSG:4326",
                )

    def _overview_sql(
        self,
        *,
        type_slug: str,
        finest_block_m: float,
        levels: int,
        include_observation: str | None,
        include_indicators: tuple[str, ...],
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> tuple[list[str], str, list[Any]]:
        """All overview levels as ``(lvl, <export columns>)``, ordered by level.

        Level 0 groups the features by the Web-Mercator block their centroid
        falls in, as the dynamic pyramid tile does. Level ``i`` groups level
        ``i - 1`` by ``floor(k / 2)``. Blocks double exactly, and halving the
        key is exact in floating point, so that is the block the same
        centroids fall in, while the pivot and the member join run only once.

        Levels carry sums and counts, never means, so every average is over the
        members themselves; addition order can move its last bits.
        ``id``/``name`` are ``min`` over ``min``, and geometry is the union of
        the finer blocks' unions. Slugs declaring
        ``aggregation_method = 'weighted_mean'`` are weighted by
        ``population_total``, the rule of ``pop_weighted_block_agg_sql``: members
        whose value is NULL stay out of both sums, and a block with no
        population takes the plain mean. A count carries its largest member up
        the levels instead (``block_rule``)."""
        ind_cte, ind_join, obs_join, params = self._projection(
            include_observation, include_indicators, indicator_scope
        )
        observed = include_observation is not None
        rules = self._block_rules(include_indicators)
        peak = {slug for slug, rule in rules.items() if rule == "peak"}
        weighted = (
            {slug for slug, rule in rules.items() if rule == "weighted"}
            if include_observation == "population_total"
            else set()
        )
        member = (
            "member AS (SELECT f.id::text AS id, f.name AS name"
            + (", o.value_numeric AS obs_value" if observed else "")
            + "".join(f", ind.{slug}" for slug in include_indicators)
            + ", f.geometry AS geometry,"
            " ST_Centroid(ST_Transform(f.geometry, 3857)) AS ctr"
            " FROM feature f"
            + obs_join
            + ind_join
            + " WHERE f.project_id = %s AND f.is_current AND f.type_slug = %s)"
        )
        params.extend([self._project_id, type_slug])

        def level(i: int) -> str:
            if i == 0:
                sums = ["min(id) AS id", "min(name) AS name"]
                if observed:
                    sums += ["sum(obs_value) AS obs_s", "count(obs_value) AS obs_n"]
                for slug in include_indicators:
                    if slug in peak:
                        sums.append(f"max({slug}) AS {slug}__p")
                        continue
                    sums += [f"sum({slug}) AS {slug}__s", f"count({slug}) AS {slug}__n"]
                    if slug in weighted:
                        sums += [
                            f"sum({slug} * coalesce(obs_value, 0))"
                            f" FILTER (WHERE {slug} IS NOT NULL) AS {slug}__wv",
                            "sum(coalesce(obs_value, 0))"
                            f" FILTER (WHERE {slug} IS NOT NULL) AS {slug}__w",
                        ]
                return (
                    f"lvl0 AS (SELECT floor(ST_X(ctr) / {finest_block_m!r}) AS kx,"
                    f" floor(ST_Y(ctr) / {finest_block_m!r}) AS ky, "
                    + ", ".join(sums)
                    + ", ST_Union(geometry) AS geom FROM member GROUP BY 1, 2)"
                )
            sums = ["min(id) AS id", "min(name) AS name"]
            if observed:
                sums += ["sum(obs_s) AS obs_s", "sum(obs_n)::bigint AS obs_n"]
            for slug in include_indicators:
                if slug in peak:
                    sums.append(f"max({slug}__p) AS {slug}__p")
                    continue
                sums += [
                    f"sum({slug}__s) AS {slug}__s",
                    f"sum({slug}__n)::bigint AS {slug}__n",
                ]
                if slug in weighted:
                    sums += [
                        f"sum({slug}__wv) AS {slug}__wv",
                        f"sum({slug}__w) AS {slug}__w",
                    ]
            return (
                f"lvl{i} AS (SELECT floor(kx / 2) AS kx, floor(ky / 2) AS ky, "
                + ", ".join(sums)
                + f", ST_Union(geom) AS geom FROM lvl{i - 1} GROUP BY 1, 2)"
            )

        def output(i: int) -> str:
            cols = [f"{i} AS lvl", "id", "name"]
            if observed:
                cols.append(f"obs_s / nullif(obs_n, 0) AS {include_observation}")
            for slug in include_indicators:
                if slug in peak:
                    cols.append(f"{slug}__p AS {slug}")
                    continue
                mean = f"{slug}__s / nullif({slug}__n, 0)"
                cols.append(
                    f"CASE WHEN {slug}__w > 0 THEN {slug}__wv / {slug}__w"
                    f" ELSE {mean} END AS {slug}"
                    if slug in weighted
                    else f"{mean} AS {slug}"
                )
            cols.append("ST_AsBinary(ST_Transform(geom, 4326)) AS wkb")
            return "SELECT " + ", ".join(cols) + f" FROM lvl{i}"

        ctes = ([ind_cte] if ind_cte else []) + [member]
        ctes += [level(i) for i in range(levels)]
        sql = (
            "WITH "
            + ", ".join(ctes)
            + " "
            + " UNION ALL ".join(output(i) for i in range(levels))
            + " ORDER BY lvl"
        )
        columns = ["id", "name"]
        if observed:
            columns.append(str(include_observation))
        columns.extend(include_indicators)
        columns.append("wkb")
        return columns, sql, params

    def _export_schema(
        self,
        columns: list[str],
        *,
        geometry_name: str,
        text: tuple[str, ...] = (),
    ) -> pa.Schema:
        """Arrow schema for the export SELECT, positionally aligned with it:
        id/name and the ``text`` columns are strings, every metric is float64,
        and the trailing WKB column becomes ``geometry_name`` as plain binary."""
        fields = []
        for column in columns:
            if column == "wkb":
                fields.append(pa.field(geometry_name, pa.binary()))
            elif column in ("id", "name", *text):
                fields.append(pa.field(column, pa.string()))
            else:
                fields.append(pa.field(column, pa.float64()))
        return pa.schema(fields)

    # -- layer CRS ----------------------------------------------------

    def _layer_crs(self, type_slug: str) -> str:
        if type_slug != "sample_point":
            return "EPSG:4326"
        with self._connections.connection() as conn:
            return layer_geometry_crs(conn, self._project_id, type_slug)

    # -- network tiles ------------------------------------------------

    def _network_sentinel_attrs(self) -> dict[str, Any] | None:
        with self._connections.connection() as conn:
            row = conn.execute(
                "SELECT attributes_json FROM feature "
                "WHERE project_id = %s AND is_current AND type_slug = 'network' "
                "LIMIT 1",
                (self._project_id,),
            ).fetchone()
        if row is None:
            return None
        raw = row[0]
        return json.loads(raw) if isinstance(raw, str) else (raw or {})

    def _network_layer_tile(
        self,
        *,
        z: int,
        x: int,
        y: int,
        extent: int,
        buffer: int,
        simplify_tolerance_m: float | None,
    ) -> bytes | None:
        from ghsci.storage.duckdb.tile import (
            network_tile_from_parquet,
            parquet_geometry_expr,
        )

        attrs = self._network_sentinel_attrs()
        if attrs is None:
            return None
        edges_path = Path(str(attrs.get("edges_path") or ""))
        if not edges_path.is_file():
            raise NotFoundError(
                f"network edges artifact missing on disk: {edges_path}",
                context={"edges_path": str(edges_path)},
            )
        target_crs = str(attrs.get("target_crs") or "EPSG:3857")
        with _SCRATCH_DUCK_LOCK:
            con = _scratch_duckdb()
            geom_expr = parquet_geometry_expr(con, edges_path)
            if geom_expr is None:
                return None
            return network_tile_from_parquet(
                con,
                edges_path=edges_path,
                target_crs=target_crs,
                geom_expr=geom_expr,
                z=z,
                x=x,
                y=y,
                extent=extent,
                buffer=buffer,
                simplify_tolerance_m=simplify_tolerance_m,
            )


__all__ = ["PostgresTileReader"]
