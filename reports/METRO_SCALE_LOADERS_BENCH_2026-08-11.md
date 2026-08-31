# Metro-scale loader performance — measured baseline, prototypes, recommendation

> Historical record (2026-08-11). The harnesses it cites (`bench/bench_baseline.py`, `bench/bench_e2e.py`, `bench/bench_tiles.py`, `bench/bench_network_source.py`) were one-shot decision tools and now live in git history only.

**Date:** 2026-08-11
**Branch:** `perf/metro-scale-loaders` (worktree off `main` @ 150c451)
**Trigger:** Greater Melbourne (~10,000 km² GCCSA) reported ~30 min in the
population-grid + sample-points data-preparation steps on a remote server.
**Machine:** Apple M4 Max, 16 cores, 64 GB. All numbers below from this machine;
a small remote server is strictly worse (see the memory column).
**Harness:** `bench/` on this branch; results in `bench/results/baseline.jsonl`.

## Method

The two hot paths were benchmarked as pure functions on real inputs, no app:

- **Population grid** — production `iterate_pixels_vectorized` (the
  `raster_pixels` default) over the locally cached GHS-POP 3-arcsec Europe tile
  (`ghsl_E2025_R5_C19.tif`), square regions centred on Turin from 5×5 km up to
  **100×100 km = Greater-Melbourne area**, measured directly (no extrapolation).
- **Sample points** — production `SamplePointLoader.derive` on (a) the real Las
  Palmas network artifact (24.8k nodes / 68.4k directed edges) and (b) synthetic
  reciprocal street lattices up to 1.27 M points, with the graph rebuild timed
  separately via the loader's own lru key. Production param mirror
  (30 m interval, EPSG:4326 grid storage, analysis-region clip, pop threshold).

Fixture cells for the sample-point runs follow RasterGridLoader's storage
contract (EPSG:4326 WKB), so the loader's real per-cell reproject is paid.

## Baseline (current production code, `main`)

| Bench | Items | Wall | Per item | Peak RSS |
|---|---:|---:|---:|---:|
| raster 5 km | 4,235 cells | 0.3 s | 65.8 µs | 0.2 GB |
| raster 20 km | 66,619 cells | 2.5 s | 38.3 µs | 0.5 GB |
| raster 80 km | 1,053,723 cells | 42.6 s | 40.5 µs | 5.1 GB |
| **raster 100 km (Melbourne area)** | **1,647,633 cells** | **66.7 s** | 40.5 µs | **8.2 GB** |
| points Las Palmas (real net) | 111,365 pts / 35k cells | 4.0 s + 0.5 s rebuild | 35.7 µs | 0.8 GB |
| points lattice 200 | 316,609 pts | 9.4 s | 29.7 µs | 1.7 GB |
| **points lattice 400** | **1,274,406 pts** | **38.1 s + 2.2 s rebuild** | 29.9 µs | **5.6 GB** |

Scaling is clean-linear in items (µs/item flat from 20 km up), so a
Melbourne-sized run (~1.6 M cells, ~2–3 M points) costs **~2–4 min of derive
CPU alone** — before persistence.

### Why the user sees ~30 min, not ~3 min

1. **Derive is only one slice of the task.** Production Turin telemetry
   (`reports/PERFORMANCE_REVIEW_PIPELINE_TURIN_2026-08-07.md`): raster task
   27.9 s total at 38.5k cells, of which derive is ~1.5 s at the measured
   40 µs/cell — the rest is fetch, validation, Arrow conversion, DuckDB
   insert, retire/orphan sweeps. All of those also scale with row count
   (1.65 M features + 1.65 M observations + 1.65 M relationships).
2. **Memory.** Peak RSS at Melbourne scale is **8.2 GB (grid) and ~6 GB
   (points)** just for derive, because every cell/point becomes three pydantic
   objects plus WKB strings held in lists. A remote server with 8–16 GB starts
   swapping — wall time then decouples from CPU entirely. This is the most
   likely "half hour" amplifier.
3. GHS-POP fetch for a fresh AOI (~170 MiB+ per tile) and the graph rebuild
   (`graph_from_gdfs`) add first-run minutes.

## Prototype A — vectorized emit paths (same architecture, same outputs)

`bench/proto_raster.py`, `bench/proto_points.py`. Replace per-item Python with
array ops; two emit modes: `pydantic` (identical objects, drop-in) and `arrow`
(columnar, feeds storage's existing `bulk_insert_arrow` directly, no per-item
objects ever built).

Key tricks, all parity-proven:

- geodesic cell area computed **once per raster row** (latitude-invariant on a
  north-up 4326 lattice) instead of per cell — measured **exact** (delta 0.0);
- overlap fractions via bulk prepared `covers`/`intersects`; only true boundary
  cells pay a geodesic intersection;
- sample points: read edges GeoParquet directly — **no osmnx graph rebuild at
  all** — bulk `line_interpolate_point` for every point on every edge, bulk
  STRtree containment, cells reprojected as one coordinate-array transform;
- the reciprocal-edge direction rule reverse-engineered and replicated
  (first-appearance-in-edges-table rank; verified 0/34,143 pairs off on the
  real Las Palmas artifact).

### Parity

| Check | Result |
|---|---|
| raster 5 km + 20 km vs production | **byte-identical**: refs, WKB geometry, values, fractions (max Δ 0.0), areas (max Δ 0.0), counts |
| points lattice + Las Palmas vs production | **exact physical parity**: same 111,365/111,365 points, geometry max Δ 0.0 m, containment cells identical, cell populations identical |
| points caveat | `point_index` (and so `source_record_ref`) is a walk-order counter; the prototype's order differs → **one-time id re-key on upgrade** (same class of churn as any AOI change; orphan sweep already handles it). Values/geometry unaffected. |

### Speed and memory at Melbourne scale (clean processes)

| Path | Baseline | Proto pydantic | Proto arrow | Gain (arrow) |
|---|---:|---:|---:|---:|
| grid, 1.65 M cells | 66.7 s / 8.2 GB | 29.4 s / 7.5 GB | **6.3 s / 1.55 GB** | **10.6× faster, 5.3× smaller** |
| points, 1.27 M pts | 40.3 s / 5.6 GB | 14.1 s | **3.2 s / 2.4 GB** | **12.6× faster, 2.3× smaller** |

The pydantic-vs-arrow gap shows ~70 % of remaining cost is per-item pydantic
model construction — the arrow mode is the end-state worth building
(storage already ingests Arrow; see `storage/duckdb/feature.py`).

Prototype stage breakdown (points, 1.27 M, arrow): containment 1.1 s,
emit 1.1 s, everything else < 0.2 s each. Nothing left that scales badly.

## Prototype B — raster-native population (the "why not raster?" option)

`bench/proto_raster_native.py`. Population stays a COG; downstream consumers
computed on demand:

| Operation | Melbourne scale | Wall |
|---|---|---:|
| per-origin population (origin threshold input) | 2.5 M points, bulk pixel lookup | **0.06 s** |
| regional population total (fraction-weighted zonal) | 10,000 km², 1.65 M px | **0.05 s** |

Value parity vs the materialized vector grid (20 km, 66.6k cells):

- zonal total: 1,303,373 vs 1,304,031 → **0.05 % relative delta**, from the
  prototype's planar boundary fractions + center-based interior mask;
  `exactextract` (not installed here) computes exact coverage fractions and
  would close most of it. Production's geodesic-vs-planar fraction difference
  at 100 m pixels is O(1e-6) — negligible.
- per-point population: 200k random points, **99.9 % exact**, 0.1 % differ at
  pixel-boundary ties (floor-assignment vs STRtree lowest-index-wins);
  scientifically nil (adjacent-pixel value at the shared edge), and removable
  by reusing the same row/col arithmetic as cell construction.

## Reconciliation with the Melbourne report

Current all-in scaling from Turin telemetry: ~0.7 ms/cell for the whole raster
task (derive + persist + bookkeeping). At 1.65 M cells that alone is ~19 min
on server-class hardware, before sample points, swap pressure, or fetch —
consistent with the reported "half hour for the two steps." The prototypes
attack every scaling term: derive (10×), object memory (5×), and — via Arrow
emit — the persist-side conversion.

## Recommendation

Layered, in order; each independently shippable and parity-gated:

1. **P0 — land the vectorized emit paths with Arrow-direct output** (prototype
   A, arrow mode) behind the existing loader interfaces:
   `CuratedWriteBatch` grows an optional columnar payload consumed by
   `bulk_insert_arrow` without the pydantic detour. Expected effect at
   Melbourne scale: grid+points derive **≈ 107 s → ≈ 10 s**, peak RSS
   **≈ 14 GB → ≈ 4 GB**, persist conversion cost collapses. This makes metro
   runs survive on ordinary remote servers.
   Accept: byte parity on raster (already proven at 20 km), physical parity on
   points + documented one-time id re-key, sweep-corpus green, RSS gate.
2. **P0 — pre-emit population threshold** (one numpy mask in the grid path when
   the ingest threshold is enabled): metro AOIs are mostly zero-population
   cells; dropping them before emit cuts rows/DB/tiles by ~3–4× at GCCSA scale.
   Config-level, no science change (threshold semantics already exist).
3. **P1 — raster-native population for the two on-demand consumers** (origin
   population + regional totals) using the COG directly (0.06 s / 0.05 s at
   metro scale). Keep materialized grid cells for what genuinely needs vector
   rows (choropleth serving, containment closure) — ideally only cells above
   the population threshold. Full de-materialization of the grid is NOT
   required to fix performance once (1) and (2) land; treat it as a separate
   product decision (map serving from raster tiles, closure redesign).
4. **Also fixed by (1) for free:** the sample-point loader stops rebuilding the
   osmnx graph entirely (reads GeoParquet directly) — removes the
   `graph_from_gdfs` cost and its memory spike from this task (the graph cache
   still serves the accessibility indicators).

### Branch answer

Yes — this worktree branch is the right vehicle: prototypes + parity harness
live next to the code they'll replace, `main` stays clean, and the numeric case
is committed before any production change. Implementation lands as small PRs
from here (or cherry-picked to fresh branches per repo convention), each gated
on the parity checks above.

## Post-implementation: measured improvements (2026-08-12, branch tip 9099e1e)

End-to-end — derive **plus real DuckDB persist**, fresh project DB per run,
identical workloads, same machine (`bench/bench_e2e.py`; chain = raster grid
over the real GHS-POP tile, then sample points on a street lattice contained
by the just-persisted cells; outputs identical by the branch's parity gates).

**Same workload, both paths (40 km region: 264,563 cells + 318,400 points):**

| Stage | Legacy (pre-branch, `GHSCI_LEGACY_EMIT=1`) | Branch (columnar) | Speedup |
|---|---:|---:|---:|
| grid derive | 14.14 s | 1.91 s | 7.4x |
| grid persist | 36.69 s | 5.65 s | 6.5x |
| points derive (incl. graph rebuild in legacy) | 19.26 s | 2.97 s | 6.5x |
| points persist | 26.25 s | 5.41 s | 4.9x |
| **end-to-end** | **96.3 s** | **15.9 s** | **6.0x** |
| peak RSS | 7.87 GB | 2.61 GB | 3.0x |

**Melbourne scale (100 km region: 1,647,633 cells + 1,276,800 points +
1,276,800 containment edges), branch columnar path, absolute:**

| Stage | Wall |
|---|---:|
| grid derive | 17.1 s |
| grid persist | 37.5 s |
| points derive | 14.2 s |
| points persist | 23.7 s |
| **end-to-end** | **92.5 s** |
| peak RSS (both loaders, one process) | 11.2 GB |

The legacy path was not run at Melbourne scale: linear scaling of its 40 km
result predicts ~10 min of compute before the read-back ``IN``-list
superlinearity and swap pressure that produced the originally reported
~30 min on the user's server. Headline: the branch runs a ~6.2x larger
workload in the same wall time the legacy path needs for the 40 km one, and
the Melbourne two-loader data-preparation core is now ~1.5 minutes on
reference hardware.

Consumer-API additions measured separately: population under 2.5 M origins
0.06 s; exact fraction-weighted regional total over 10,000 km2 1.02 s
(``PopulationSurface``).

## Reproduce

```bash
# from the worktree root, venv python + worktree src
PYTHONPATH=src .../venv/bin/python bench/bench_baseline.py raster 5 20 100
PYTHONPATH=src .../venv/bin/python bench/bench_baseline.py points 100 400
PYTHONPATH=src .../venv/bin/python bench/bench_baseline.py laspalmas
PYTHONPATH=src .../venv/bin/python bench/bench_proto_raster.py parity 20
PYTHONPATH=src .../venv/bin/python bench/bench_proto_points.py laspalmas
PYTHONPATH=src .../venv/bin/python bench/bench_proto_native.py parity 20
```

Caveats: square test regions (a real GCCSA boundary adds boundary-cell work —
small fraction either way); DuckDB persist not re-measured here (cited from
Turin telemetry); prototype scope pins the raster path to EPSG:4326 north-up
products (the shipped population presets) — other CRSs keep the current path
until vectorized reprojection is added; `nodata_policy` variants beyond
`"zero"` unimplemented in the prototype (trivial to add).

## Post-review revalidation (2026-08-16)

The production columnar path was rerun after standardizing staging geometry on
binary WKB, replacing city-scale existing-row materialization with bounded
`fetchmany(100_000)` reconciliation, and fixing duplicated-index alignment in
reciprocal street endpoint lookup. The benchmark now reports produced counts
from terminal columnar batches (which deliberately do not reconstruct applied
Python rows) and measures identical reapplication separately.

Command:

```bash
/usr/bin/time -l env PYTHONPATH=src:. .venv/bin/python \
  bench/bench_e2e.py columnar 40 200
```

Representative 40 km workload, second run on the same workstation:

| Measure | Result |
|---|---:|
| Grid cells | 264,563 |
| Sample points | 318,400 |
| Containment relationships | 307,224 |
| Grid derive / cold persist | 1.44 s / 5.01 s |
| Sample-point derive / cold persist | 2.68 s / 2.90 s |
| **Cold derive + persist total** | **12.03 s** |
| Identical grid / sample-point reapply | 5.20 s / 2.00 s |
| Peak process RSS | 2,573.9 MiB |

The historical same-workload columnar result was 15.9 s and the pre-columnar
row path was 96.3 s, making this run 24% faster than the prior columnar result
and 8.0x faster than the row baseline. Peak RSS remains within the earlier
2.61 GB envelope. The command completed without an application memory-budget
event; host-level swap counters were unavailable inside the managed sandbox,
so no stronger no-swap claim is made from this local run.
