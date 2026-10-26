"""Bounded-memory DuckDB adapter for minimal OSM PBF network tables."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb
import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmNetworkReadStats,
    OsmPbfNetworkReader,
    RawDirectedNetwork,
)

_SAFE_TAG_KEY = re.compile(r"^[A-Za-z0-9_.:-]+$")
_ONEWAY_VALUES = frozenset({"yes", "true", "1", "-1", "reverse", "T", "F"})
_REVERSED_ONEWAY_VALUES = frozenset({"-1", "reverse", "T"})
_TEMP_BASELINE_BYTES = 256 * 1024 * 1024
_TEMP_BYTES_PER_PBF_BYTE = 20
"""Spill rises as the memory limit falls, so this is sized for the floor.

Measured against a 387 MB PBF over a region-wide AOI: 18x at the 768 MiB
floor, 11x at the 4 GiB ceiling. The guard covers the worst case a host can
be configured into, with headroom for peak over final on-disk size.
"""

_MEMORY_FLOOR_MIB = 768
_MEMORY_CEILING_MIB = 4096
_MIB_PER_THREAD = 128
_MIN_MIB_PER_THREAD = 64


def _host_memory_limit_mib() -> int:
    """Scale the working set with the host, because DuckDB's own use scales.

    A fixed 768 MiB was sized against small AOIs on a small machine. DuckDB
    partitions hash joins and window operators per thread, so the working set
    a query cannot spill grows with the core count: the same metro-scale AOI
    that completes on 16 threads runs out of memory on 32 and again on 64.
    A cap chosen without reference to the box therefore fails on the big ones,
    which are exactly where the large cities get built.

    The ceiling matches ``PRAGMA memory_limit`` in ``storage/duckdb/connection``
    and stays far inside ``executor.worker_memory_limit_bytes``, which is the
    budget this reader is actually spending — it is in-process, so what DuckDB
    holds is worker RSS.
    """

    return max(
        _MEMORY_FLOOR_MIB,
        min(_MEMORY_CEILING_MIB, (os.cpu_count() or 1) * _MIB_PER_THREAD),
    )


def _configure_session(
    connection: duckdb.DuckDBPyConnection,
    *,
    memory_limit_mib: int,
    spill_dir: str,
) -> None:
    """Bound the working set, the fan-out, and where the overflow goes."""

    connection.execute(f"SET memory_limit = '{memory_limit_mib} MiB'")
    # A thread whose share of the limit is too small cannot even allocate its
    # partition of a hash join, and DuckDB reports that as running out of
    # memory rather than as over-parallelism. Bound the fan-out by the budget.
    connection.execute(
        "SET threads = ?", [max(1, memory_limit_mib // _MIN_MIB_PER_THREAD)]
    )
    # Every result this reader takes back to Python carries an explicit total
    # ORDER BY (``id``; ``source_order, position``), so nothing depends on scan
    # order — and preserving it is what makes the large intermediates
    # unspillable. Without this the metro-scale AOIs run out of memory.
    connection.execute("SET preserve_insertion_order = false")
    connection.execute("SET temp_directory = ?", [spill_dir])


class OsmPbfNetworkReadError(ValueError):
    """The PBF cannot produce a complete network table set."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def _tag_expression(key: str) -> str:
    if not _SAFE_TAG_KEY.fullmatch(key):
        raise OsmPbfNetworkReadError(
            f"Unsafe OSM tag key in network profile: {key!r}.",
            error_code="osm_network_profile_invalid",
        )
    return f"tags['{key}']"


def _profile_predicate(spec: OsmNetworkReadSpec) -> tuple[str, list[str]]:
    clauses = [f"{_tag_expression(key)} IS NOT NULL" for key in spec.required_tags]
    parameters: list[str] = []
    for rule in spec.exclusions:
        try:
            re.compile(rule.pattern)
        except re.error as exc:
            raise OsmPbfNetworkReadError(
                f"Invalid regular expression for OSM tag {rule.key!r}.",
                error_code="osm_network_profile_invalid",
            ) from exc
        clauses.append(
            f"NOT regexp_matches(coalesce({_tag_expression(rule.key)}, ''), ?)"
        )
        parameters.append(rule.pattern)
    if not clauses:
        raise OsmPbfNetworkReadError(
            "Network profile has no required tags or exclusions.",
            error_code="osm_network_profile_invalid",
        )
    return " AND ".join(clauses), parameters


@contextmanager
def _temporary_spill_directory(parent: Path | None) -> Iterator[str]:
    try:
        with tempfile.TemporaryDirectory(
            prefix="ghsci-network-duckdb-", dir=parent
        ) as spill_dir:
            yield spill_dir
    except OSError as exc:
        raise OsmPbfNetworkReadError(
            "Columnar network temporary storage is unavailable.",
            error_code="columnar_temp_storage_unavailable",
        ) from exc


class DuckDbOsmPbfNetworkReader(OsmPbfNetworkReader):
    """Decode/filter one PBF scan with a bounded DuckDB working set."""

    def __init__(
        self,
        *,
        memory_limit_mib: int | None = None,
        temp_parent: Path | None = None,
        minimum_temp_free_bytes: int = _TEMP_BASELINE_BYTES,
    ) -> None:
        if memory_limit_mib is None:
            memory_limit_mib = _host_memory_limit_mib()
        if memory_limit_mib < 256:  # noqa: PLR2004
            raise ValueError("memory_limit_mib must be at least 256")
        self._memory_limit_mib = memory_limit_mib
        self._temp_parent = temp_parent
        if minimum_temp_free_bytes < 0:
            raise ValueError("minimum_temp_free_bytes cannot be negative")
        self._minimum_temp_free_bytes = minimum_temp_free_bytes

    def read(
        self,
        *,
        pbf_path: Path,
        guarded_polygon: Any,
        spec: OsmNetworkReadSpec,
    ) -> RawDirectedNetwork:
        if not pbf_path.is_file():
            raise OsmPbfNetworkReadError(
                f"OSM PBF does not exist: {pbf_path!s}.",
                error_code="osm_prepared_artifact_missing",
            )
        predicate, predicate_params = _profile_predicate(spec)
        bounds = tuple(float(value) for value in guarded_polygon.bounds)
        if self._temp_parent is not None:
            try:
                self._temp_parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise OsmPbfNetworkReadError(
                    "Columnar network temporary storage cannot be created.",
                    error_code="columnar_temp_storage_unavailable",
                ) from exc
        temp_root = self._temp_parent or Path(tempfile.gettempdir())
        try:
            free_bytes = shutil.disk_usage(temp_root).free
        except OSError as exc:
            raise OsmPbfNetworkReadError(
                "Columnar network temporary storage capacity cannot be inspected.",
                error_code="columnar_temp_storage_unavailable",
            ) from exc
        required_temp_bytes = max(
            self._minimum_temp_free_bytes,
            pbf_path.stat().st_size * _TEMP_BYTES_PER_PBF_BYTE + _TEMP_BASELINE_BYTES,
        )
        if free_bytes < required_temp_bytes:
            raise OsmPbfNetworkReadError(
                "Columnar network temporary storage has insufficient free space: "
                f"requires at least {required_temp_bytes} bytes, found "
                f"{free_bytes} bytes.",
                error_code="columnar_temp_storage_exhausted",
            )

        with _temporary_spill_directory(self._temp_parent) as spill_dir:
            connection = duckdb.connect()
            try:
                try:
                    _configure_session(
                        connection,
                        memory_limit_mib=self._memory_limit_mib,
                        spill_dir=spill_dir,
                    )
                    # INSTALL is a no-op once cached. Without it, the first build
                    # after a DuckDB upgrade finds no extension for the new version.
                    connection.execute("INSTALL spatial")
                    connection.execute("LOAD spatial")
                except (duckdb.IOException, duckdb.CatalogException) as exc:
                    raise OsmPbfNetworkReadError(
                        "DuckDB spatial support is unavailable for the columnar "
                        "network builder.",
                        error_code="columnar_backend_unavailable",
                    ) from exc
                try:
                    connection.execute(
                        "CREATE TEMP TABLE raw_osm AS SELECT * FROM ST_ReadOSM(?)",
                        [str(pbf_path)],
                    )
                except (
                    duckdb.IOException,
                    duckdb.InvalidInputException,
                    duckdb.ParserException,
                ) as exc:
                    raise OsmPbfNetworkReadError(
                        f"OSM PBF cannot be decoded: {pbf_path!s}.",
                        error_code="osm_pbf_invalid",
                    ) from exc
                connection.execute(
                    """
                    CREATE TEMP TABLE seed_nodes AS
                    SELECT id FROM raw_osm
                    WHERE kind = 'node'
                      AND lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?
                    """,
                    [bounds[0], bounds[2], bounds[1], bounds[3]],
                )
                connection.execute(
                    f"""
                    CREATE TEMP TABLE qualifying_ways AS
                    SELECT
                        row_number() OVER (ORDER BY id) AS source_order,
                        id,
                        refs,
                        tags
                    FROM raw_osm
                    WHERE kind = 'way' AND {predicate}
                    """,  # noqa: S608 - tag keys pass _SAFE_TAG_KEY
                    predicate_params,
                )
                connection.execute(
                    """
                    CREATE TEMP TABLE selected_way_ids AS
                    SELECT DISTINCT way.id
                    FROM qualifying_ways AS way,
                         UNNEST(way.refs) AS node_ref(id)
                    JOIN seed_nodes AS seed ON seed.id = node_ref.id
                    """
                )
                connection.execute(
                    """
                    CREATE TEMP TABLE selected_node_ids AS
                    SELECT DISTINCT node_ref.id
                    FROM qualifying_ways AS way
                    JOIN selected_way_ids AS selected ON selected.id = way.id,
                         UNNEST(way.refs) AS node_ref(id)
                    """
                )
                missing_row = connection.execute(
                    """
                    SELECT count(*)
                    FROM selected_node_ids AS selected
                    LEFT JOIN raw_osm AS node
                      ON node.kind = 'node' AND node.id = selected.id
                    WHERE node.id IS NULL
                    """
                ).fetchone()
                assert missing_row is not None
                missing_nodes = int(missing_row[0])
                if missing_nodes:
                    raise OsmPbfNetworkReadError(
                        f"OSM network selection has {missing_nodes} missing node "
                        "reference(s).",
                        error_code="osm_incomplete_way_references",
                    )
                connection.execute(
                    """
                    CREATE TEMP TABLE guarded_nodes AS
                    SELECT
                        node.id,
                        round(node.lat, 7) AS lat,
                        round(node.lon, 7) AS lon
                    FROM raw_osm AS node
                    JOIN selected_node_ids AS selected ON selected.id = node.id
                    WHERE node.kind = 'node'
                      AND ST_Intersects(
                            ST_Point(node.lon, node.lat), ST_GeomFromText(?)
                          )
                    """,
                    [guarded_polygon.wkt],
                )
                connection.execute(
                    """
                    CREATE TEMP TABLE forward_edges AS
                    WITH exploded AS (
                        SELECT
                            way.source_order,
                            way.id AS osmid,
                            way.tags,
                            node_ref.id AS node_id,
                            node_ref.ordinality AS position
                        FROM qualifying_ways AS way
                        JOIN selected_way_ids AS selected ON selected.id = way.id,
                             UNNEST(way.refs) WITH ORDINALITY
                               AS node_ref(id, ordinality)
                    ),
                    marked AS (
                        SELECT *,
                            lag(node_id) OVER (
                                PARTITION BY osmid ORDER BY position
                            ) AS previous_node
                        FROM exploded
                    ),
                    deduplicated AS (
                        SELECT * FROM marked
                        WHERE previous_node IS NULL OR previous_node <> node_id
                    ),
                    pairs AS (
                        SELECT
                            source_order,
                            osmid,
                            tags,
                            position,
                            node_id AS u,
                            lead(node_id) OVER (
                                PARTITION BY osmid ORDER BY position
                            ) AS v
                        FROM deduplicated
                    )
                    SELECT
                        pairs.source_order,
                        pairs.position,
                        pairs.u,
                        pairs.v,
                        node_u.lon AS ux,
                        node_u.lat AS uy,
                        node_v.lon AS vx,
                        node_v.lat AS vy,
                        pairs.tags['oneway'] AS oneway,
                        pairs.tags['junction'] AS junction
                    FROM pairs
                    JOIN guarded_nodes AS node_u ON node_u.id = pairs.u
                    JOIN guarded_nodes AS node_v ON node_v.id = pairs.v
                    WHERE pairs.v IS NOT NULL
                    """
                )
                node_frame = connection.execute(
                    "SELECT id, lon, lat FROM guarded_nodes ORDER BY id"
                ).df()
                direction_columns = "" if spec.bidirectional else ", oneway, junction"
                edge_frame = connection.execute(
                    f"""
                    SELECT u, v, ux, uy, vx, vy{direction_columns}
                    FROM forward_edges
                    ORDER BY source_order, position
                    """  # noqa: S608 - constant column choice
                ).df()
                counts = connection.execute(
                    """
                    SELECT
                        (SELECT count(*) FROM raw_osm),
                        (SELECT count(*) FROM selected_way_ids),
                        (SELECT count(*) FROM selected_node_ids),
                        (SELECT count(*) FROM guarded_nodes),
                        (SELECT count(*) FROM forward_edges)
                    """
                ).fetchone()
                spill_bytes = sum(
                    path.stat().st_size
                    for path in Path(spill_dir).rglob("*")
                    if path.is_file()
                )
            except duckdb.OutOfMemoryException as exc:
                raise OsmPbfNetworkReadError(
                    "Columnar network extraction exceeded its DuckDB memory "
                    f"limit of {self._memory_limit_mib} MiB.",
                    error_code="columnar_resource_exhausted",
                ) from exc
            finally:
                connection.close()

        if counts is None or not counts[1] or node_frame.empty or edge_frame.empty:
            raise OsmPbfNetworkReadError(
                "No selected OSM network falls inside the guarded analysis area.",
                error_code="osm_network_graph_empty",
            )
        nodes = gpd.GeoDataFrame(
            node_frame.drop(columns=["lon", "lat"]),
            geometry=gpd.points_from_xy(node_frame["lon"], node_frame["lat"]),
            crs="EPSG:4326",
        )
        if spec.bidirectional:
            physical_incidence = pd.Series(
                np.concatenate(
                    [
                        edge_frame["u"].to_numpy(dtype=np.int64),
                        edge_frame["v"].to_numpy(dtype=np.int64),
                    ]
                )
            ).value_counts(sort=False)
            nodes["street_count"] = (
                physical_incidence.reindex(nodes["id"])
                .fillna(0)
                .to_numpy(dtype=np.int64)
            )
            del node_frame, physical_incidence
            edges = self._directed_edges(edge_frame, bidirectional=True)
        else:
            edges = self._directed_edges(edge_frame, bidirectional=False)
            physical_incidence = self._osmnx_directed_street_counts(edges)
            nodes["street_count"] = (
                physical_incidence.reindex(nodes["id"])
                .fillna(0)
                .to_numpy(dtype=np.int64)
            )
            del node_frame, physical_incidence
        stats = OsmNetworkReadStats(
            source_objects=int(counts[0]),
            selected_ways=int(counts[1]),
            selected_nodes=int(counts[2]),
            guarded_nodes=int(counts[3]),
            forward_segments=int(counts[4]),
            directed_segments=len(edges),
            spill_bytes=spill_bytes,
        )
        return RawDirectedNetwork(nodes=nodes, edges=edges, stats=stats)

    @staticmethod
    def _osmnx_directed_street_counts(edges: Any) -> Any:
        """Match OSMnx's directed-key then undirected-view street semantics.

        MultiDiGraph assigns integer keys independently for each direction.
        ``to_undirected`` subsequently coalesces opposing edges with the same
        key, so an unordered endpoint pair contributes the larger directional
        multiplicity rather than the sum. This observable legacy behavior is
        part of exact compatibility for cycling/driving profiles.
        """

        u = edges["u"].to_numpy(dtype=np.int64)
        v = edges["v"].to_numpy(dtype=np.int64)
        directed = pd.DataFrame(
            {
                "low": np.minimum(u, v),
                "high": np.maximum(u, v),
                "forward": u <= v,
            }
        )
        directional_counts = (
            directed.groupby(["low", "high", "forward"], sort=False)
            .size()
            .groupby(["low", "high"], sort=False)
            .max()
            .rename("count")
            .reset_index()
        )
        incident = pd.concat(
            [
                directional_counts[["low", "count"]].rename(columns={"low": "node"}),
                directional_counts[["high", "count"]].rename(columns={"high": "node"}),
            ],
            ignore_index=True,
        )
        return incident.groupby("node", sort=False)["count"].sum()

    @staticmethod
    def _directed_edges(edge_frame: Any, *, bidirectional: bool) -> Any:
        import osmnx as ox

        count = len(edge_frame)
        coords = np.empty((count * 2, 2), dtype=np.float64)
        coords[0::2, 0] = edge_frame["ux"].to_numpy()
        coords[0::2, 1] = edge_frame["uy"].to_numpy()
        coords[1::2, 0] = edge_frame["vx"].to_numpy()
        coords[1::2, 1] = edge_frame["vy"].to_numpy()
        geometry = np.asarray(
            shapely.linestrings(coords, indices=np.repeat(np.arange(count), 2)),
            dtype=object,
        )
        length = ox.distance.great_circle(
            edge_frame["uy"].to_numpy(),
            edge_frame["ux"].to_numpy(),
            edge_frame["vy"].to_numpy(),
            edge_frame["vx"].to_numpy(),
        )
        u = edge_frame["u"].to_numpy(dtype=np.int64)
        v = edge_frame["v"].to_numpy(dtype=np.int64)
        is_oneway = np.zeros(count, dtype=bool)
        reverse_path = np.zeros(count, dtype=bool)
        if not bidirectional:
            oneway_tag = edge_frame["oneway"].fillna("").to_numpy(dtype=str)
            junction = edge_frame["junction"].fillna("").to_numpy(dtype=str)
            is_oneway = np.isin(oneway_tag, tuple(_ONEWAY_VALUES)) | (
                junction == "roundabout"
            )
            reverse_path = is_oneway & np.isin(
                oneway_tag, tuple(_REVERSED_ONEWAY_VALUES)
            )
        primary_u = np.where(reverse_path, v, u)
        primary_v = np.where(reverse_path, u, v)
        primary_geometry = geometry.copy()
        primary_geometry[reverse_path] = shapely.reverse(primary_geometry[reverse_path])
        reciprocal = ~is_oneway
        directed = gpd.GeoDataFrame(
            {
                "u": np.concatenate([primary_u, primary_v[reciprocal]]),
                "v": np.concatenate([primary_v, primary_u[reciprocal]]),
                "length": np.concatenate([length, length[reciprocal]]),
            },
            geometry=np.concatenate(
                [primary_geometry, shapely.reverse(primary_geometry[reciprocal])]
            ),
            crs="EPSG:4326",
        )
        return directed


__all__ = ["DuckDbOsmPbfNetworkReader", "OsmPbfNetworkReadError"]
