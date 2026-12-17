# Legacy fold on NumPy + one numba kernel: spike S2-0 (2026-10-27)

> Historical record (2026-10-27). The spike scripts it cites (`scripts/columnar_fold_spike*.py`) now live in git history only.

## Decision

**GO.** A columnar engine reproduces the OSMnx/networkx fold (directed build, simplify, `to_undirected`, dead-end prune) **bit for
bit** on three cities, 16 option combinations and 28 random sub-regions, and builds Greater London in **16 s instead of 246 s**
with **5.1 GiB instead of 11.9 GiB**. This clears the stop rule of the Stage 2 plan
(`~/.claude/plans/what-do-you-suggest-snoopy-beaver.md`, S2-0). Nothing here is production code: the engine is a spike under
`scripts/`, wired to nothing.

## What was compared

Oracle: `NetworkLoader._build_graph` with `legacy_fold` (the merged Stage 1 path, OSMnx 2.1.1 + networkx) followed by
`write_network_parquet(highway=True)`. Engine: `scripts/columnar_fold_spike_engine.py`. Equality is `legacy_network_sha256` over the
written tables (nodes with `street_count`, edges with `u, v, key, length, geometry, highway`) **and** the five fold counters
(`arcs_read`, `merged_distinct_ways`, `streets_folded`, `edges_pruned`, `nodes_pruned`).

| Input | Oracle | Engine | Result |
|---|---|---|---|
| Las Palmas 2025 (`legacy_v4_16`, defaults) | 6.5 s | 0.6 s | **equal**, 11,979 nodes / 17,365 edges (legacy's own counts); sha `497a6dbd…` |
| Olomouc 2025 | 18.5 s | 1.1 s | **equal**, 35,884 / 50,378; sha `133b110b…` |
| Greater London (2,711,675 selected nodes) | 290.6 s, 11.86 GiB | 17.4 s, 5.11 GiB | **equal**, 570,360 / 797,908; sha `e02d7ff2…`; counters 1,609,895 / 1,883 / 846,082 / 48,174 / 48,174 |
| Las Palmas, 16 combinations of `simplify` x `retain_all` x `connection_threshold` x dangle prune | | | **16 of 16 equal** (hash and counters) |
| 40 random discs (250-3,000 m) inside the Las Palmas region, seed 7 | | | **28 equal, 0 different**, 7 empty-network errors (below), 5 empty discs skipped; the set-order detector never fired |

Oracle times include the OSM extract and XML hop. The London oracle ran partly alongside the combination test, so its time is above the
246 s measured on a quiet machine on 2026-10-17; the memory figure is the process peak.

### Greater London, engine stages (one run, macOS arm64, Python 3.13, NumPy 2.5.3, quiet machine)

| Stage | s | Notes |
|---|---:|---|
| read (DuckDB `ST_ReadOSM`, ways, nodes) | 3.7 | 672,529 ways, 2,711,675 nodes |
| arcs in OSMnx creation order, keys, lengths | 1.6 | 5,672,109 arcs |
| truncate to the guarded polygon (OSMnx's own `_intersect_index_quadrats`) | 2.5 | exact by construction |
| largest weak component | 0.2 | |
| simplify: index and endpoints | 3.8 | `np.unique`/`lexsort`, `pyrosm.detect_endpoints` |
| simplify: **numba walk** | **0.3** | 931,542 paths; not a bottleneck, so the NumPy-frontier fallback is not needed |
| simplify: assemble, rings | 1.9 | |
| truncate region, component, fold, prune | 1.1 | |
| project and build tables | 1.1 | |
| hash (`legacy_network_sha256`) | 1.3 | |
| **total** | **17.4** | peak RSS 5.11 GiB |

## Findings that change the plan

1. **Input-order contract.** DuckDB cannot verify file order: on the sorted London prepared PBF, a `lag(id) OVER (ORDER BY rowid)` check
   reports 2,195 inversions at chunk boundaries, because `ST_ReadOSM` returns parallel chunks and `rowid` is not file order. The PBF header
   does say `sorting: Type_then_ID` on all three files (London prepared, Las Palmas upload, Geofabrik London). The engine sorts by id
   itself, which is the legacy (Overpass) order, so it does not need the file to be sorted. Proposal for S2-1, to confirm: the engine
   ignores file order and refuses **duplicate ids** among the selected elements (a cheap SQL check, plus the header's
   `has_multiple_object_versions`); the oracle keeps its stricter check. This replaces the plan's "refuse with `osm_pbf_unsorted`".
2. **Empty-network errors.** In 7 discs the oracle raises `NetworkExtractionError` (`osm_network_graph_empty` x5,
   `osm_network_filter_empty` x2) and the spike raises a generic `ValueError`/`IndexError`. No values differ. S2-3 maps every empty
   condition to the oracle's codes.
3. **numba cache.** With a read-only package directory numba falls back to the user cache directory (`~/Library/Caches/numba` here,
   `~/.cache/numba` on Linux), so the image needs a writable `$HOME` only; confirm in the container in S2-4.
4. **Lengths.** `ox.distance.great_circle` returned the same bits for any array order, any chunking and swapped endpoints (2,000,003 random
   segments, NumPy 2.5.3, arm64); the scalar call differs from the vector call in 8 of 20,000. The engine calls it on whole arrays only.
   SIMD behaviour is platform specific: keep a test on the CI platform. Simplified lengths are a plain sequential float64 sum in path
   order inside the kernel, as in OSMnx (`np.float64` operands).
5. **Set-order detector.** Never fired in 3 cities, 16 combinations or 35 discs; fallback is expected to be rare. The estimate of its rate
   on small or fragmented regions still comes from the S2-3 fuzz, not from this sample.

## Caveats

- One London run per side; macOS arm64; Linux deployment hardware not measured (the plan's gate is on Linux).
- The spike reads with the existing selection SQL but returns arrays; guarded-polygon membership is done in Python (2.5 s) instead of SQL.
- Not covered yet: shuffled-order and duplicate-id PBFs, MultiPolygon regions, a high-latitude city, an archipelago, parallel one-way
  fuzz, `hypothesis` tests, error-code parity, telemetry, wiring. Those are S2-1..S2-5.
- Lines of the engine that matter for review: the walk kernel (`walk_paths`), `build_arcs` (arrival order, keys), `simplify`
  (key assignment, ring removal), `fold_prune` (fold and prune), `tables` (projection, geometry).

## Reproduce

```bash
PYTHONPATH=src python scripts/columnar_fold_spike.py lp both          # also: olo, london (needs psql + local data)
PYTHONPATH=src python scripts/columnar_fold_spike_combos.py lp        # 16 option combinations
PYTHONPATH=src python scripts/columnar_fold_spike_discs.py lp 40 7    # random sub-regions
```
