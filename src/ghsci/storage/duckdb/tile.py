"""MVT vector-tile reads for curated feature layers (DuckDB-only).

Extracted from ``DuckdbFeatureRepository``: the ``ST_AsMVT`` / ``ST_AsMVTGeom`` /
``ST_TileEnvelope`` tiling SQL is a *serving* concern, distinct from the canonical
feature read/write path, and is inherently DuckDB-spatial-specific — tiling has no
backend-neutral form (a future non-spatial backend would implement its own,
per ``03_STORAGE_ABSTRACTION.md``). The ``FeatureRepository`` composes one
``DuckdbTileReader`` and delegates ``read_layer_tile`` to it, so the repository
contract and the route (``backend.feature.read_layer_tile``) are unchanged while
the ~170 lines of tiling SQL live in their own focused module.

The per-layer storage CRS (the ``sample_point`` UTM-vs-4326 hazard) is resolved
through the shared ``_layer_crs.layer_geometry_crs`` — the same source of truth
the GeoJSON read path uses.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import duckdb

from ghsci.spatial.geoparquet import PARQUET_ROW_GROUP_SIZE, geo_metadata_json
from ghsci.storage.duckdb._layer_crs import layer_geometry_crs
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FeatureId, ScenarioId
from ghsci.storage.interfaces.feature import GridBlock, GridPyramidBuild, TileIndicator

_log = logging.getLogger(__name__)

# A SQL-identifier guard for observation attribute_keys that get interpolated
# into MVT struct field names / column aliases (DuckDB can't bind identifiers).
# The keys are trusted registry constants; this is defence-in-depth.
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def pop_weighted_block_agg_sql(slug: str) -> str:
    """One overview-block column: population-weighted mean, avg()-compatible.

    ``FILTER (WHERE slug IS NOT NULL)`` keeps NULL-valued members out of BOTH
    sums — matching ``avg()``'s NULL semantics instead of NULL-poisoning the
    numerator — and a block with no population falls back to the plain mean.
    The weight is the block members' ``obs_value`` (``population_total``;
    callers gate on that). Population ALONE, deliberately: the analysis-side
    ``_weights.effective_population_weight`` contract is strict (missing
    values raise, overlap fractions participate) and must not grow a lenient
    display-side variant — an overview block renders whole cells anyway, and
    boundary slivers are second-order at block scale. Dialect-portable:
    DuckDB and PostgreSQL both accept aggregate FILTER.
    """
    return (
        f", CASE WHEN sum(coalesce(obs_value, 0))"
        f" FILTER (WHERE {slug} IS NOT NULL) > 0"
        f" THEN sum({slug} * coalesce(obs_value, 0))"
        f" FILTER (WHERE {slug} IS NOT NULL)"
        f" / sum(coalesce(obs_value, 0)) FILTER (WHERE {slug} IS NOT NULL)"
        f" ELSE avg({slug}) END AS {slug}"
    )


class _LayerProjection(NamedTuple):
    """SQL fragments and bind parameters shared by the two layer exports."""

    obs_join: str
    obs_field: str
    obs_params: tuple[str, ...]
    ind_cte: str
    ind_join: str
    ind_native: str
    ind_member: str
    ind_agg: str
    ind_params: tuple[list[str], ...]
    src_crs: str


def scratch_spatial_connection() -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB connection with the spatial extension loaded.

    For callers OUTSIDE this adapter that still need DuckDB's file-format
    reach — the Postgres tile reader serves network tiles from the sentinel's
    GeoParquet through ``network_tile_from_parquet``, and ``import duckdb``
    is (rightly) banned outside this package."""
    con = duckdb.connect(":memory:")
    con.execute("INSTALL spatial;")
    con.execute("LOAD spatial;")
    return con


def parquet_geometry_expr(
    con: duckdb.DuckDBPyConnection, edges_path: Path
) -> str | None:
    """SQL rebuilding a network edge geometry from either GeoParquet encoding:
    GeoArrow LineString reads as ``STRUCT(x,y)[]``, the WKB fallback as a
    native ``GEOMETRY``. ``None`` when the file is empty."""
    coltype_row = con.execute(
        "SELECT typeof(geometry) FROM read_parquet(?) LIMIT 1",
        [str(edges_path)],
    ).fetchone()
    if coltype_row is None:
        return None
    coltype = str(coltype_row[0])
    if coltype.startswith("GEOMETRY"):
        return "geometry"
    if coltype.startswith("STRUCT"):
        return "ST_MakeLine(list_transform(geometry, p -> ST_Point(p.x, p.y)))"
    raise NotImplementedError(f"unsupported network edge geometry encoding: {coltype}")


def network_tile_from_parquet(
    con: duckdb.DuckDBPyConnection,
    *,
    edges_path: Path,
    target_crs: str,
    geom_expr: str,
    z: int,
    x: int,
    y: int,
    extent: int,
    buffer: int,
    simplify_tolerance_m: float | None,
) -> bytes | None:
    """MVT for network edges read straight from the sentinel's GeoParquet.

    Module-level and connection-agnostic on purpose: the Postgres adapter has
    the same on-disk artifact and no way to read Parquet in the database, so
    it calls this with a scratch DuckDB connection — one tiling implementation,
    not two dialects of it.
    """
    transformed_geom = f"ST_Transform({geom_expr}, ?, 'EPSG:3857', always_xy := true)"
    geom_params: list[Any] = [target_crs]
    if simplify_tolerance_m is not None and simplify_tolerance_m > 0:
        transformed_geom = f"ST_SimplifyPreserveTopology({transformed_geom}, ?)"
        geom_params.append(float(simplify_tolerance_m))

    sql = (
        "WITH tile AS (SELECT ST_TileEnvelope(?, ?, ?) AS g3857), "
        "bounds AS (SELECT ST_Extent(g3857) AS b FROM tile), "
        "edges AS ("
        f"  SELECT {transformed_geom} AS g,"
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
    row = con.execute(
        sql,
        [
            z,
            x,
            y,
            *geom_params,
            str(edges_path),
            extent,
            buffer,
            extent,
        ],
    ).fetchone()
    if row is None or not row[1]:
        return None
    blob = row[0]
    return bytes(blob) if blob is not None else None


def network_flatgeobuf_from_parquet(
    con: duckdb.DuckDBPyConnection,
    *,
    edges_path: Path,
    target_crs: str,
    geom_expr: str,
    output_path: Path,
) -> None:
    """Stream network edges from the sentinel's GeoParquet to EPSG:4326
    FlatGeobuf. Connection-agnostic for the same reason as
    ``network_tile_from_parquet``: the Postgres adapter serves the same
    on-disk artifact through a scratch DuckDB connection."""
    sql = (
        "COPY ("
        "SELECT "
        "(u::VARCHAR || '-' || v::VARCHAR || '-' || key::VARCHAR) AS id, "
        f"ST_Transform({geom_expr}, ?, 'EPSG:4326', "
        "always_xy := true) AS geometry "
        "FROM read_parquet(?)"
        ") TO ? WITH (FORMAT GDAL, DRIVER 'FlatGeobuf', SRS 'EPSG:4326')"
    )
    # DuckDB binds COPY's destination parameter before parameters in
    # the SELECT body, irrespective of textual order.
    con.execute(sql, [str(output_path), target_crs, str(edges_path)])


class DuckdbTileReader:
    """Vector-tile reads over ``curated.feature`` (+ the network sentinel's
    on-disk GeoParquet). Holds only the tiling SQL; the connection is the same
    ``ThreadSafeConnection`` the owning feature repository uses, so concurrent
    Explore tile reads from FastAPI's threadpool are safe with no per-call
    cursor."""

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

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
        # Network edges live in an on-disk GeoParquet referenced by the sentinel
        # feature, not in curated.feature — a separate read path.
        if type_slug == "network":
            return self._network_layer_tile(
                z=z,
                x=x,
                y=y,
                extent=extent,
                buffer=buffer,
                simplify_tolerance_m=simplify_tolerance_m,
            )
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
        src_crs = layer_geometry_crs(self._con, type_slug)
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
        # A dynamic tile is bounded the same way its archive would be: the grid
        # aggregates into Web-Mercator blocks below its native zoom, everything
        # else is capped. Unbounded, this path serves every feature in the
        # region — 36.7 MB and 11.7 s for one z8 grid tile on a 1.38M-cell
        # region, measured in production while archives were missing.
        from ghsci.spatial.pmtiles import (
            MAX_DYNAMIC_TILE_FEATURES,
            PYRAMID_LAYERS,
            PYRAMID_NATIVE_Z,
            pyramid_block_m,
        )

        aggregate = type_slug in PYRAMID_LAYERS and z < PYRAMID_NATIVE_Z
        selected = (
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
            # Deterministic and spatially unbiased: ordering by a hash of the id
            # samples the tile evenly, where ORDER BY id would take one corner
            # of the region and call it a map.
            f"  ORDER BY hash(f.id) LIMIT {MAX_DYNAMIC_TILE_FEATURES}"
        )
        # A stored pyramid holds the blocks themselves (see the Postgres twin):
        # select the ones the tile touches by their own geometry.
        from_pyramid = (
            aggregate
            and pyramid_key is not None
            and type_slug == "grid_cell"
            and include_observation in (None, "population_total")
        )
        indicator_params: list[Any] = []
        if indicator is not None:
            if pyramid_key is None or type_slug != "grid_cell":
                raise ValueError(
                    "an indicator tile reads a grid layer's stored pyramid"
                )
            # DuckDB cannot bind an identifier: the slug names a struct field and
            # a column, so it must be one, as the bake's baked columns are.
            if not _IDENT_RE.match(indicator.slug):
                raise ValueError(f"invalid indicator slug: {indicator.slug!r}")
            selected, indicator_params = self._indicator_tile_selected(
                indicator=indicator,
                pyramid_key=pyramid_key,
                z=z,
                extent=extent,
                buffer=buffer,
                with_population=include_observation is not None,
                aggregate=aggregate,
                src_crs=src_crs,
            )
            mvt_struct = mvt_struct[:-1] + f", {indicator.slug}: {indicator.slug}}}"
        elif from_pyramid:
            selected = (
                "  SELECT ST_AsMVTGeom(gb.geometry, (SELECT b FROM bounds), ?, ?, true)"
                "         AS mvtgeom, gb.id AS id, gb.name AS name"
                + (
                    ", gb.population_total AS population_total"
                    if include_observation is not None
                    else ""
                )
                + "  FROM curated.grid_block gb"
                "  WHERE gb.pyramid_key = ? AND gb.z = ?"
                "    AND ST_Intersects(gb.geometry, (SELECT g3857 FROM tile))"
                f"  ORDER BY hash(gb.id) LIMIT {MAX_DYNAMIC_TILE_FEATURES}"
            )
        elif aggregate:
            block = pyramid_block_m(z)
            agg_obs = (
                f", avg(obs_value) AS {include_observation}"
                if include_observation is not None
                else ""
            )
            member_obs = ", o.value_numeric AS obs_value" if include_observation else ""
            # Same representation the archive builds (see
            # ``export_layer_flatgeobuf``): union the block's geometry, keep one
            # member's REAL id so feature-state and hover still resolve, and
            # average the observation so it stays on the per-feature scale the
            # manifest's percentiles were computed from.
            selected = (
                "  WITH member AS ("
                "    SELECT f.id::VARCHAR AS id, f.name AS name" + member_obs + ","
                "           f.geometry AS geometry,"
                "           ST_Centroid(ST_Transform(f.geometry, ?, 'EPSG:3857',"
                "                                    always_xy := true)) AS ctr"
                "    FROM curated.feature f" + obs_join + " "
                "    WHERE f.is_current = TRUE AND f.type_slug = ? "
                "      AND ST_Intersects("
                "            f.geometry,"
                "            ST_Transform((SELECT g3857 FROM tile), 'EPSG:3857',"
                "                         ?, always_xy := true))"
                "  ), block AS ("
                "    SELECT min(id) AS id, min(name) AS name" + agg_obs + ","
                "           ST_Union_Agg(geometry) AS geometry"
                "    FROM member "
                f"    GROUP BY floor(ST_X(ctr) / {block!r}),"
                f"             floor(ST_Y(ctr) / {block!r})"
                # Deterministic, spatially unbiased truncation — the same
                # hash-of-id sampling policy the native-zoom branch and the
                # Postgres twin use, so an overflowing overview tile keeps a
                # stable block subset on every read. (The hash functions
                # differ per engine; the policy, not the bytes, is shared.)
                "    ORDER BY hash(min(id))"
                f"    LIMIT {MAX_DYNAMIC_TILE_FEATURES}"
                "  ) "
                "  SELECT ST_AsMVTGeom("
                "           ST_Transform(geometry, ?, 'EPSG:3857',"
                "                        always_xy := true),"
                "           (SELECT b FROM bounds), ?, ?, true) AS mvtgeom,"
                "         id, name"
                + (f", {include_observation}" if include_observation else "")
                + " FROM block"
            )
        sql = (
            "WITH tile AS (SELECT ST_TileEnvelope(?, ?, ?) AS g3857), "
            "bounds AS (SELECT ST_Extent(g3857) AS b FROM tile), "
            "src AS (" + selected + ") "
            f"SELECT ST_AsMVT({mvt_struct}, ?, ?, 'geom') "
            "AS tile, COUNT(*) AS nfeat FROM src WHERE mvtgeom IS NOT NULL"
        )
        # The two branches bind different shapes: the flat path transforms each
        # feature once, the aggregated one transforms centroids to group by and
        # then the unioned block geometry.
        if indicator is not None:
            params: list[Any] = [z, x, y, *indicator_params, type_slug, extent]
        elif from_pyramid:
            params = [
                z,
                x,
                y,
                extent,
                buffer,
                pyramid_key,
                z,
                type_slug,  # ST_AsMVT layer name
                extent,
            ]
        elif aggregate:
            params = [
                z,
                x,
                y,
                src_crs,  # member: centroid transform
                *obs_params,
                type_slug,
                src_crs,  # member: tile-envelope intersect
                src_crs,  # block: unioned geometry -> 3857
                extent,
                buffer,
                type_slug,  # ST_AsMVT layer name
                extent,
            ]
        else:
            params = [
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
            ]
        row = self._con.execute(sql, params).fetchone()
        if row is None or not row[1]:
            return None
        blob = row[0]
        return bytes(blob) if blob is not None else None

    def _indicator_tile_selected(
        self,
        *,
        indicator: TileIndicator,
        pyramid_key: str,
        z: int,
        extent: int,
        buffer: int,
        with_population: bool,
        aggregate: bool,
        src_crs: str,
    ) -> tuple[str, list[Any]]:
        """The DuckDB twin of the Postgres indicator tile: the same values, by
        the same rules (see ``PostgresTileReader._indicator_tile_src``)."""
        from ghsci.spatial.pmtiles import MAX_DYNAMIC_TILE_FEATURES, PYRAMID_NATIVE_Z

        slug = indicator.slug
        result_set = str(indicator.result_set_id)
        if not aggregate:
            return (
                "  SELECT ST_AsMVTGeom(ST_Transform(f.geometry, ?, 'EPSG:3857',"
                "                                   always_xy := true),"
                "           (SELECT b FROM bounds), ?, ?, true) AS mvtgeom,"
                "         f.id::VARCHAR AS id, f.name AS name"
                + (", c.population AS population_total" if with_population else "")
                # Scope decides whether the value shows, not whether the join
                # matches: with `c.in_scope` in the ON clause DuckDB fell back to
                # a blockwise nested loop (650 ms for a 20k-cell native tile).
                + f", CASE WHEN c.in_scope THEN r.value_numeric END AS {slug}"
                "  FROM curated.feature f"
                "  JOIN curated.grid_cell_block c"
                "    ON c.pyramid_key = ? AND c.feature_id = f.id"
                "  LEFT JOIN curated.indicator_result r"
                "    ON r.result_set_id = ? AND r.feature_id = f.id AND r.status = 'ok'"
                "  WHERE f.is_current = TRUE AND f.type_slug = 'grid_cell'"
                "    AND ST_Intersects(f.geometry, ST_Transform((SELECT g3857 FROM tile),"
                "                      'EPSG:3857', ?, always_xy := true))"
                f"  ORDER BY hash(f.id) LIMIT {MAX_DYNAMIC_TILE_FEATURES}",
                [src_crs, extent, buffer, pyramid_key, result_set, src_crs],
            )
        divisor = 1 << (PYRAMID_NATIVE_Z - 1 - z)
        mean = "sum(r.value_numeric) / nullif(count(r.value_numeric), 0)"
        if indicator.weighted:
            weight = "sum(coalesce(c.population, 0)) FILTER (WHERE r.value_numeric IS NOT NULL)"
            weighted = (
                "sum(r.value_numeric * coalesce(c.population, 0))"
                " FILTER (WHERE r.value_numeric IS NOT NULL)"
            )
            value = f"CASE WHEN {weight} > 0 THEN {weighted} / {weight} ELSE {mean} END"
        else:
            value = mean
        return (
            "  WITH blocks AS ("
            "    SELECT gb.kx, gb.ky, gb.id, gb.name, gb.population_total, gb.geometry"
            "    FROM curated.grid_block gb"
            "    WHERE gb.pyramid_key = ? AND gb.z = ?"
            "      AND ST_Intersects(gb.geometry, (SELECT g3857 FROM tile))"
            f"    ORDER BY hash(gb.id) LIMIT {MAX_DYNAMIC_TILE_FEATURES}"
            "  ), vals AS ("
            "    SELECT CAST(floor(c.kx / ?) AS BIGINT) AS kx,"
            "           CAST(floor(c.ky / ?) AS BIGINT) AS ky, " + value + " AS v"
            "    FROM curated.grid_cell_block c"
            "    JOIN curated.indicator_result r ON r.result_set_id = ?"
            "      AND r.feature_id = c.feature_id AND r.status = 'ok'"
            "    WHERE c.pyramid_key = ? AND c.in_scope"
            "      AND c.kx BETWEEN (SELECT min(kx) FROM blocks) * ?"
            "                   AND ((SELECT max(kx) FROM blocks) + 1) * ? - 1"
            "      AND c.ky BETWEEN (SELECT min(ky) FROM blocks) * ?"
            "                   AND ((SELECT max(ky) FROM blocks) + 1) * ? - 1"
            "    GROUP BY 1, 2"
            "  )"
            "  SELECT ST_AsMVTGeom(bl.geometry, (SELECT b FROM bounds), ?, ?, true)"
            "         AS mvtgeom, bl.id AS id, bl.name AS name"
            + (", bl.population_total AS population_total" if with_population else "")
            + f", v.v AS {slug}"
            "  FROM blocks bl LEFT JOIN vals v ON v.kx = bl.kx AND v.ky = bl.ky",
            [
                pyramid_key,
                z,
                float(divisor),
                float(divisor),
                result_set,
                pyramid_key,
                divisor,
                divisor,
                divisor,
                divisor,
                extent,
                buffer,
            ],
        )

    # -- grid block pyramid -------------------------------------------

    def grid_pyramid_exists(self, *, pyramid_key: str) -> bool:
        row = self._con.execute(
            "SELECT EXISTS (SELECT 1 FROM curated.grid_cell_block "
            "WHERE pyramid_key = ?)",
            [pyramid_key],
        ).fetchone()
        return bool(row and row[0])

    def build_grid_pyramid(
        self, *, pyramid_key: str, scope: Collection[FeatureId] | None
    ) -> GridPyramidBuild | None:
        """The DuckDB twin of the Postgres build. One process owns this
        database, and ``atomic`` serialises every block, so a re-check inside
        the transaction is the whole concurrency story. Each level is built from
        the members directly, as this engine's bake does
        (``_export_overview_level``): the same blocks, keyed by ``floor`` of the
        finest key over a power of two, which halving exactly reproduces."""
        from ghsci.spatial.pmtiles import PYRAMID_NATIVE_Z, pyramid_block_m
        from ghsci.storage.duckdb.transactions import atomic

        src_crs = layer_geometry_crs(self._con, "grid_cell")
        finest = pyramid_block_m(PYRAMID_NATIVE_Z - 1)
        with atomic(self._con):
            if self.grid_pyramid_exists(pyramid_key=pyramid_key):
                return None
            scope_join = (
                " LEFT JOIN (SELECT unnest(?::UUID[]) AS id) s ON s.id = f.id"
                if scope is not None
                else ""
            )
            self._con.execute(
                "INSERT INTO curated.grid_cell_block "
                "(pyramid_key, feature_id, kx, ky, population, in_scope) "
                "SELECT ?, f.id, CAST(floor(ST_X(f.ctr) / ?) AS BIGINT),"
                "       CAST(floor(ST_Y(f.ctr) / ?) AS BIGINT), o.value_numeric, "
                + ("s.id IS NOT NULL" if scope is not None else "TRUE")
                + " FROM (SELECT id, ST_Centroid(ST_Transform(geometry, ?,"
                "        'EPSG:3857', always_xy := true)) AS ctr"
                "        FROM curated.feature"
                "        WHERE is_current = TRUE AND type_slug = 'grid_cell') f"
                " LEFT JOIN curated.observation o ON o.feature_id = f.id"
                "   AND o.is_current = TRUE AND o.quality_flag != 'null'"
                "   AND o.attribute_key = 'population_total'" + scope_join,
                [
                    pyramid_key,
                    finest,
                    finest,
                    src_crs,
                    *([[str(f) for f in scope]] if scope is not None else []),
                ],
            )
            for z in range(PYRAMID_NATIVE_Z):
                divisor = float(2 ** (PYRAMID_NATIVE_Z - 1 - z))
                self._con.execute(
                    "INSERT INTO curated.grid_block (pyramid_key, z, kx, ky, id,"
                    " name, population_total, geometry) "
                    "SELECT ?, ?, CAST(floor(c.kx / ?) AS BIGINT) AS bkx,"
                    "       CAST(floor(c.ky / ?) AS BIGINT) AS bky,"
                    "       min(f.id::VARCHAR), min(f.name), avg(c.population),"
                    "       ST_Transform(ST_Union_Agg(f.geometry), ?, 'EPSG:3857',"
                    "                    always_xy := true)"
                    " FROM curated.grid_cell_block c"
                    " JOIN curated.feature f ON f.id = c.feature_id"
                    " WHERE c.pyramid_key = ?"
                    " GROUP BY bkx, bky",
                    [pyramid_key, z, divisor, divisor, src_crs, pyramid_key],
                )
            for table in ("grid_cell_block", "grid_block"):
                self._con.execute(
                    f"DELETE FROM curated.{table} WHERE pyramid_key <> ?",
                    [pyramid_key],
                )
            cells = self._con.execute(
                "SELECT count(*) FROM curated.grid_cell_block WHERE pyramid_key = ?",
                [pyramid_key],
            ).fetchone()
            blocks = self._con.execute(
                "SELECT count(*) FROM curated.grid_block WHERE pyramid_key = ?",
                [pyramid_key],
            ).fetchone()
        return GridPyramidBuild(
            cells=int(cells[0]) if cells else 0, blocks=int(blocks[0]) if blocks else 0
        )

    def grid_block_rows(self, *, pyramid_key: str, z: int) -> list[GridBlock]:
        rows = self._con.execute(
            "SELECT z, kx, ky, id, name, population_total FROM curated.grid_block "
            "WHERE pyramid_key = ? AND z = ? ORDER BY kx, ky",
            [pyramid_key, z],
        ).fetchall()
        return [
            GridBlock(int(r[0]), int(r[1]), int(r[2]), r[3], r[4], r[5]) for r in rows
        ]

    #: Ceiling on how many indicator columns get baked into one layer.
    #: Measured on London: 13 columns produced a 473 KB worst tile against the
    #: 500 KB budget, so there is not much headroom left above this. Exceeding
    #: it is logged, never silent — a metric missing from the tiles would fall
    #: back to feature-state and reintroduce the stall it exists to avoid.
    MAX_BAKED_INDICATORS = 24

    def baked_result_set_ids(self, slugs: tuple[str, ...]) -> dict[str, list[str]]:
        """Current succeeded baseline result_set ids per baked slug — the bake
        key. Sorted rows; any supersession changes the mapping."""
        if not slugs:
            return {}
        placeholders = ",".join("?" for _ in slugs)
        rows = self._con.execute(
            "SELECT indicator_slug, id::VARCHAR "
            "FROM serving.indicator_result_set_v "
            f"WHERE scenario_id IS NULL AND indicator_slug IN ({placeholders}) "
            "ORDER BY 1, 2",
            list(slugs),
        ).fetchall()
        out: dict[str, list[str]] = {}
        for slug, set_id in rows:
            out.setdefault(str(slug), []).append(str(set_id))
        return out

    def baked_indicator_slugs(self, type_slug: str) -> tuple[str, ...]:
        """Current baseline indicator slugs carrying numeric values for a layer.

        Ordered by slug so a rebuild of unchanged data produces byte-identical
        tiles; `?v=` cache-busting is the manifest's job, not accidental churn.
        """
        rows = self._con.execute(
            "SELECT DISTINCT v.indicator_slug "
            "FROM serving.indicator_result_current_v v "
            "JOIN curated.feature f ON f.id = v.feature_id "
            "WHERE v.scenario_id IS NULL AND f.is_current = TRUE "
            "AND f.type_slug = ? AND v.value_numeric IS NOT NULL "
            "ORDER BY 1",
            [type_slug],
        ).fetchall()
        slugs: list[str] = [str(r[0]) for r in rows if _IDENT_RE.match(str(r[0]))]
        if len(slugs) > self.MAX_BAKED_INDICATORS:
            _log.warning(
                "layer %s has %d bakeable indicators; baking the first %d "
                "(the rest keep the feature-state path)",
                type_slug,
                len(slugs),
                self.MAX_BAKED_INDICATORS,
            )
            slugs = slugs[: self.MAX_BAKED_INDICATORS]
        return tuple(slugs)

    def _pop_weighted_slugs(self, slugs: tuple[str, ...]) -> frozenset[str]:
        """Which of ``slugs`` declare ``aggregation_method = 'weighted_mean'``.

        Overview blocks must average those over RESIDENTS, not cells —
        otherwise empty industrial land drags the zoomed-out picture away
        from the published population-weighted metrics. Keyed by the
        declaration on the indicator itself (the decorator field documents
        the semantics), so a new indicator opts in where it is defined. The
        base table, not the ``status='active'`` serving view: a
        deprecated-but-still-baked slug must keep its weighting.
        """
        if not slugs:
            return frozenset()
        slug_ph = ", ".join("?" for _ in slugs)
        rows = self._con.execute(
            "SELECT slug FROM curated.indicator_definition "
            f"WHERE slug IN ({slug_ph}) AND aggregation_method = 'weighted_mean'",
            [*slugs],
        ).fetchall()
        return frozenset(str(r[0]) for r in rows)

    def _layer_projection(
        self,
        type_slug: str,
        include_observation: str | None,
        include_indicators: tuple[str, ...],
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> _LayerProjection:
        """The SELECT scaffolding both layer exports share.

        Identifier validation lives here rather than at each call site because
        both the observation attribute and the indicator slugs reach SQL by
        interpolation — they name columns, which cannot be parameters.
        """
        for slug in include_indicators:
            if not _IDENT_RE.match(slug):
                raise ValueError(f"invalid indicator slug: {slug!r}")

        # Indicator values come from the results plane, not `curated.observation`
        # — different table, different lifecycle. `scenario_id IS NULL` pins the
        # baseline; the serving view already filters to `status = 'ok'`.
        ind_cte = ind_join = ind_native = ind_member = ind_agg = ""
        ind_params: tuple[list[str], ...] = ()
        if include_indicators:
            pivot = "".join(
                f", max(CASE WHEN v.indicator_slug = '{slug}' "
                f"THEN v.value_numeric END) AS {slug}"
                for slug in include_indicators
            )
            slug_list = ", ".join(f"'{slug}'" for slug in include_indicators)
            # Grouped by feature_id ALONE and filtered to the requested slugs:
            # grouping by geometry makes DuckDB hash every polygon, and an
            # unfiltered join drags in every result row to build one column.
            ind_cte = (
                "WITH ind AS (SELECT v.feature_id AS ind_feature_id"
                + pivot
                + " FROM serving.indicator_result_current_v v"
                f" WHERE v.scenario_id IS NULL AND v.indicator_slug IN ({slug_list})"
                + (
                    " AND v.feature_id IN (SELECT unnest(?::UUID[]))"
                    if indicator_scope is not None
                    else ""
                )
                + " GROUP BY v.feature_id) "
            )
            if indicator_scope is not None:
                ind_params = ([str(fid) for fid in indicator_scope],)
            ind_join = " LEFT JOIN ind ON ind.ind_feature_id = f.id"
            ind_native = "".join(f", ind.{slug}" for slug in include_indicators)
            ind_member = "".join(
                f", ind.{slug} AS {slug}" for slug in include_indicators
            )
            # avg(), like the observation below: block values must stay on the
            # native per-feature scale the manifest's percentiles came from.
            ind_agg = "".join(f", avg({slug}) AS {slug}" for slug in include_indicators)

        obs_join = obs_field = ""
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
            obs_params.append(include_observation)

        return _LayerProjection(
            obs_join=obs_join,
            obs_field=obs_field,
            obs_params=tuple(obs_params),
            ind_cte=ind_cte,
            ind_join=ind_join,
            ind_native=ind_native,
            ind_member=ind_member,
            ind_agg=ind_agg,
            ind_params=ind_params,
            src_crs=layer_geometry_crs(self._con, type_slug),
        )

    def export_layer_geoparquet(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> None:
        """Stream a layer to EPSG:4326 WKB GeoParquet. See the port docstring.

        The `geo` metadata is written explicitly through COPY's `KV_METADATA`
        rather than left to duckdb-spatial's own parquet writer, so the file
        is valid GeoParquet by construction and stays valid across engine
        upgrades. The geometry column lands as physical WKB binary either way;
        the metadata is what makes a reader type it as geometry.
        """
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError(output_path)
        if type_slug == "network":
            raise ValueError(
                "network is not exported to GeoParquet: its geometry already "
                "lives in an immutable GeoParquet artifact, which a snapshot "
                "references rather than copies"
            )

        p = self._layer_projection(
            type_slug, include_observation, include_indicators, indicator_scope
        )
        sql = (
            "COPY ("
            + p.ind_cte
            + 'SELECT f.id::VARCHAR AS id, f.name AS "name"'
            + p.obs_field
            + p.ind_native
            + ", ST_Transform(f.geometry, ?, 'EPSG:4326', "
            "always_xy := true) AS geometry "
            "FROM curated.feature f"
            + p.obs_join
            + p.ind_join
            + " WHERE f.is_current = TRUE AND f.type_slug = ?"
            " ORDER BY id"
            ") TO ? WITH (FORMAT PARQUET, COMPRESSION zstd, "
            f"ROW_GROUP_SIZE {PARQUET_ROW_GROUP_SIZE}, KV_METADATA {{geo: ?}})"
        )
        # Destination binds FIRST, before the SELECT body's own parameters —
        # the same COPY quirk `network_flatgeobuf_from_parquet` documents.
        self._con.execute(
            sql,
            [
                str(output_path),
                *p.ind_params,
                p.src_crs,
                *p.obs_params,
                type_slug,
                geo_metadata_json(),
            ],
        )

    def export_layer_flatgeobuf(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> None:
        """Stream a layer from DuckDB/GeoParquet to EPSG:4326 FlatGeobuf.

        ``include_indicators`` bakes each named indicator's current baseline
        value onto the feature as its own attribute. That is what lets the
        choropleth paint from ``["get", slug]`` instead of MapLibre
        feature-state: measured on London (365,175 cells), a zoom sequence
        costs 946 ms with zero feature-state keys against 7,892 ms with one
        key per cell, because every state change rebuilds per-vertex paint
        arrays on every cached tile (maplibre-gl-js#6633).

        Baking N metrics is ONE build, not N: 13 columns measured at 7.8 s of
        tippecanoe against 5.6 s for one, and a 473 KB worst tile against the
        500 KB budget. The per-metric-archive shape that was priced at ~52 s
        per metric is not what this does.
        """
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError(output_path)

        if type_slug == "network":
            source = self._network_source()
            if source is None:
                raise NotFoundError("network source artifact is not available")
            edges_path, target_crs, geom_expr = source
            network_flatgeobuf_from_parquet(
                self._con,
                edges_path=edges_path,
                target_crs=target_crs,
                geom_expr=geom_expr,
                output_path=output_path,
            )
            return

        p = self._layer_projection(
            type_slug, include_observation, include_indicators, indicator_scope
        )
        sql = (
            "COPY ("
            + p.ind_cte
            + 'SELECT f.id::VARCHAR AS id, f.name AS "name"'
            + p.obs_field
            + p.ind_native
            + ", ST_Transform(f.geometry, ?, 'EPSG:4326', "
            "always_xy := true) AS geometry "
            "FROM curated.feature f"
            + p.obs_join
            + p.ind_join
            + " WHERE f.is_current = TRUE AND f.type_slug = ?"
            ") TO ? WITH (FORMAT GDAL, DRIVER 'FlatGeobuf', SRS 'EPSG:4326')"
        )
        self._con.execute(
            sql,
            [str(output_path), *p.ind_params, p.src_crs, *p.obs_params, type_slug],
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
        """Each overview level straight from the features, one COPY per level.

        See the port for the representation. Every level re-reads and
        re-aggregates the features; the PostgreSQL edition builds each level
        from the one below instead, because there that re-read was most of a
        London publication."""
        if type_slug == "network":
            raise ValueError("overview levels are not supported for network")
        block = float(finest_block_m)
        if not block > 0:
            raise ValueError(f"finest_block_m must be positive: {block!r}")
        for output_path in output_paths:
            if output_path.exists():
                raise FileExistsError(output_path)
        for level, output_path in enumerate(output_paths):
            output_path.parent.mkdir(parents=True, exist_ok=True)
            self._export_overview_level(
                type_slug=type_slug,
                output_path=output_path,
                include_observation=include_observation,
                include_indicators=include_indicators,
                indicator_scope=indicator_scope,
                block=block * 2**level,
            )

    def _export_overview_level(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None,
        include_indicators: tuple[str, ...],
        indicator_scope: Collection[FeatureId] | None,
        block: float,
    ) -> None:
        # Overview aggregation: group members by the Web-Mercator block their
        # centroid falls in, union the geometry (coverage-exact), keep one
        # member's identity (a REAL feature id — the client's feature-state
        # value join and hover must keep resolving), and average the
        # observation so it stays on the native per-feature scale that the
        # manifest's global percentiles were computed from.
        p = self._layer_projection(
            type_slug, include_observation, include_indicators, indicator_scope
        )
        obs_join, params = p.obs_join, list(p.obs_params)
        ind_params = list(p.ind_params)
        ind_cte, ind_join = p.ind_cte, p.ind_join
        ind_member, ind_agg = p.ind_member, p.ind_agg
        src_crs = p.src_crs
        agg_obs = (
            f", avg(obs_value) AS {include_observation}"
            if include_observation is not None
            else ""
        )
        member_obs = ", o.value_numeric AS obs_value" if include_observation else ""
        # Population-share indicators aggregate over residents at overview
        # zooms. Gated on THIS observation being population_total: the weight
        # reads the member CTE's obs_value column, which only exists (and only
        # means population) under that observation.
        if include_indicators and include_observation == "population_total":
            weighted = self._pop_weighted_slugs(include_indicators)
            if weighted:
                ind_agg = "".join(
                    pop_weighted_block_agg_sql(slug)
                    if slug in weighted
                    else f", avg({slug}) AS {slug}"
                    for slug in include_indicators
                )
        sql = (
            "COPY ("
            # `ind` must be declared before `member` in the same WITH chain,
            # because `member` selects from it. `ind_cte` already ends with its
            # own closing paren, so chaining is a comma — not surgery on it.
            + (ind_cte.rstrip() + ", " if ind_cte else "WITH ")
            + "member AS ("
            "SELECT f.id::VARCHAR AS id, f.name AS name"
            + member_obs
            + ind_member
            + ", f.geometry AS geometry"
            ", ST_Centroid(ST_Transform(f.geometry, ?, 'EPSG:3857', "
            "always_xy := true)) AS ctr "
            "FROM curated.feature f"
            + obs_join
            + ind_join
            + " WHERE f.is_current = TRUE AND f.type_slug = ?"
            ") "
            'SELECT min(id) AS id, min(name) AS "name"'
            + agg_obs
            + ind_agg
            + ", ST_Transform(ST_Union_Agg(geometry), ?, 'EPSG:4326', "
            "always_xy := true) AS geometry "
            "FROM member "
            f"GROUP BY floor(ST_X(ctr) / {block!r}), floor(ST_Y(ctr) / {block!r})"
            ") TO ? WITH (FORMAT GDAL, DRIVER 'FlatGeobuf', SRS 'EPSG:4326')"
        )
        self._con.execute(
            sql,
            [
                str(output_path),
                *ind_params,
                src_crs,
                *params,
                type_slug,
                src_crs,
            ],
        )

    def _network_source(self) -> tuple[Path, str, str] | None:
        """Resolve the network GeoParquet path, CRS, and geometry SQL."""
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
        edges_path = Path(str(attrs.get("edges_path") or ""))
        if not edges_path.is_file():
            raise NotFoundError(
                f"network edges artifact missing on disk: {edges_path}",
                context={"edges_path": str(edges_path)},
            )
        target_crs = str(attrs.get("target_crs") or "EPSG:3857")
        geom_expr = parquet_geometry_expr(self._con, edges_path)
        if geom_expr is None:
            return None
        return edges_path, target_crs, geom_expr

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
        """MVT for the pedestrian network. Edges are NOT curated.feature rows —
        they live in the ``network`` sentinel's on-disk GeoParquet
        (``edges_path``) in the project's metric ``target_crs``. Everything
        (sentinel lookup + parquet read + MVT) runs through ``self._con`` (a
        ``ThreadSafeConnection``), so concurrent tile reads are safe.

        Both GeoParquet encodings are handled: GeoArrow LineString reads as a
        ``STRUCT(x,y)[]`` (rebuilt via ``ST_MakeLine``); the WKB fallback reads
        as a native ``GEOMETRY``.
        """
        source = self._network_source()
        if source is None:
            return None
        edges_path, target_crs, geom_expr = source
        return network_tile_from_parquet(
            self._con,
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


__all__ = [
    "DuckdbTileReader",
    "network_flatgeobuf_from_parquet",
    "scratch_spatial_connection",
    "network_tile_from_parquet",
    "parquet_geometry_expr",
]
