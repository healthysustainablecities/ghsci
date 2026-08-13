"""Prototype: vectorized sample-point generation.

Replaces SamplePointLoader.derive's per-edge/per-point Python loop with array
operations, and skips the osmnx graph rebuild entirely — the walk needs only
the edges GeoParquet (u, v, key, geometry) and node coordinates:

1. reciprocal-edge dedup on (frozenset(u,v), key) — vectorized first-wins in
   parquet row order (same order the graph walk sees after graph_from_gdfs)
2. per-edge point counts from edge length; distances = interval * arange(n)
   (exact multiples — the production loop accumulates ``d += interval`` float
   error instead, so geometry parity is tolerance-based, not byte-based)
3. one ``shapely.line_interpolate_point`` call for every point on every edge
4. bulk prepared ``covers`` for the analysis-region clip
5. bulk STRtree ``query(..., 'intersects')`` + elementwise ``covers`` verify,
   lowest-cell-index-wins, for grid containment
6. cell reproject 4326→network CRS as ONE pyproj call over all coordinates
   (get_coordinates / set_coordinates round-trip)
7. emit modes: ``pydantic`` (production FeatureWrite objects, parity) or
   ``arrow`` (columnar dict, the no-per-item-objects ceiling)

Production knobs covered: interval_m, analysis-region clip, containment +
cell_population stamp, origin_pop filtering left to the Filter phase (as in
production). ``dedup_coincident`` / ``exclude_open_space`` / ``clip_to_grid_cells``
default off in production and are out of prototype scope (a production
implementation vectorizes them the same way).
"""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

import numpy as np
import pyproj
import shapely
from shapely.strtree import STRtree

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite


def derive_proto(
    ctx: Any,
    params: dict[str, Any],
    *,
    nodes_path: str,
    edges_path: str,
    target_crs: str,
    cells: list[Any],
    region_polygon_4326: Any | None,
    emit: str = "pydantic",
    timings: dict[str, float] | None = None,
) -> Any:
    import geopandas as gpd
    import pandas as pd

    t = timings if timings is not None else {}

    def mark(name: str, t0: float) -> float:
        t[name] = t.get(name, 0.0) + time.perf_counter() - t0
        return time.perf_counter()

    interval = float(params.get("interval_m", 30.0))
    feature_type_id = FeatureTypeId(UUID(params["feature_type_id"]))
    prefix = params.get("source_record_ref_prefix", "sp")
    grid_crs = params["grid_crs"]

    # ---- load edges + nodes straight from parquet (no graph rebuild) ----
    t0 = time.perf_counter()
    edges = gpd.read_parquet(edges_path, columns=["u", "v", "key", "geometry"])
    nodes = gpd.read_parquet(nodes_path, columns=["osmid", "geometry"]).set_index(
        "osmid"
    )
    t0 = mark("load_parquet", t0)

    # ---- reciprocal dedup with the production direction rule ----
    # Production walks the rebuilt graph's node-grouped ``graph.edges()`` and
    # keeps the FIRST direction of each undirected (pair, key). The rebuilt
    # graph's node order is FIRST APPEARANCE IN THE EDGES TABLE (osmnx
    # ``graph_from_gdfs`` inserts nodes as edges reference them), verified
    # 0/34,143 mismatches on the Las Palmas artifact. The pair's winner is the
    # direction whose source node first appears earlier; a pair present in one
    # direction only keeps that direction.
    u_all = edges["u"].to_numpy()
    v_all = edges["v"].to_numpy()
    interleaved = np.empty(2 * len(u_all), dtype=u_all.dtype)
    interleaved[0::2] = u_all
    interleaved[1::2] = v_all
    codes, _ = pd.factorize(interleaved)  # codes = first-appearance rank
    rank_u = codes[0::2]
    rank_v = codes[1::2]
    u_arr0 = edges["u"].to_numpy()
    v_arr0 = edges["v"].to_numpy()
    lo = np.where(rank_u <= rank_v, u_arr0, v_arr0)
    hi = np.where(rank_u <= rank_v, v_arr0, u_arr0)
    preferred = rank_u <= rank_v  # this row IS the direction the walk sees first
    undirected = pd.DataFrame(
        {"lo": lo, "hi": hi, "key": edges["key"].to_numpy(), "pref": preferred}
    )
    # Keep, per (lo, hi, key): the preferred-direction row when present,
    # else the first row. Stable sort by ~pref keeps original order inside
    # each preference class.
    order = np.lexsort((np.arange(len(edges)), ~preferred))
    dedup_first = (
        ~undirected.iloc[order]
        .duplicated(subset=["lo", "hi", "key"], keep="first")
        .to_numpy()
    )
    keep_rows = np.sort(order[dedup_first])
    edges = edges.iloc[keep_rows]
    t0 = mark("dedup_reciprocal", t0)

    geoms = edges.geometry.to_numpy()
    lengths = shapely.length(geoms)
    nonzero = lengths > 0
    edges = edges.loc[nonzero]
    geoms = geoms[nonzero]
    lengths = lengths[nonzero]

    # ---- per-edge distances, exact multiples ----
    counts = np.floor(lengths / interval).astype(np.int64) + 1
    # production's ``while d <= length`` with accumulated float error can
    # include/exclude the exact-end point differently on razor-edge lengths;
    # exact multiples make d == k*interval precisely.
    total = int(counts.sum())
    edge_of_point = np.repeat(np.arange(len(geoms)), counts)
    within = np.arange(total) - np.repeat(
        np.concatenate(([0], np.cumsum(counts)[:-1])), counts
    )
    dists = within * interval
    t0 = mark("plan_points", t0)

    pts = shapely.line_interpolate_point(geoms[edge_of_point], dists)
    t0 = mark("interpolate", t0)

    # ---- endpoint measures (per edge, bulk) ----
    u_geom = nodes.geometry.loc[edges["u"]].to_numpy()
    v_geom = nodes.geometry.loc[edges["v"]].to_numpy()
    llp_u = shapely.line_locate_point(geoms, u_geom)
    llp_v = shapely.line_locate_point(geoms, v_geom)
    n1_dist = np.abs(dists - llp_u[edge_of_point])
    n2_dist = np.abs(dists - llp_v[edge_of_point])
    t0 = mark("endpoint_measures", t0)

    # ---- analysis-region clip ----
    keep = np.ones(total, dtype=bool)
    if region_polygon_4326 is not None:
        tf = pyproj.Transformer.from_crs("EPSG:4326", target_crs, always_xy=True)
        region_metric = shapely.transform(
            region_polygon_4326,
            lambda c: np.column_stack(tf.transform(c[:, 0], c[:, 1])),
        )
        shapely.prepare(region_metric)
        keep = shapely.covers(region_metric, pts)
    t0 = mark("region_clip", t0)

    kept_idx = np.flatnonzero(keep)
    pts_kept = pts[kept_idx]

    # ---- reproject cells into network CRS: ONE coordinate-array transform ----
    cell_geoms_4326 = shapely.from_wkb(
        np.array([bytes.fromhex(c.geometry_wkb_hex) for c in cells], dtype=object)
    )
    tf_cells = pyproj.Transformer.from_crs(grid_crs, target_crs, always_xy=True)
    coords = shapely.get_coordinates(cell_geoms_4326)
    new_coords = np.column_stack(tf_cells.transform(coords[:, 0], coords[:, 1]))
    cell_geoms = shapely.set_coordinates(cell_geoms_4326.copy(), new_coords)
    t0 = mark("reproject_cells", t0)

    # ---- containment: bulk tree query + covers verify, lowest cell wins ----
    tree = STRtree(cell_geoms)
    t0 = mark("build_tree", t0)
    pt_i, cell_i = tree.query(pts_kept, predicate="intersects")
    container = np.full(len(pts_kept), -1, dtype=np.int64)
    if len(pt_i):
        order = np.lexsort((cell_i, pt_i))
        pt_s, cell_s = pt_i[order], cell_i[order]
        ok = shapely.covers(cell_geoms[cell_s], pts_kept[pt_s])
        pt_ok, cell_ok = pt_s[ok], cell_s[ok]
        if len(pt_ok):
            first = np.ones(len(pt_ok), dtype=bool)
            first[1:] = pt_ok[1:] != pt_ok[:-1]
            container[pt_ok[first]] = cell_ok[first]
    t0 = mark("containment", t0)

    # ---- emit ----
    cell_pop = np.full(len(cells), np.nan)
    for j, c in enumerate(cells):
        p = c.attributes_json.get("population_total")
        if p is not None:
            cell_pop[j] = float(p)
    cell_ids = [c.id for c in cells]

    wkb_hexes = shapely.to_wkb(pts_kept, hex=True)
    u_arr = edges["u"].to_numpy()[edge_of_point[kept_idx]]
    v_arr = edges["v"].to_numpy()[edge_of_point[kept_idx]]
    n1_kept = n1_dist[kept_idx]
    n2_kept = n2_dist[kept_idx]
    point_index_kept = kept_idx  # global pre-clip index == production semantics

    if emit == "arrow":
        out = {
            "source_record_ref": [f"{prefix}_{i:08d}" for i in point_index_kept],
            "wkb_hex": list(wkb_hexes),
            "u": u_arr.tolist(),
            "v": v_arr.tolist(),
            "n1_distance": n1_kept.tolist(),
            "n2_distance": n2_kept.tolist(),
            "container": container.tolist(),
        }
        mark("emit", t0)
        return out

    features: list[FeatureWrite] = []
    relationships: list[RelationshipWrite] = []
    for k in range(len(pts_kept)):
        source_record_ref = f"{prefix}_{point_index_kept[k]:08d}"
        feature_id = feature_id_for(feature_type_id, ctx.source_id, source_record_ref)
        cidx = container[k]
        attrs = {
            "edge_u": str(u_arr[k]),
            "edge_v": str(v_arr[k]),
            "point_index": int(point_index_kept[k]),
            "n1": str(u_arr[k]),
            "n2": str(v_arr[k]),
            "n1_distance": float(n1_kept[k]),
            "n2_distance": float(n2_kept[k]),
        }
        if cidx >= 0 and not np.isnan(cell_pop[cidx]):
            attrs["cell_population"] = float(cell_pop[cidx])
        features.append(
            FeatureWrite(
                id=feature_id,
                feature_type_id=feature_type_id,
                type_slug="sample_point",
                source_id=ctx.source_id,
                ingestion_run_id=ctx.ingestion_run_id,
                geometry_wkb_hex=(
                    wkb_hexes[k].decode()
                    if isinstance(wkb_hexes[k], bytes)
                    else wkb_hexes[k]
                ),
                name=None,
                source_record_ref=source_record_ref,
                attributes_json=attrs,
                valid_from=ctx.started_at,
            )
        )
        if cidx >= 0:
            relationships.append(
                RelationshipWrite(
                    parent_feature_id=cell_ids[cidx],
                    child_feature_id=feature_id,
                    relationship_kind="spatial_containment",
                    derived_from_ingestion_run_id=ctx.ingestion_run_id,
                    valid_from=ctx.started_at,
                )
            )
    mark("emit", t0)
    return features, relationships
