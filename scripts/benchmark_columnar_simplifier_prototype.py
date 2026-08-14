#!/usr/bin/env python3
"""Disposable DuckDB + columnar-simplifier network benchmark.

Requires pyrosm 0.13+ on ``PYTHONPATH``. The script never imports this candidate
from production code and writes only temporary artifacts.
"""

from __future__ import annotations

import argparse
import gc
import json
import platform
import resource
import shutil
import tempfile
import time
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Any

import duckdb  # noqa: TID251 - disposable backend benchmark, not domain code
import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from shapely.geometry import shape

_STAGE_MAX_RSS_MIB: dict[str, float] = {}
ROME_ORACLE_COUNTS = {
    "guarded_raw": {"nodes": 841548, "edges": 1819952},
    "guarded_component": {"nodes": 810453, "edges": 1759684},
    "guarded_simplified": {"nodes": 164796, "edges": 468370},
    "final_truncated": {"nodes": 158630, "edges": 452660},
    "final_component": {"nodes": 158435, "edges": 452352},
}


@contextmanager
def _stage(timings: dict[str, float], name: str):
    started = time.perf_counter()
    try:
        yield
    finally:
        timings[name] = time.perf_counter() - started
        _STAGE_MAX_RSS_MIB[name] = _max_rss_mib()


def _region(path: Path) -> Any:
    payload = json.loads(path.read_text())
    if isinstance(payload, list):
        return shape(payload[0]["geojson"])
    if payload.get("type") == "FeatureCollection":
        return shapely.union_all(
            [shape(feature["geometry"]) for feature in payload["features"]]
        )
    if payload.get("type") == "Feature":
        return shape(payload["geometry"])
    return shape(payload)


def _profile_sql(profile: Any) -> tuple[str, list[str]]:
    clauses = [f"tags['{key}'] IS NOT NULL" for key in profile.required_tags]
    params: list[str] = []
    for rule in profile.exclusions:
        clauses.append(f"NOT regexp_matches(coalesce(tags['{rule.key}'], ''), ?)")
        params.append(rule.pattern)
    return " AND ".join(clauses), params


def _extract_tables(
    *, pbf: Path, guarded_polygon: Any, profile: Any, timings: dict[str, float]
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, dict[str, int]]:
    predicate, predicate_params = _profile_sql(profile)
    bounds = tuple(float(value) for value in guarded_polygon.bounds)
    connection = duckdb.connect()
    spill = tempfile.TemporaryDirectory(prefix="ghsci-network-duckdb-")
    connection.execute("SET memory_limit = '768 MiB'")
    connection.execute("SET temp_directory = ?", [spill.name])
    connection.execute("LOAD spatial")
    try:
        with _stage(timings, "pbf_decode"):
            connection.execute(
                "CREATE TEMP TABLE raw_osm AS SELECT * FROM ST_ReadOSM(?)", [str(pbf)]
            )
        with _stage(timings, "select_and_filter"):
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
                SELECT row_number() OVER (ORDER BY id) AS source_order, id, refs, tags
                FROM raw_osm
                WHERE kind = 'way' AND {predicate}
                """,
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
            connection.execute(
                """
                CREATE TEMP TABLE guarded_nodes AS
                -- libosmium's canonical XML representation writes OSM's
                -- nanodegree coordinates with 7 decimal places. Normalize the
                -- direct decoder to that exact value so nodes digitized on an
                -- administrative boundary retain identical predicates.
                SELECT
                    node.id,
                    round(node.lat, 7) AS lat,
                    round(node.lon, 7) AS lon,
                    node.tags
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
                         UNNEST(way.refs) WITH ORDINALITY AS node_ref(id, ordinality)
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
                    pairs.osmid,
                    pairs.tags,
                    pairs.u,
                    pairs.v,
                    node_u.lon AS ux,
                    node_u.lat AS uy,
                    node_v.lon AS vx,
                    node_v.lat AS vy
                FROM pairs
                JOIN guarded_nodes AS node_u ON node_u.id = pairs.u
                JOIN guarded_nodes AS node_v ON node_v.id = pairs.v
                WHERE pairs.v IS NOT NULL
                """
            )

        with _stage(timings, "arrow_export"):
            node_frame = connection.execute(
                """
                SELECT id, lon, lat
                FROM guarded_nodes ORDER BY id
                """
            ).df()
            edge_frame = connection.execute(
                """
                SELECT
                    u,
                    v,
                    ux,
                    uy,
                    vx,
                    vy
                FROM forward_edges
                ORDER BY source_order, position
                """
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
    finally:
        connection.close()
        spill.cleanup()

    with _stage(timings, "geometry_and_direction"):
        nodes = gpd.GeoDataFrame(
            node_frame.drop(columns=["lon", "lat"]),
            geometry=gpd.points_from_xy(node_frame["lon"], node_frame["lat"]),
            crs="EPSG:4326",
        )
        n_forward = len(edge_frame)
        coords = np.empty((n_forward * 2, 2), dtype=np.float64)
        coords[0::2, 0] = edge_frame["ux"].to_numpy()
        coords[0::2, 1] = edge_frame["uy"].to_numpy()
        coords[1::2, 0] = edge_frame["vx"].to_numpy()
        coords[1::2, 1] = edge_frame["vy"].to_numpy()
        geometry = shapely.linestrings(
            coords, indices=np.repeat(np.arange(n_forward), 2)
        )
        import osmnx as ox

        forward_length = ox.distance.great_circle(
            edge_frame["uy"].to_numpy(),
            edge_frame["ux"].to_numpy(),
            edge_frame["vy"].to_numpy(),
            edge_frame["vx"].to_numpy(),
        )
        u = edge_frame["u"].to_numpy(dtype=np.int64)
        v = edge_frame["v"].to_numpy(dtype=np.int64)
        directed = gpd.GeoDataFrame(
            {
                "u": np.concatenate([u, v]),
                "v": np.concatenate([v, u]),
                "length": np.concatenate([forward_length, forward_length]),
            },
            geometry=np.concatenate([geometry, geometry]),
            crs="EPSG:4326",
        )

    assert counts is not None
    summary = {
        "raw_objects": int(counts[0]),
        "selected_ways": int(counts[1]),
        "selected_nodes": int(counts[2]),
        "guarded_nodes": int(counts[3]),
        "forward_edges": int(counts[4]),
        "directed_edges": len(directed),
    }
    return nodes, directed, summary


def _largest_component(
    nodes: gpd.GeoDataFrame, edges: gpd.GeoDataFrame
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    node_ids = nodes["id"].to_numpy()
    node_index = pd.Series(np.arange(len(node_ids), dtype=np.int64), index=node_ids)
    u = node_index.reindex(edges["u"]).to_numpy()
    v = node_index.reindex(edges["v"]).to_numpy()
    valid = ~np.isnan(u) & ~np.isnan(v)
    u = u[valid].astype(np.int64)
    v = v[valid].astype(np.int64)
    adjacency = coo_matrix(
        (np.ones(len(u), dtype=np.uint8), (u, v)),
        shape=(len(node_ids), len(node_ids)),
    ).tocsr()
    _, labels = connected_components(adjacency, directed=False)
    largest = int(np.argmax(np.bincount(labels)))
    kept_ids = set(node_ids[labels == largest].tolist())
    kept_nodes = nodes[nodes["id"].isin(kept_ids)].reset_index(drop=True)
    kept_edges = edges[
        edges["u"].isin(kept_ids) & edges["v"].isin(kept_ids)
    ].reset_index(drop=True)
    return kept_nodes, kept_edges


def _street_counts(edges: gpd.GeoDataFrame) -> pd.Series:
    """Match OSMnx physical-street incidence counts without a graph object."""

    u = edges["u"].to_numpy(dtype=np.int64)
    v = edges["v"].to_numpy(dtype=np.int64)
    low = np.minimum(u, v)
    high = np.maximum(u, v)
    physical = (
        pd.DataFrame({"low": low, "high": high})
        .groupby(["low", "high"], sort=False)
        .size()
        .floordiv(2)
        .rename("count")
        .reset_index()
    )
    incident = pd.concat(
        [
            physical[["low", "count"]].rename(columns={"low": "node"}),
            physical[["high", "count"]].rename(columns={"high": "node"}),
        ],
        ignore_index=True,
    )
    return incident.groupby("node", sort=False)["count"].sum()


def _max_rss_mib() -> float:
    rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return rss / (1024 * 1024) if platform.system() == "Darwin" else rss / 1024


def _run(args: argparse.Namespace) -> dict[str, Any]:
    from pyrosm.graph_simplify import simplify_graph

    from ghsci.loaders.builtins.network import _guard_polygon
    from ghsci.loaders.builtins.network_profiles import resolve_profile

    profile = resolve_profile(args.profile)
    _STAGE_MAX_RSS_MIB.clear()
    region = _region(args.region)
    guard = _guard_polygon(region)
    timings: dict[str, float] = {}
    counts: dict[str, dict[str, int]] = {}
    started = time.perf_counter()

    nodes, edges, extraction = _extract_tables(
        pbf=args.pbf, guarded_polygon=guard, profile=profile, timings=timings
    )
    counts["guarded_raw"] = {"nodes": len(nodes), "edges": len(edges)}
    with _stage(timings, "guarded_largest_component"):
        nodes, edges = _largest_component(nodes, edges)
    counts["guarded_component"] = {"nodes": len(nodes), "edges": len(edges)}
    with _stage(timings, "simplify"):
        # Production calls OSMnx with its strict default endpoint rules. The
        # useful-node-tag setting controls ingestion only; it is not an
        # endpoint relaxation and therefore must not be forwarded here.
        guarded_nodes, guarded_edges = simplify_graph(nodes, edges)
    counts["guarded_simplified"] = {
        "nodes": len(guarded_nodes),
        "edges": len(guarded_edges),
    }
    with _stage(timings, "final_truncate"):
        # Preserve OSMnx's current polygon-membership semantics exactly. It
        # intersects repaired polygon quadrats rather than the original polygon
        # in one vectorized operation; boundary behavior can otherwise alter a
        # few connector nodes and therefore the final largest component.
        from osmnx import utils_geo

        kept_index = utils_geo._intersect_index_quadrats(  # noqa: SLF001
            guarded_nodes.geometry, region
        )
        nodes = guarded_nodes[guarded_nodes.index.isin(kept_index)].reset_index(
            drop=True
        )
        kept_ids = set(nodes["id"].tolist())
        edges = guarded_edges[
            guarded_edges["u"].isin(kept_ids) & guarded_edges["v"].isin(kept_ids)
        ].reset_index(drop=True)
    counts["final_truncated"] = {"nodes": len(nodes), "edges": len(edges)}
    with _stage(timings, "final_largest_component"):
        nodes, edges = _largest_component(nodes, edges)
    counts["final_component"] = {"nodes": len(nodes), "edges": len(edges)}
    with _stage(timings, "street_count"):
        street_count = _street_counts(guarded_edges)
        nodes["street_count"] = (
            street_count.reindex(nodes["id"]).fillna(0).to_numpy(dtype=np.int64)
        )
    del guarded_nodes, guarded_edges, street_count
    gc.collect()
    with _stage(timings, "project"):
        nodes = nodes.to_crs(args.target_crs)
        edges = edges.to_crs(args.target_crs)
    with tempfile.TemporaryDirectory(prefix="ghsci-columnar-simplifier-") as temp:
        root = Path(temp)
        with _stage(timings, "serialize"):
            # Mirror the supported artifact schema. Simplification aggregates
            # diagnostic OSM tags (including ``osmid``) into scalar-or-list
            # object columns, but production deliberately does not persist
            # those mixed columns (see spatial.network_io).
            persisted_nodes = nodes[["id", "street_count", "geometry"]].rename(
                columns={"id": "osmid"}
            )
            persisted_nodes["x"] = persisted_nodes.geometry.x
            persisted_nodes["y"] = persisted_nodes.geometry.y
            persisted_nodes = persisted_nodes[
                ["osmid", "x", "y", "street_count", "geometry"]
            ].sort_values("osmid")
            persisted_edges = edges[["u", "v", "length", "geometry"]].copy()
            persisted_edges["key"] = persisted_edges.groupby(
                ["u", "v"], sort=False
            ).cumcount()
            persisted_edges = persisted_edges[
                ["u", "v", "key", "length", "geometry"]
            ].sort_values(["u", "v", "key"])
            persisted_nodes.to_parquet(root / "nodes.parquet", index=False)
            persisted_edges.to_parquet(root / "edges.parquet", index=False)
        artifact_bytes = sum(path.stat().st_size for path in root.iterdir())
        if args.keep_artifacts is not None:
            args.keep_artifacts.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / "nodes.parquet", args.keep_artifacts / "nodes.parquet")
            shutil.copy2(root / "edges.parquet", args.keep_artifacts / "edges.parquet")

    wall_seconds = time.perf_counter() - started
    max_rss_mib = _max_rss_mib()
    exact_stage_counts = counts == ROME_ORACLE_COUNTS
    return {
        "method": "duckdb_columnar_pyrosm_simplifier",
        "extraction": extraction,
        "stage_counts": counts,
        "oracle_counts": ROME_ORACLE_COUNTS,
        "exact_stage_counts": exact_stage_counts,
        "artifact_bytes": artifact_bytes,
        "timings_seconds": timings,
        "stage_max_rss_mib": dict(_STAGE_MAX_RSS_MIB),
        "wall_seconds": wall_seconds,
        "max_rss_mib": max_rss_mib,
        "gate_pass": (
            exact_stage_counts
            and wall_seconds <= args.max_wall_seconds
            and max_rss_mib <= args.max_rss_mib
        ),
        "limits": {
            "max_wall_seconds": args.max_wall_seconds,
            "max_rss_mib": args.max_rss_mib,
        },
        "runtime": {
            "python": platform.python_version(),
            "duckdb": version("duckdb"),
            "pyrosm": version("pyrosm"),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pbf", type=Path, required=True)
    parser.add_argument("--region", type=Path, required=True)
    parser.add_argument("--target-crs", required=True)
    parser.add_argument("--profile", default="ghsci_pedestrian")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--max-wall-seconds", type=float, default=55.0)
    parser.add_argument("--max-rss-mib", type=float, default=3072.0)
    parser.add_argument(
        "--keep-artifacts",
        type=Path,
        help="Copy disposable candidate artifacts here for parity diagnostics.",
    )
    args = parser.parse_args()
    result = _run(args)
    rendered = json.dumps(result, indent=2)
    if args.output is not None:
        args.output.write_text(rendered)
    print(rendered)
    return 0 if result["gate_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
