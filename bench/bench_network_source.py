# ruff: noqa: T201, E402
"""Head-to-head: the two ways the sample-point walk can obtain a network.

Both merged mechanisms avoid rebuilding the osmnx graph, and both were written
independently — one on `main` (PR #152), one on the columnar-network branch —
so the merge needs a reason to keep one rather than a coin toss.

  A. osmnx graph rebuild — the ORIGINAL both alternatives replaced.
  B. paths + `geopandas.read_parquet` — what PR #152 did.
  C. `network_tables_from_sentinel_attrs` — canonical node/edge tables behind
     a bounded content-addressed LRU + a read lock. THE ONE THAT SURVIVED.

A and B no longer exist in the codebase: C won, and P7 then deleted the graph
read path outright. They are reproduced inline below so this stays runnable —
a benchmark that cannot be re-run is a claim, not evidence.

Correctness first: B and C must describe the SAME network. The comparison is
on node ids/coordinates and edge endpoints, read out of each representation,
because "faster" is only interesting once they agree.

Usage:
    PYTHONPATH=src python bench/bench_network_source.py <artifact_dir> [repeats]
"""

from __future__ import annotations

import gc
import resource
import sys
import time
from pathlib import Path

import pyarrow.parquet as pq


def _rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes, Linux kilobytes.
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def _attrs(artifact_dir: Path) -> dict[str, str]:
    # Read the real CRS off the artifact. Hardcoding one made C refuse outright
    # — it VALIDATES the edge table's CRS against the sentinel's `target_crs`,
    # which B does not, and that difference is itself a result (see the report).
    import geopandas as gpd

    edges = str(artifact_dir / "edges.parquet")
    crs = gpd.read_parquet(edges, columns=["geometry"]).crs
    return {
        "nodes_path": str(artifact_dir / "nodes.parquet"),
        "edges_path": edges,
        "target_crs": crs.to_string() if crs is not None else "EPSG:4326",
        "artifact_sha256": "bench",
    }


def _timed(label: str, fn, repeats: int) -> tuple[float, float, object]:
    """Slowest-discarded mean over `repeats`, plus peak RSS delta."""
    best: list[float] = []
    out = None
    before = _rss_mb()
    for _ in range(repeats):
        gc.collect()
        t0 = time.perf_counter()
        out = fn()
        best.append(time.perf_counter() - t0)
    after = _rss_mb()
    best.sort()
    keep = best[:-1] if len(best) > 2 else best
    mean = sum(keep) / len(keep)
    print(f"  {label:<34} {mean * 1000:9.1f} ms   peak RSS +{after - before:6.1f} MB")
    return mean, after - before, out


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    artifact_dir = Path(sys.argv[1])
    repeats = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    attrs = _attrs(artifact_dir)

    n_nodes = pq.ParquetFile(attrs["nodes_path"]).metadata.num_rows
    n_edges = pq.ParquetFile(attrs["edges_path"]).metadata.num_rows
    size_mb = sum(Path(attrs[k]).stat().st_size for k in ("nodes_path", "edges_path"))
    print(f"\nartifact: {artifact_dir}")
    print(f"  {n_nodes:,} nodes / {n_edges:,} edges / {size_mb / 1e6:.1f} MB on disk")
    print(f"  {repeats} repeats, slowest discarded\n")

    from ghsci.spatial import network_io

    # --- cold: each call re-reads. The LRU is what C is partly selling, so it
    # is cleared between repeats to measure the underlying read, then measured
    # again warm to show what the cache actually buys.
    print("COLD (cache cleared each call)")

    def cold_tables():
        network_io._read_network_tables_cached.cache_clear()
        return network_io.network_tables_from_sentinel_attrs(dict(attrs))

    def cold_graph():
        # Inlined: this is what `graph_from_sentinel_attrs` did before P7.
        import geopandas as gpd
        import osmnx as ox

        nodes_gdf = gpd.read_parquet(attrs["nodes_path"]).set_index("osmid")
        edges_gdf = gpd.read_parquet(attrs["edges_path"]).set_index(["u", "v", "key"])
        if nodes_gdf.crs is None:
            nodes_gdf = nodes_gdf.set_crs(attrs["target_crs"])
        if edges_gdf.crs is None:
            edges_gdf = edges_gdf.set_crs(attrs["target_crs"])
        return ox.graph_from_gdfs(
            nodes_gdf, edges_gdf, graph_attrs={"crs": attrs["target_crs"]}
        )

    t_graph, m_graph, graph = _timed("A. osmnx graph (original)", cold_graph, repeats)
    t_tables, m_tables, tables = _timed(
        "C. canonical tables (branch)", cold_tables, repeats
    )

    # B returned paths only; the caller then read them. Measured as the read the
    # caller had to do, so the three numbers describe the same delivered work.
    import geopandas as gpd

    def cold_paths():
        nodes = gpd.read_parquet(attrs["nodes_path"])
        edges = gpd.read_parquet(attrs["edges_path"])
        return nodes, edges

    t_paths, m_paths, paths_out = _timed(
        "B. paths + read_parquet (main #152)", cold_paths, repeats
    )

    print("\nWARM (cache intact — C only; A and B have no equivalent)")
    _timed(
        "C. canonical tables, cached",
        lambda: network_io.network_tables_from_sentinel_attrs(dict(attrs)),
        repeats,
    )

    # --- do B and C describe the same network? -------------------------------
    print("\nAGREEMENT")
    b_nodes, b_edges = paths_out  # type: ignore[misc]
    c_nodes, c_edges = tables.nodes, tables.edges  # type: ignore[union-attr]

    checks: list[tuple[str, bool, str]] = []
    checks.append(
        (
            "node count",
            len(b_nodes) == len(c_nodes),
            f"{len(b_nodes)} vs {len(c_nodes)}",
        )
    )
    checks.append(
        (
            "edge count",
            len(b_edges) == len(c_edges),
            f"{len(b_edges)} vs {len(c_edges)}",
        )
    )

    # Node identity + position: C drops the redundant Point geometry, so compare
    # on x/y, which is what both the walk and routing actually consume.
    try:
        bx = b_nodes.set_index("osmid")[["x", "y"]].sort_index()
        cx = c_nodes.set_index("osmid")[["x", "y"]].sort_index()
        same_ids = list(bx.index) == list(cx.index)
        max_dx = float((bx - cx).abs().to_numpy().max()) if same_ids else float("nan")
        checks.append(("node ids", same_ids, "identical" if same_ids else "DIFFER"))
        checks.append(("node coords", max_dx == 0.0, f"max |delta| = {max_dx}"))
    except Exception as exc:  # noqa: BLE001 - a shape mismatch IS the finding
        checks.append(("node compare", False, f"{type(exc).__name__}: {exc}"))

    try:
        be = b_edges.set_index(["u", "v", "key"]).sort_index()
        ce = c_edges.set_index(["u", "v", "key"]).sort_index()
        same_e = list(be.index) == list(ce.index)
        checks.append(("edge endpoints", same_e, "identical" if same_e else "DIFFER"))
        if same_e and "geometry" in be and "geometry" in ce:
            same_geom = bool(be.geometry.geom_equals_exact(ce.geometry, 0).all())
            checks.append(
                ("edge geometry", same_geom, "exact" if same_geom else "DIFFER")
            )
    except Exception as exc:  # noqa: BLE001
        checks.append(("edge compare", False, f"{type(exc).__name__}: {exc}"))

    for name, ok, detail in checks:
        print(f"  {'OK  ' if ok else 'FAIL'}  {name:<16} {detail}")

    print("\nSUMMARY")
    base = t_graph
    for label, t, m in (
        ("A. osmnx graph", t_graph, m_graph),
        ("B. read_parquet", t_paths, m_paths),
        ("C. canonical tables", t_tables, m_tables),
    ):
        print(
            f"  {label:<22} {t * 1000:9.1f} ms  ({base / t:5.1f}x vs graph)  +{m:6.1f} MB"
        )

    return 0 if all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
