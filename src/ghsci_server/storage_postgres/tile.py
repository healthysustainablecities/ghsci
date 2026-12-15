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
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pyarrow as pa
from pyogrio.raw import write_arrow

from ghsci.spatial.geoparquet import GEOMETRY_COLUMN, layer_file_metadata
from ghsci.storage.errors import NotFoundError, TileReadTimeout
from ghsci.storage.ids import ProjectId, ScenarioId
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._layer_crs import crs_srid as _srid
from ghsci_server.storage_postgres._layer_crs import layer_geometry_crs
from ghsci_server.storage_postgres._parquet_stream import FETCH_BATCH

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

# A choropleth observation's current value, joined onto ``feature f``; binds
# the attribute key.
_OBS_JOIN = (
    " LEFT JOIN observation o "
    "ON o.project_id = f.project_id AND o.feature_id = f.id "
    "AND o.is_current AND o.quality_flag != 'null' "
    "AND o.attribute_key = %s"
)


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
        obs_params: list[Any] = []
        if include_observation is not None:
            if not _IDENT_RE.match(include_observation):
                raise ValueError(
                    f"invalid observation attribute: {include_observation!r}"
                )
            obs_join = _OBS_JOIN
            obs_field = f", o.value_numeric AS {include_observation}"
            obs_params = [include_observation]

        from ghsci.spatial.pmtiles import MAX_DYNAMIC_TILE_FEATURES

        src_srid = _srid(self._layer_crs(type_slug))
        # The intersect runs in the stored geometry's own CRS, so the GiST
        # index drives it; the envelope is transformed INTO that CRS. Its
        # `margin` widens the intersect by the tile's buffer fraction — the
        # pg_tileserv convention — so a feature entering only the buffer ring
        # still renders instead of popping at the tile edge.
        margin = float(buffer) / float(extent)
        sql = (
            "WITH src AS ("
            "SELECT ST_AsMVTGeom("
            "         ST_Transform(f.geometry, 3857),"
            "          ST_TileEnvelope(%s, %s, %s), %s, %s, true) AS geom,"
            "       f.id::text AS id, f.name AS name"
            + obs_field
            + " FROM feature f"
            + obs_join
            + " WHERE f.project_id = %s AND f.is_current AND f.type_slug = %s"
            "  AND f.geometry && ST_Transform(ST_TileEnvelope(%s, %s, %s,"
            "      margin => %s), %s)"
            # Deterministic, spatially unbiased sampling, as on the
            # baseline: a hash of the id samples the tile evenly.
            "  ORDER BY hashtextextended(f.id::text, 0) LIMIT %s"
            ") "
            "SELECT ST_AsMVT(src.*, %s, %s, 'geom') AS tile, COUNT(*) AS nfeat "
            "FROM src WHERE geom IS NOT NULL"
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
            type_slug,
            extent,
        ]
        timeout_ms = self._connections.tile_statement_timeout_ms
        try:
            with self._connections.connection() as conn, conn.transaction():
                if timeout_ms:
                    # Transaction-local: reverts at commit or rollback, so the
                    # pooled session keeps its own setting. The route is the
                    # only caller and never runs inside a unit of work, where
                    # the setting would last to the outer commit. A utility
                    # SET cannot take a bind parameter; set_config can.
                    conn.execute(
                        "SELECT set_config('statement_timeout', %s, true)",
                        (str(timeout_ms),),
                    )
                row = conn.execute(sql, params).fetchone()
        except psycopg.errors.QueryCanceled as error:
            if "statement timeout" not in str(error):
                raise
            raise TileReadTimeout(
                f"tile {type_slug}/{z}/{x}/{y} exceeded {timeout_ms} ms",
                context={"type_slug": type_slug, "z": z, "x": x, "y": y},
            ) from error
        if row is None or not row[1]:
            return None
        blob = row[0]
        return bytes(blob) if blob is not None else None

    # -- FlatGeobuf export --------------------------------------------

    def export_layer_flatgeobuf(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
    ) -> None:
        """Stream a current baseline layer to EPSG:4326 FlatGeobuf.

        PostGIS has no FlatGeobuf writer, so the work splits along what
        each engine owns — the way the standard ogr2ogr-from-PostGIS
        pipeline splits it: Postgres does ALL the relational and spatial
        work (the observation join, the CRS transform) and returns pure
        columns with EPSG:4326 WKB; GDAL — via pyogrio, the binding the project already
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

        if include_observation is not None and not _IDENT_RE.match(include_observation):
            raise ValueError(f"invalid observation attribute: {include_observation!r}")

        src_srid = _srid(self._layer_crs(type_slug))
        columns, sql, params = self._export_sql(
            type_slug=type_slug,
            src_srid=src_srid,
            include_observation=include_observation,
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

    def _export_sql(
        self,
        *,
        type_slug: str,
        src_srid: int,
        include_observation: str | None,
        include_attributes: tuple[str, ...] = (),
    ) -> tuple[list[str], str, list[Any]]:
        """One Postgres query returning the export's attribute columns plus
        EPSG:4326 WKB — as (columns, sql, params), UNEXECUTED, so both
        exporters can feed it to a server-side cursor and stream instead of
        materialising the layer. Identifiers are pre-validated by the caller."""
        obs_join = ""
        params: list[Any] = []
        if include_observation is not None:
            obs_join = _OBS_JOIN
            params.append(include_observation)
        columns = ["id", "name"]
        if include_observation is not None:
            columns.append(include_observation)
        columns.extend(include_attributes)
        columns.append("wkb")
        sql = (
            "SELECT f.id::text AS id, f.name AS name"
            + (
                f", o.value_numeric AS {include_observation}"
                if include_observation is not None
                else ""
            )
            # validated names: each key's value as JSON text, as DuckDB writes it
            + "".join(
                f", (f.attributes_json -> '{key}')::text AS {key}"
                for key in include_attributes
            )
            + ", ST_AsBinary(ST_Transform(f.geometry, 4326)) AS wkb"
            + " FROM feature f"
            + obs_join
            + " WHERE f.project_id = %s AND f.is_current AND f.type_slug = %s"
            # Ordered by the id's TEXT form, the DuckDB export's `f.id::VARCHAR`.
            # The GeoParquet writer re-orders by Hilbert index and breaks ties
            # on this same text, so both editions emit one row sequence.
            + " ORDER BY id"
        )
        params.extend([self._project_id, type_slug])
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
