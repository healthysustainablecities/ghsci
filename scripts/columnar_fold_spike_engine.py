"""S2-0 spike engine: the legacy fold on NumPy arrays and one numba kernel.

Stages follow ``network.py::_build_osmnx_graph``; every OSMnx/networkx behaviour it reproduces
is an invariant of the plan (``~/.claude/plans/what-do-you-suggest-snoopy-beaver.md``).
Node indices are positions in the id-sorted node array, so "node order" is index order.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb  # noqa: TID251 - spike only; production reads through storage/duckdb (S2-1)
import geopandas as gpd
import numpy as np
import osmnx as ox
import pandas as pd
import shapely
from numba import njit
from pyrosm.graph_simplify import detect_endpoints
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from ghsci.loaders.builtins.network_profiles import NETWORK_PROFILES
from ghsci.storage.duckdb.osm_network import (
    _configure_session,
    _host_memory_limit_mib,
    _profile_predicate,
)
from ghsci.storage.interfaces.osm_network import OsmNetworkReadSpec, OsmTagExclusion

ONEWAY = ("yes", "true", "1", "-1", "reverse", "T", "F")
REVERSED = ("-1", "reverse", "T")
NO_GEOM = -1


class Fallback(Exception):
    """The engine cannot promise bit equality here; the oracle must build it."""


# ---------------------------------------------------------------------------- kernel
@njit(cache=True, nogil=True)
def _position(indptr: np.ndarray, succ: np.ndarray, u: int, v: int) -> int:
    for q in range(indptr[u], indptr[u + 1]):
        if succ[q] == v:
            return q
    return -1


@njit(cache=True, nogil=True)
def walk_paths(
    indptr: np.ndarray,
    succ: np.ndarray,
    pair_arc0: np.ndarray,
    arc_length: np.ndarray,
    is_endpoint: np.ndarray,
    cand_e: np.ndarray,
    cand_s: np.ndarray,
    mark: np.ndarray,
    ptr: np.ndarray,
    buf: np.ndarray,
    hop_arc: np.ndarray,
    path_length: np.ndarray,
    fill: bool,
    lens: np.ndarray,
) -> int:
    """OSMnx ``_build_path`` for every (endpoint, non-endpoint successor) pair.

    Pass 1 (``fill`` False) only measures; pass 2 writes the node sequence, the first-key arc
    of every hop and the sequential float64 sum of their lengths. Returns -1 or the node at
    which OSMnx would raise ("Impossible simplify pattern").
    """
    stamp = 0
    for c in range(cand_e.shape[0]):
        e = cand_e[c]
        s = cand_s[c]
        stamp += 1
        mark[e] = stamp
        mark[s] = stamp
        n = 2
        if fill:
            base = ptr[c]
            buf[base] = e
            buf[base + 1] = s
        for q in range(indptr[s], indptr[s + 1]):
            t = succ[q]
            if mark[t] == stamp:
                continue
            mark[t] = stamp
            if fill:
                buf[ptr[c] + n] = t
            n += 1
            cur = t
            while not is_endpoint[cur]:
                nxt = -1
                count = 0
                for q2 in range(indptr[cur], indptr[cur + 1]):
                    w = succ[q2]
                    if mark[w] != stamp:
                        count += 1
                        if count == 1:
                            nxt = w
                if count == 1:
                    mark[nxt] = stamp
                    if fill:
                        buf[ptr[c] + n] = nxt
                    n += 1
                    cur = nxt
                else:
                    if count == 0:
                        if _position(indptr, succ, cur, e) >= 0:
                            if fill:
                                buf[ptr[c] + n] = e
                            n += 1
                        break
                    return cur
            break
        lens[c] = n
        if fill:
            total = 0.0
            h0 = ptr[c] - c
            for i in range(n - 1):
                p = _position(indptr, succ, buf[ptr[c] + i], buf[ptr[c] + i + 1])
                arc = pair_arc0[p]
                hop_arc[h0 + i] = arc
                total += arc_length[arc]
            path_length[c] = total
    return -1


# ---------------------------------------------------------------------------- reader
def read_arrays(
    pbf: Path, bounds: tuple[float, float, float, float], profile_name: str
) -> dict[str, Any]:
    """Selected ways and their nodes as arrays (the existing reader's selection, no Shapely)."""
    profile = NETWORK_PROFILES[profile_name]
    spec = OsmNetworkReadSpec(
        required_tags=profile.required_tags,
        exclusions=tuple(
            OsmTagExclusion(key=r.key, pattern=r.pattern) for r in profile.exclusions
        ),
        bidirectional=False,
    )
    predicate, params = _profile_predicate(spec)
    con = duckdb.connect()
    _configure_session(
        con, memory_limit_mib=_host_memory_limit_mib(), spill_dir=tempfile.gettempdir()
    )
    con.execute("INSTALL spatial")
    con.execute("LOAD spatial")
    con.execute("CREATE TEMP TABLE raw_osm AS SELECT * FROM ST_ReadOSM(?)", [str(pbf)])
    con.execute(
        "CREATE TEMP TABLE seed_nodes AS SELECT id FROM raw_osm WHERE kind='node' "
        "AND lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?",
        [bounds[0], bounds[2], bounds[1], bounds[3]],
    )
    con.execute(
        "CREATE TEMP TABLE qualifying AS SELECT id, refs, tags FROM raw_osm "  # noqa: S608
        f"WHERE kind='way' AND {predicate}",
        params,
    )
    con.execute(
        "CREATE TEMP TABLE selected AS SELECT row_number() OVER (ORDER BY id) AS wi, id, refs, tags "
        "FROM qualifying WHERE id IN (SELECT DISTINCT w.id FROM qualifying w, UNNEST(w.refs) AS r(id) "
        "JOIN seed_nodes s ON s.id = r.id)"
    )
    con.execute(
        "CREATE TEMP TABLE node_ids AS SELECT DISTINCT r.id FROM selected w, UNNEST(w.refs) AS r(id)"
    )
    nodes = con.execute(
        "SELECT n.id, round(n.lon, 7) AS lon, round(n.lat, 7) AS lat FROM raw_osm n "
        "JOIN node_ids s ON s.id = n.id WHERE n.kind='node' ORDER BY n.id"
    ).fetchnumpy()
    refs = con.execute(
        "SELECT w.wi, r.id AS node FROM selected w, UNNEST(w.refs) WITH ORDINALITY AS r(id, o) "
        "ORDER BY w.wi, r.o"
    ).fetchnumpy()
    ways = con.execute(
        "SELECT wi, id, tags['oneway'] AS oneway, tags['junction'] AS junction, tags['highway'] AS highway "
        "FROM selected ORDER BY wi"
    ).fetchnumpy()
    con.close()
    if len(nodes["id"]) != len(np.unique(refs["node"])):
        raise RuntimeError("selected ways reference nodes missing from the file")
    return {"nodes": nodes, "refs": refs, "ways": ways}


# ---------------------------------------------------------------------------- arcs
def _strings(a: Any) -> np.ndarray:
    return np.asarray(a.filled("") if hasattr(a, "filled") else a, dtype=object).astype(
        str
    )


def build_arcs(raw: dict[str, Any]) -> dict[str, Any]:
    """The directed arcs in OSMnx's creation order, with creation keys and raw lengths."""
    node_id = np.asarray(raw["nodes"]["id"], dtype=np.int64)
    lon = np.asarray(raw["nodes"]["lon"], dtype=np.float64)
    lat = np.asarray(raw["nodes"]["lat"], dtype=np.float64)
    wi = np.asarray(raw["refs"]["wi"], dtype=np.int64) - 1
    ref = np.searchsorted(node_id, np.asarray(raw["refs"]["node"], dtype=np.int64))
    W = len(raw["ways"]["id"])
    way_id = np.asarray(raw["ways"]["id"], dtype=np.int64)
    oneway = _strings(raw["ways"]["oneway"])
    junction = _strings(raw["ways"]["junction"])
    highway = _strings(raw["ways"]["highway"])
    is_oneway = np.isin(oneway, ONEWAY) | (junction == "roundabout")
    is_rev = is_oneway & np.isin(oneway, REVERSED)

    keep = np.ones(len(ref), dtype=bool)
    keep[1:] = (wi[1:] != wi[:-1]) | (
        ref[1:] != ref[:-1]
    )  # OSMnx drops consecutive duplicate refs
    wk, nk = wi[keep], ref[keep]
    same = wk[1:] == wk[:-1]
    a, b, w = nk[:-1][same], nk[1:][same], wk[:-1][same]
    p = np.arange(len(w)) - np.searchsorted(w, w, side="left")
    m = np.bincount(w, minlength=W)[w]
    rev, two = is_rev[w], ~is_oneway[w]
    u0 = np.where(rev, b, a)
    v0 = np.where(rev, a, b)
    idx0 = np.where(rev, m - 1 - p, p)
    u1, v1, idx1, w1 = b[two], a[two], p[two], w[two]
    u = np.concatenate([u0, u1])
    v = np.concatenate([v0, v1])
    wa = np.concatenate([w, w1])
    block = np.concatenate(
        [np.zeros(len(w), dtype=np.int8), np.ones(len(w1), dtype=np.int8)]
    )
    idx = np.concatenate([idx0, idx1])
    order = np.lexsort(
        (idx, block, wa)
    )  # arrival order: way, forward block then reverse block, pair
    u, v, wa = u[order], v[order], wa[order]

    n = len(node_id)
    pair = u.astype(np.int64) * n + v
    by_pair = np.lexsort((np.arange(len(pair)), pair))
    start = np.searchsorted(pair[by_pair], pair[by_pair], side="left")
    key = np.empty(len(pair), dtype=np.int64)
    key[by_pair] = (
        np.arange(len(pair)) - start
    )  # creation key: earlier arcs on the ordered pair

    length = ox.distance.great_circle(
        lat[u], lon[u], lat[v], lon[v]
    )  # vector call, as OSMnx
    hw_values, hw_code = np.unique(highway, return_inverse=True)
    return {
        "node_id": node_id,
        "lon": lon,
        "lat": lat,
        "u": u,
        "v": v,
        "key": key,
        "length": length,
        "hw": hw_code[wa].astype(np.int64),
        "way": way_id[wa],
        "hw_text": list(hw_values),
        "geom": np.full(len(u), NO_GEOM, dtype=np.int64),
    }


# ---------------------------------------------------------------------------- graph stages
def _sub(g: dict[str, Any], keep_node: np.ndarray) -> dict[str, Any]:
    """Keep nodes (order preserved) and the arcs between them, with indices remapped."""
    new = np.cumsum(keep_node) - 1
    keep_arc = keep_node[g["u"]] & keep_node[g["v"]]
    out = dict(g)
    for k in ("node_id", "lon", "lat", "sc"):
        if k in g:
            out[k] = g[k][keep_node]
    for k in ("u", "v", "key", "length", "hw", "way", "geom"):
        out[k] = g[k][keep_arc]
    out["u"], out["v"] = new[out["u"]], new[out["v"]]
    return out


def _components(n: int, u: np.ndarray, v: np.ndarray) -> tuple[int, np.ndarray]:
    adj = coo_matrix((np.ones(len(u), dtype=np.uint8), (u, v)), shape=(n, n)).tocsr()
    return connected_components(adj, directed=False)


def largest_component(g: dict[str, Any], what: str) -> dict[str, Any]:
    n = len(g["node_id"])
    if n == 0:
        raise ValueError("empty graph")
    count, labels = _components(n, g["u"], g["v"])
    if count == 1:
        return g
    sizes = np.bincount(labels)
    first = np.full(count, n)
    np.minimum.at(
        first, labels, np.arange(n)
    )  # networkx yields components by first node
    cand = np.flatnonzero(sizes == sizes.max())
    chosen = cand[np.argmin(first[cand])]  # max(key=len) keeps the first maximum
    keep = labels == chosen
    if 2 * int(keep.sum()) < n:
        raise Fallback(f"set_order:{what}")
    return _sub(g, keep)


def truncate(g: dict[str, Any], polygon: Any) -> dict[str, Any]:
    points = gpd.GeoSeries(gpd.points_from_xy(g["lon"], g["lat"]), index=g["node_id"])
    inside = ox.utils_geo._intersect_index_quadrats(
        points, polygon
    )  # OSMnx's own membership
    keep = np.isin(g["node_id"], np.fromiter(inside, dtype=np.int64, count=len(inside)))
    if not keep.any():
        raise ValueError("no nodes inside the polygon")
    return _sub(g, keep)


def simplify(g: dict[str, Any], marks: Callable[..., None]) -> dict[str, Any]:
    n = len(g["node_id"])
    u, v, m = g["u"], g["v"], len(g["u"])
    endpoint = np.ones(n, dtype=bool)
    if m:
        endpoint = detect_endpoints(u, v, n)
    pair = u.astype(np.int64) * n + v
    uniq, first_arc, counts = np.unique(pair, return_index=True, return_counts=True)
    pu, pv = uniq // n, uniq % n
    order = np.lexsort((first_arc, pu))  # successors of u by first arrival
    pu, pv, pfirst = pu[order], pv[order], first_arc[order]
    indptr = np.zeros(n + 1, dtype=np.int64)
    np.cumsum(np.bincount(pu, minlength=n), out=indptr[1:])
    cand = np.flatnonzero(endpoint[pu] & ~endpoint[pv])
    cand_e, cand_s = pu[cand].astype(np.int64), pv[cand].astype(np.int64)
    marks("simplify_index", paths=len(cand), endpoints=int(endpoint.sum()))

    mark = np.zeros(n, dtype=np.int64)
    lens = np.zeros(len(cand), dtype=np.int64)
    dummy_i, dummy_f = np.zeros(1, dtype=np.int64), np.zeros(1)
    walk = lambda **k: walk_paths(  # noqa: E731
        indptr,
        pv.astype(np.int64),
        pfirst.astype(np.int64),
        g["length"],
        endpoint,
        cand_e,
        cand_s,
        mark,
        **k,
    )
    bad = walk(
        ptr=dummy_i,
        buf=dummy_i,
        hop_arc=dummy_i,
        path_length=dummy_f,
        fill=False,
        lens=lens,
    )
    if bad >= 0:
        raise Fallback("impossible_simplify_pattern")
    ptr = np.zeros(len(cand) + 1, dtype=np.int64)
    np.cumsum(lens, out=ptr[1:])
    buf = np.zeros(ptr[-1], dtype=np.int64)
    hop = np.zeros(ptr[-1] - len(cand), dtype=np.int64)
    plen = np.zeros(len(cand))
    mark[:] = 0
    walk(ptr=ptr, buf=buf, hop_arc=hop, path_length=plen, fill=True, lens=lens)
    marks("simplify_walk")

    # attributes of each new arc: distinct highway codes / way ids over its hops
    hop_path = np.repeat(np.arange(len(cand)), lens - 1)
    new_hw = _distinct(hop_path, g["hw"][hop], len(cand), g, "hw_sets", text=True)
    new_way = _distinct(hop_path, g["way"][hop], len(cand), g, "way_sets", text=False)
    origin, dest = buf[ptr[:-1]], buf[ptr[1:] - 1]
    # key = arcs already on the ordered pair (before any removal) + earlier new arcs on it
    base = np.zeros(len(cand), dtype=np.int64)
    npair = origin * n + dest
    pos = np.searchsorted(uniq, npair)
    hit = (pos < len(uniq)) & (uniq[np.minimum(pos, len(uniq) - 1)] == npair)
    base[hit] = counts[pos[hit]]
    by = np.lexsort((np.arange(len(cand)), npair))
    start = np.searchsorted(npair[by], npair[by], side="left")
    earlier = np.empty(len(cand), dtype=np.int64)
    earlier[by] = np.arange(len(cand)) - start
    new_key = base + earlier

    interior = np.zeros(n, dtype=bool)
    inner = np.ones(len(buf), dtype=bool)
    inner[ptr[:-1]] = False
    inner[ptr[1:] - 1] = False
    interior[buf[inner]] = True
    keep_arc = ~(interior[u] | interior[v])
    out = dict(g)
    out["u"] = np.concatenate([u[keep_arc], origin])
    out["v"] = np.concatenate([v[keep_arc], dest])
    out["key"] = np.concatenate([g["key"][keep_arc], new_key])
    out["length"] = np.concatenate([g["length"][keep_arc], plen])
    out["hw"] = np.concatenate([g["hw"][keep_arc], new_hw])
    out["way"] = np.concatenate([g["way"][keep_arc], new_way])
    out["geom"] = np.concatenate([g["geom"][keep_arc], np.arange(len(cand))])
    out["paths"] = (ptr, buf)
    out["geom_from"] = g
    # nodes: interior ones go; then rings (components with no endpoint) go
    keep_node = ~interior
    out = _sub(out, keep_node)
    n2 = len(out["node_id"])
    if len(out["u"]):
        end2 = detect_endpoints(out["u"], out["v"], n2)
        count, labels = _components(n2, out["u"], out["v"])
        has_end = np.zeros(count, dtype=bool)
        has_end[labels[end2]] = True
        out = _sub(out, has_end[labels])
    out["simplified"] = True
    return out


def _distinct(
    path: np.ndarray,
    values: np.ndarray,
    n_paths: int,
    g: dict[str, Any],
    name: str,
    *,
    text: bool,
) -> np.ndarray:
    """One id per path: the value if all hops agree, else an id for the sorted distinct set."""
    order = np.lexsort((values, path))
    p, vals = path[order], values[order]
    first = np.ones(len(p), dtype=bool)
    first[1:] = (p[1:] != p[:-1]) | (vals[1:] != vals[:-1])
    p, vals = p[first], vals[first]
    per = np.bincount(p, minlength=n_paths)
    start = np.concatenate([[0], np.cumsum(per)[:-1]])
    result = vals[start].copy()  # single-valued paths keep their value
    sets = g.setdefault(name, {})
    for i in np.flatnonzero(per > 1):
        t = tuple(vals[start[i] : start[i] + per[i]].tolist())
        if text:
            code = len(g["hw_text"]) + len(sets)
            sets.setdefault(t, code)
            result[i] = sets[t]
        else:
            sets.setdefault(t, -(len(sets) + 1))
            result[i] = sets[t]
    return result


# ---------------------------------------------------------------------------- street counts, fold, prune
def street_counts(n: int, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    low, high = np.minimum(u, v), np.maximum(u, v)
    kk = (low.astype(np.int64) * n + high) * 2 + (u <= v)
    uk, cnt = np.unique(kk, return_counts=True)
    frame = (
        pd.DataFrame({"pk": uk // 2, "cnt": cnt}).groupby("pk", sort=False).cnt.max()
    )
    pk, c = frame.index.to_numpy(), frame.to_numpy()
    lo, hi = pk // n, pk % n
    c = np.where(
        lo == hi, 1, c
    )  # any number of loops at a node is one loop (two incidences)
    return np.bincount(lo, weights=c, minlength=n) + np.bincount(
        hi, weights=c, minlength=n
    )


def fold_prune(
    g: dict[str, Any], prune_m: float | None, report: dict[str, int]
) -> dict[str, Any]:
    n = len(g["node_id"])
    u, v = g["u"], g["v"]
    report["arcs_read"] = len(u)
    # merged_distinct_ways: opposite arcs with the same key and different way sets
    K = int(g["key"].max()) + 1 if len(u) else 1
    code = (u.astype(np.int64) * n + v) * K + g["key"]
    rcode = (v.astype(np.int64) * n + u) * K + g["key"]
    by = np.argsort(code, kind="stable")
    pos = np.minimum(np.searchsorted(code[by], rcode), max(len(code) - 1, 0))
    found = (code[by][pos] == rcode) if len(code) else np.zeros(0, dtype=bool)
    other = by[pos] if len(code) else by
    report["merged_distinct_ways"] = int(
        (found & (u < v) & (g["way"] != g["way"][other])).sum()
    )

    # fold: group on (min, max, key); the arc whose tail is the larger id is visited last
    a, b = np.minimum(u, v), np.maximum(u, v)
    late = u > v
    order = np.lexsort((late, g["key"], b, a))
    a_s, b_s, k_s = a[order], b[order], g["key"][order]
    new_group = np.ones(len(order), dtype=bool)
    new_group[1:] = (
        (a_s[1:] != a_s[:-1]) | (b_s[1:] != b_s[:-1]) | (k_s[1:] != k_s[:-1])
    )
    last_pos = np.flatnonzero(
        np.concatenate([new_group[1:], [True]])
    )  # larger-tail arc, else the only arc
    last = order[last_pos]
    first_pos = np.flatnonzero(new_group)
    geom_last = g["geom"][last]
    geom_first = g["geom"][order[first_pos]]
    geom = np.where(geom_last != NO_GEOM, geom_last, geom_first)
    folded = {
        "a": a_s[first_pos],
        "b": b_s[first_pos],
        "key": k_s[first_pos],
        "length": g["length"][last],
        "hw": g["hw"][last],
        "geom": geom,
    }
    report["streets_folded"] = len(first_pos)
    keep = np.ones(len(first_pos), dtype=bool)
    keep_node = np.ones(n, dtype=bool)
    report["edges_pruned"] = report["nodes_pruned"] = 0
    if prune_m is not None:
        deg = np.bincount(folded["a"], minlength=n) + np.bincount(
            folded["b"], minlength=n
        )
        drop = (folded["length"] < prune_m) & (
            (deg[folded["a"]] == 1) | (deg[folded["b"]] == 1)
        )
        keep = ~drop
        report["edges_pruned"] = int(drop.sum())
        deg2 = np.bincount(folded["a"][keep], minlength=n) + np.bincount(
            folded["b"][keep], minlength=n
        )
        keep_node = deg2 > 0
        report["nodes_pruned"] = int((~keep_node).sum())
    return {"edges": {k: x[keep] for k, x in folded.items()}, "keep_node": keep_node}


# ---------------------------------------------------------------------------- tables
def tables(
    g: dict[str, Any], fp: dict[str, Any], target_crs: str
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    keep_node = fp["keep_node"]
    e = fp["edges"]
    newidx = np.cumsum(keep_node) - 1
    node_ids = g["node_id"][keep_node]
    pts = gpd.GeoSeries(
        gpd.points_from_xy(g["lon"][keep_node], g["lat"][keep_node]), crs=4326
    ).to_crs(target_crs)
    nx_, ny_ = pts.x.to_numpy(), pts.y.to_numpy()
    sc = g["sc"][keep_node].astype(np.int64)
    nodes = gpd.GeoDataFrame(
        {"osmid": node_ids, "x": nx_, "y": ny_, "street_count": sc},
        geometry=pts.to_numpy(),
        crs=target_crs,
    )

    a, b = newidx[e["a"]], newidx[e["b"]]
    count = len(a)
    geoms = np.empty(count, dtype=object)
    has = e["geom"] != NO_GEOM
    if has.any():
        ptr, buf = g["paths"]
        pid = e["geom"][has]
        ln = ptr[pid + 1] - ptr[pid]
        total = int(ln.sum())
        starts = np.concatenate([[0], np.cumsum(ln)[:-1]])
        gather = np.repeat(ptr[pid] - starts, ln) + np.arange(total)
        src = g["geom_from"]
        idx = buf[gather]
        coords = np.column_stack([src["lon"][idx], src["lat"][idx]])
        lines = shapely.linestrings(coords, indices=np.repeat(np.arange(len(pid)), ln))
        geoms[has] = gpd.GeoSeries(lines, crs=4326).to_crs(target_crs).to_numpy()
    plain = ~has
    xy = np.stack(
        [
            np.column_stack([nx_[a[plain]], ny_[a[plain]]]),
            np.column_stack([nx_[b[plain]], ny_[b[plain]]]),
        ],
        axis=1,
    )
    geoms[plain] = shapely.linestrings(
        xy.reshape(-1, 2), indices=np.repeat(np.arange(int(plain.sum())), 2)
    )
    hw_text = g["hw_text"]
    sets = {
        code: "|".join(hw_text[i] for i in t)
        for t, code in g.get("hw_sets", {}).items()
    }
    highway = np.array(
        [hw_text[c] if c < len(hw_text) else sets[c] for c in e["hw"]], dtype=object
    )
    edges = gpd.GeoDataFrame(
        {
            "u": node_ids[a],
            "v": node_ids[b],
            "key": e["key"],
            "length": e["length"],
            "highway": highway,
        },
        geometry=geoms,
        crs=target_crs,
    )
    return nodes.sort_values("osmid"), edges.sort_values(["u", "v", "key"])


# ---------------------------------------------------------------------------- driver
def run_engine(
    inp: dict[str, Any], options: dict[str, Any], work: Path, mark: Callable[..., None]
) -> dict[str, Any]:
    from ghsci.loaders.builtins import network as net
    from ghsci.loaders.builtins._legacy_network import legacy_network_sha256

    def marks(step: str, **kw: Any) -> None:
        mark("engine_" + step, **kw)

    region = inp["region"]
    guarded = net._guard_polygon(region)
    bounds = tuple(float(x) for x in guarded.bounds)
    t = time.perf_counter()
    raw = read_arrays(inp["pbf"], bounds, "ghsci_pedestrian")
    marks("read", nodes=len(raw["nodes"]["id"]), ways=len(raw["ways"]["id"]))
    g = build_arcs(raw)
    del raw
    marks("arcs", arcs=len(g["u"]))
    g = truncate(g, guarded)
    marks("truncate_guarded", nodes=len(g["node_id"]), arcs=len(g["u"]))
    if not options["retain_all"]:
        g = largest_component(g, "guarded")
        marks("component_guarded", nodes=len(g["node_id"]))
    if options["simplify"]:
        g = simplify(g, marks)
        marks("simplify", nodes=len(g["node_id"]), arcs=len(g["u"]))
    g["sc"] = street_counts(
        len(g["node_id"]), g["u"], g["v"]
    )  # on the guarded, simplified graph
    g = truncate(g, region)
    marks("truncate_region", nodes=len(g["node_id"]), arcs=len(g["u"]))
    if not options["retain_all"]:
        g = largest_component(g, "region")
        marks("component_region", nodes=len(g["node_id"]))
    if options["connection_threshold"] is not None:
        n = len(g["node_id"])
        count, labels = _components(n, g["u"], g["v"])
        keep = np.bincount(labels)[labels] >= options["connection_threshold"]
        if not keep.any():
            raise ValueError("connection threshold removed everything")
        if 2 * int(keep.sum()) < n:
            raise Fallback("set_order:threshold")
        g = _sub(g, keep)
    report: dict[str, int] = {}
    fp = fold_prune(g, options["dangle_prune_m"], report)
    marks("fold_prune", **report)
    nodes, edges = tables(g, fp, inp["target_crs"])
    marks("tables", nodes=len(nodes), edges=len(edges))
    sha = legacy_network_sha256(
        nodes.reset_index(drop=True), edges.reset_index(drop=True)
    )
    mark(
        "engine_done",
        sha=sha,
        seconds=round(time.perf_counter() - t, 2),
        fold_report=report,
    )
    return {"nodes": nodes, "edges": edges, "sha": sha, "report": report}


def compare_tables(
    a: dict[str, Any], b: dict[str, Any], mark: Callable[..., None]
) -> None:
    mark("compare", equal_sha=a["sha"] == b["sha"])
    for name in ("nodes", "edges"):
        x, y = a[name].reset_index(drop=True), b[name].reset_index(drop=True)
        mark("compare_" + name, rows=(len(x), len(y)))
        if len(x) == len(y):
            for col in x.columns:
                if col == "geometry":
                    diff = int(
                        (
                            shapely.to_wkb(x[col].to_numpy())
                            != shapely.to_wkb(y[col].to_numpy())
                        ).sum()
                    )
                else:
                    diff = int((x[col].to_numpy() != y[col].to_numpy()).sum())
                if diff:
                    mark("compare_column_differs", table=name, column=col, rows=diff)
