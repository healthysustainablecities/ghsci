# Vectorized loaders + raster-native population — implementation plan

**Status:** approved for implementation on `perf/metro-scale-loaders`
**Evidence base:** `reports/METRO_SCALE_LOADERS_BENCH_2026-08-11.md` (measured
baseline, prototypes, parity results; `bench/` harness on this branch)
**Owner conventions honoured:** PR-per-phase, exact-parity gates, zero
non-succeeded tasks per verification run, scalar-reference-as-oracle pattern
(`_iterate_pixels_scalar_reference`), Arrow bulk-insert storage posture.

## 1. Goal and non-goals

Goal: make metro-scale regions (Greater Melbourne, ~10,000 km², ~1.6 M grid
cells, ~2–3 M sample points) first-class:

| Metric (Melbourne scale) | Today | Target after P0 phases |
|---|---:|---:|
| grid + sample-point derive CPU | ~107 s (M4 Max; slower on servers) | **< 15 s** |
| peak derive RSS (both loaders) | ~14 GB combined | **< 4 GB** |
| persisted rows for a mostly-rural GCCSA | ~5 M | ~1.5 M (threshold pre-emit) |
| graph rebuild inside sample-point task | minutes + RAM spike | **removed** |

Non-goals (explicitly out of scope here):

- De-materializing the vector grid entirely (map serving from raster tiles,
  closure redesign) — separate product decision; this plan keeps `grid_cell`
  rows as the canonical vector layer.
- Changing any published methodology: 30 m spacing, fraction-weighted
  boundary treatment, nodata policies, threshold semantics all unchanged.
- Touching the DuckDB serialization/safety model.

## 2. Where the cost lives (recap)

Both hot loaders end in per-item Python: 3 pydantic writes + WKB hex per item,
per-cell pyproj `Geod` area, per-point STRtree queries, plus an osmnx
`graph_from_gdfs` rebuild the sample-point task doesn't actually need. The
prototype work proved array-op equivalents with **byte-exact (raster) /
physical-exact (points)** outputs and 10–12× wall, 2–5× RSS gains.

## 3. Design decisions

**D1 — legacy path stays as oracle and fallback.** The repo already keeps a
scalar reference as the raster test oracle. Extend that pattern: the current
per-item implementations remain in-tree, exercised by parity tests against the
vectorized paths, and (until P7) selectable at runtime via `GHSCI_LEGACY_EMIT=1`
(env escape hatch, logged loudly) until P7 removes them. No silent switch: the
task telemetry records which path ran.

**D2 — per-loader `impl_version` joins the idempotency key.** Today
`ingestion_idempotency_key` hashes project/source/params/upstreams/
`code_version` (a job-level constant). A loader whose emit semantics change
(sample-point walk order) must not rehydrate a stale no-op manifest. Add
`impl_version: str` to `LoaderSpec` (default `"1"`), fold it into the key, bump
it only in loaders whose output identity changes (SamplePointLoader → `"2"` in
P3). Effect: precisely the affected loader re-keys once per project on first
apply after upgrade; every other loader keeps warm no-op reuse. The orphan
sweep already retires the previous generation (same mechanism as an AOI
change). Document the one-time churn in CHANGELOG.

**D3 — two-stage emit migration.** Stage 1 (P2/P3): vectorize the *compute*
(geometry, areas, fractions, containment) but still emit pydantic
`FeatureWrite` lists — zero interface change, 2–4× wall, full parity
comparable object-for-object. Stage 2 (P5): columnar batches
(`CuratedWriteBatch.columnar`: pyarrow tables per kind) with the storage layer
consuming Arrow directly and pydantic materialization dropped from the hot
path. Stage 2 is where the remaining ~70 % of emit cost (measured
pydantic-vs-arrow gap) and the RSS win land. Splitting stages keeps each PR's
parity argument one-dimensional: P2/P3 prove "same values, faster compute";
P5 proves "same rows, no per-item objects".

**D4 — pre-emit threshold is an exact `ThresholdFilter` mirror.** When (and
only when) `RasterGridLoaderParams.threshold.enabled`, apply the numpy
equivalent of `ThresholdFilter.keep` (`round(v) if round_value else v` `>=
value`; missing-attr → `on_missing`) *before* emit. The Filter phase still
runs (idempotent second pass). Gate: `emit(mask(pixels)) ==
filter(emit(pixels))` — an explicit property test plus the parity suite. Off
by default exactly as today; the resolver decides policy, not the loader.

**D5 — sample-point identity is redefined once, deliberately.** Legacy
`point_index` depends on `graph.edges()` adjacency order (empirically:
node-first-appearance-in-edges-table; verified 0/34,143 pairs off on Las
Palmas). The vectorized walk uses deterministic parquet row order + the same
reciprocal-direction rule, so the *physical point set is identical* (proven:
111,365/111,365, geometry Δ 0.0 m, containment and populations identical) but
counters — and therefore `source_record_ref` / uuid5 ids — shift. Decision:
accept a one-time re-key under D2's `impl_version` bump rather than emulate
adjacency order forever. Parity for P3 is defined at the physical level:
(undirected edge, along-edge position, geometry, containment cell,
cell_population). Replay/scenario docs get a note; scenarios pin ids only
within a generation, and the M6 retire-then-insert rule already covers
cross-generation id churn.

**D6 — CRS dispatch with explicit scope.** Vectorized raster path serves
north-up EPSG:4326 rasters (every shipped population preset). Anything else
dispatches to the legacy path with a log line naming why. The row-cached
geodesic area shortcut (measured Δ 0.0 — longitude-translation invariance) is
valid only on that lattice, so the dispatch is a correctness guard, not just a
perf split. A later phase may vectorize the densify+reproject path for
projected rasters; not needed for the population presets.

**D7 — all three nodata policies implemented vectorized.** `"zero"` (preset
default) is a mask-and-substitute; `"missing"` writes null observations for
in-region NaN cells; `"error"` must raise on the FIRST offending pixel in
row-major order — vectorized as `argmax` over the offending mask per stripe,
stripes already walk top-to-bottom, so determinism is preserved and tested.

**D8 — raster-native population as a consumer API, not a loader rewrite.**
*Not adopted; removed:* no consumer ever adopted it (see P6), so the module and
its gates were deleted in the 2026-10 dead-code sweep. The original sketch:
`ghsci/spatial/population_surface.py`: `PopulationSurface(cog_path)` with
`values_at(points_4326) -> ndarray` and
`regional_total(region_4326, fractional=True) -> float` (the bench
`proto_raster_native` hardened: window-batched reads for huge AOIs, exact
row/col arithmetic shared with cell construction so point→cell assignment is
tie-consistent with containment). Consumers opt in where cheap wins live:
sample-point `cell_population` stamping under `grid_method="raster_pixels"`
(pixel == cell by construction), and regional population aggregates.
`exactextract` considered and deferred: adds a native dep for a 0.05 %
boundary delta our geodesic-fraction code already handles better.

## 4. Phases (one PR each, independently revertable)

**P1 — scaffolding + test substrate. [DONE — commit cca7a8c]**
`impl_version` in `LoaderSpec` + idempotency key (all loaders default `"1"`,
no behaviour change); port the bench parity harness into
`tests/perf_parity/`: micro-raster fixtures (tiny synthetic 4326 GeoTIFFs
committed, plus the scalar-oracle equality), micro street networks
(lattice + a real-artifact-shaped fixture), physical-point comparator from
`bench/bench_proto_points.py`. Perf smoke marks (`GHSCI_BENCH_SCALE`) wired
into `tests/perf/` per BENCHMARKS.md.
*Gate:* full suite green; key change proven inert (same fingerprints for
`impl_version="1"`).

**P2 — raster vectorized derive (stage-1 emit). [DONE — commit cca7a8c]**
`iterate_pixels_vectorized` gains the array-op core from
`bench/proto_raster.py` (bulk predicates, row-cached geodesic areas, bulk WKB,
boundary-only geodesic intersections), D6 dispatch, D7 policies. Pydantic emit
kept. Legacy body preserved as `_iterate_pixels_legacy` (oracle + fallback).
*Gate:* byte parity vs oracle on micro fixtures + 20 km GHS tile job in the
perf suite; `nodata_policy="error"` first-pixel determinism test;
sweep corpus green; measured ≥2× at 20 km recorded in the PR.

**P3 — sample-point vectorized derive (stage-1 emit). [DONE — commit 2ba4f50]**
`SamplePointLoader.derive` walks the network GeoParquet directly (drop
`_load_network_graph` from this loader; the graph cache still serves
indicators). Reciprocal rule, exact-multiple distances, bulk interpolate/
locate, bulk containment, one-transform cell reprojection — from
`bench/proto_points.py`. `impl_version="2"` (D2/D5), CHANGELOG note on the
one-time re-key. `origin_model="grid"` path untouched (already cheap).
*Gate:* physical parity (all points: geometry Δ < 1e-6 m, same containment
cell, same cell_population, same clip decisions) vs legacy on lattice + real
network fixture; `dedup_coincident` / `clip_to_grid_cells` /
`exclude_open_space` each covered by a vectorized-equivalence test; sweep
green; Turin-fixture indicator sentinels exact (the three value-parity
sentinels from the 2026-08-08 optimization discipline).

**P4 — pre-emit threshold (D4). [DONE — commit 1a8ecbd]**
Numpy mirror of `ThresholdFilter` inside the raster path when enabled; same
for the sample-point origin threshold only if profiling still shows it
mattering after P3 (it likely doesn't — points are already cheap to skip at
emit).
*Gate:* mask-vs-filter identity property test; row counts identical for
enabled and disabled threshold configs.

**P5 — columnar batch (stage-2 emit). [DONE]**
`CuratedWriteBatch` grows optional Arrow payloads; loaders emit them; the
runner's Filter/Expectation phases get columnar implementations (threshold
masks, count floors); `apply_curated_write_batch` consumes Arrow straight into
the existing `bulk_insert_arrow` scaffolding; `applied` row contract for
downstream loaders (sample_point reads grid rows) served from the insert
result exactly as today. Pydantic materialization survives only for loaders
that never opted in.
*Gate:* row-level DB equality (digest_current_features per type) between
stage-1 and stage-2 runs of the same project; RSS gate (< 4 GB Melbourne-scale
synthetic); e2e suite green.

**P6 — raster-native population consumers (D8). [DONE; module removed 2026-10, never adopted]**
*Deviation from the original D8 sketch:* the sample-point loader was NOT
rewired to stamp ``cell_population`` from the COG — after P5 the stamp costs
one dict lookup per point, so rewiring adds a second population source (and a
rim-of-grid semantic risk) for zero measured win. ``PopulationSurface`` ships
as the consumer API with both gates proven; consumers adopt it where a read
avoids materializing/scanning the grid. The edge-tie gate is
covering-membership, not lowest-index: adjacent cells' shared edges differ by
float ulps, so the covering winner on an exact edge is oracle-arithmetic
noise — off-edge agreement is 100 %.
`PopulationSurface`; sample-point `cell_population` from the COG under
`raster_pixels` (tie-consistent row/col arithmetic); regional totals for
aggregates that only need the sum. Vector-grid path remains the
non-`raster_pixels` fallback.
*Gate:* stamp equality vs containment-derived values on fixtures (100 %
after tie-consistency, not 99.9 %); regional totals vs
fraction-weighted cell sums ≤ 1e-9 relative on the same lattice definition.

**P7 — cleanup.** After one deployed release with telemetry showing zero
legacy-path activations: delete legacy bodies, drop the env flag, keep the
scalar oracle only where it already lived (tests).

## 5. Verification matrix (every phase)

1. `make test-all` (unit / contract / integration / e2e) — zero failures.
2. Parity suites of the phase's gate — exact, not tolerance, wherever the
   legacy path is bit-reproducible (raster); physically exact for points.
3. Sweep corpus (`tests/sweep`, run per its README — no make target), with the
   standing rule: **zero non-succeeded tasks**, optional-task failures are
   failures.
4. Perf: `GHSCI_BENCH_SCALE=medium make test-perf` regression bounds + the
   branch bench harness re-run at 20 km / lattice-200 recorded in each PR.
5. RSS sampled via the existing task telemetry (ef82591) — budgets in PR
   description.
6. Fingerprint discipline: phases that must not re-key prove identical
   idempotency keys; P3 proves the re-key happens exactly once and orphaned
   generations retire.

## 6. Risk register

| Risk | Mitigation |
|---|---|
| Stale no-op manifest rehydrates old outputs after semantics change | D2 `impl_version` in the key; P1 lands it before any semantic change |
| Sample-point id churn breaks a consumer that cached ids | ids are generation-scoped by design (M6); CHANGELOG + release note; re-key touched loader only |
| Float drift between exact-multiple distances and legacy accumulated `d += interval` | Physical parity measured Δ 0.0 m on real network; property test with adversarial edge lengths (`k * interval ± ulp`) pins the end-of-edge inclusion rule |
| `nodata_policy="error"` loses first-pixel determinism | Dedicated ordering test per stripe boundary |
| Non-4326 rasters silently mis-served | D6 dispatch + log + test that projected fixtures take the legacy path |
| DuckDB `applied` contract drift in P5 | Row-digest equality gate stage-1 vs stage-2; contract tests on `applied` shape |
| Memory spike from holding all WKB before insert | P5 accumulates per-stripe Arrow record batches; budget test at Melbourne-scale synthetic |
| Swap-death on small servers persists via persist path | P5 Arrow-direct insert; RSS telemetry gate; workload estimator (separate roadmap item) |

## 7. Rollout / rollback

Each phase: PR from this branch, sweep + parity evidence pasted in the PR,
deploy to the remote server behind its normal release flow.
`GHSCI_LEGACY_EMIT=1` reverted the hot paths at runtime without a rollback (removed in P7)
deploy (P2–P4). P5 ships with the stage-1 emit retained as the flag target.
P3's re-key is forward-only (rollback re-keys back — same one-time cost).

## 8. Acceptance (end state)

A Greater-Melbourne-scale project on an 8–16 GB server: population grid +
sample points derive in ≤ 15 s CPU with ≤ 4 GB combined peak RSS, no osmnx
rebuild in the loader, persisted row count matching the enabled threshold, and
the full data-preparation phase (warm sources) under 5 minutes — with
indicator values byte-identical to the pre-change pipeline everywhere the
methodology is unchanged.
