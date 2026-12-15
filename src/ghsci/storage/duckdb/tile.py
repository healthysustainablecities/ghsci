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
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

import duckdb

from ghsci.storage.duckdb._layer_crs import layer_geometry_crs
from ghsci.storage.duckdb._shared import quote_literal
from ghsci.storage.duckdb.connection import _load_spatial
from ghsci.storage.duckdb.geoparquet import write_geoparquet
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ScenarioId

# A SQL-identifier guard for observation attribute_keys that get interpolated
# into MVT struct field names / column aliases (DuckDB can't bind identifiers).
# The keys are trusted registry constants; this is defence-in-depth. ``\Z``, not
# ``$``: ``$`` also matches before a trailing newline.
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*\Z")


class _LayerProjection(NamedTuple):
    """SQL fragments and bind parameters shared by the two layer exports."""

    obs_join: str
    obs_field: str
    obs_params: tuple[str, ...]
    src_crs: str


def scratch_spatial_connection() -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB connection with the spatial extension loaded.

    For callers OUTSIDE this adapter that still need DuckDB's file-format
    reach — the Postgres tile reader serves network tiles from the sentinel's
    GeoParquet through ``network_tile_from_parquet``, and ``import duckdb``
    is (rightly) banned outside this package."""
    con = duckdb.connect(":memory:")
    _load_spatial(con)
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
        return "ST_MakeLine(list_transform(geometry, lambda p: ST_Point(p.x, p.y)))"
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
        f") TO {quote_literal(str(output_path))} "
        "WITH (FORMAT GDAL, DRIVER 'FlatGeobuf', SRS 'EPSG:4326')"
    )
    con.execute(sql, [target_crs, str(edges_path)])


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
        # ``include_observations``). Source CRS of the stored geometry:
        # canonically EPSG:4326, but ``sample_point`` is stored in the network's
        # metric CRS — transform FROM that, or the tile-intersect (UTM metres vs
        # a 4326 envelope) matches nothing and every sample_point tile 204s.
        p = self._layer_projection(type_slug, include_observation)
        obs_join, obs_field, src_crs = p.obs_join, p.obs_field, p.src_crs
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
        # A dynamic tile is capped: unbounded, this path serves every feature in
        # the region — 36.7 MB and 11.7 s for one z8 grid tile on a 1.38M-cell
        # region, measured in production while archives were missing.
        from ghsci.spatial.pmtiles import MAX_DYNAMIC_TILE_FEATURES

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
            # Deterministic and spatially unbiased: ordering by a hash of the id
            # samples the tile evenly, where ORDER BY id would take one corner
            # of the region and call it a map.
            f"  ORDER BY hash(f.id) LIMIT {MAX_DYNAMIC_TILE_FEATURES}"
            ") "
            f"SELECT ST_AsMVT({mvt_struct}, ?, ?, 'geom') "
            "AS tile, COUNT(*) AS nfeat FROM src WHERE mvtgeom IS NOT NULL"
        )
        params: list[Any] = [
            z,
            x,
            y,
            src_crs,
            extent,
            buffer,
            *p.obs_params,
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

    def _layer_projection(
        self, type_slug: str, include_observation: str | None
    ) -> _LayerProjection:
        """The SELECT scaffolding both layer exports share.

        Identifier validation lives here rather than at each call site because
        the observation attribute reaches SQL by interpolation — it names a
        column, which cannot be a parameter.
        """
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
            src_crs=layer_geometry_crs(self._con, type_slug),
        )

    def export_layer_geoparquet(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
        file_metadata: Mapping[str, str] | None = None,
        include_attributes: tuple[str, ...] = (),
    ) -> None:
        """Write a layer as EPSG:4326 GeoParquet. See the port docstring.

        The query is the layer's; ``write_geoparquet`` owns the file: the
        Hilbert order, the native GEOMETRY type and the one ``geo`` key.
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

        for key in include_attributes:
            if not _IDENT_RE.match(key):
                raise ValueError(f"invalid feature attribute: {key!r}")
        p = self._layer_projection(type_slug, include_observation)
        write_geoparquet(
            self._con,
            select_sql=(
                'SELECT f.id::VARCHAR AS id, f.name AS "name"'
                + p.obs_field
                # validated names: each key's value as JSON text
                + "".join(
                    f", json_extract(f.attributes_json, '$.{key}')::VARCHAR AS {key}"
                    for key in include_attributes
                )
                + ", ST_Transform(f.geometry, ?, 'EPSG:4326', "
                "always_xy := true) AS geometry "
                "FROM curated.feature f"
                + p.obs_join
                + " WHERE f.is_current = TRUE AND f.type_slug = ?"
            ),
            params=[p.src_crs, *p.obs_params, type_slug],
            output_path=output_path,
            file_metadata=file_metadata,
        )

    def export_layer_flatgeobuf(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
    ) -> None:
        """Stream a layer from DuckDB/GeoParquet to EPSG:4326 FlatGeobuf."""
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

        p = self._layer_projection(type_slug, include_observation)
        sql = (
            'COPY (SELECT f.id::VARCHAR AS id, f.name AS "name"'
            + p.obs_field
            + ", ST_Transform(f.geometry, ?, 'EPSG:4326', "
            "always_xy := true) AS geometry "
            "FROM curated.feature f"
            + p.obs_join
            + " WHERE f.is_current = TRUE AND f.type_slug = ?"
            f") TO {quote_literal(str(output_path))} "
            "WITH (FORMAT GDAL, DRIVER 'FlatGeobuf', SRS 'EPSG:4326')"
        )
        self._con.execute(sql, [p.src_crs, *p.obs_params, type_slug])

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
