# GHSCI workflow pipeline performance review

**Scope:** data preparation through indicator computation

**Case study:** Turin project `0e6a6a23-fa8b-4b08-aecd-a03692a738e4`

**Measured workflow:** `a00f37c7-063a-48a3-9c7a-a32a429faa15`

**Review date:** 2026-08-07

**Review type:** code-path review plus forensic analysis of a completed production-like local run

## Executive conclusion

The available Turin run took **7 minutes 9.5 seconds**, not 20 minutes. The
reported 20-minute experience cannot be reproduced from the retained workflow
record, so it should be treated as a separate observation until its run ID or log
is identified. A 20-minute run is nevertheless plausible on an older code path,
an uncached/larger OSM source, a force-redownload run, or when timing includes
source discovery and setup outside the recorded workflow.

The measured 7:09 runtime is explainable, but it is not yet operationally good:

1. **The first-run OSM path is the largest bottleneck.** It consumes 189.4 s. A
   559 MiB north-west Italy PBF is downloaded, scanned repeatedly to create a
   reference-complete 17 MiB city extract, and then parsed to a 21 MiB
   GeoParquet file. The download took approximately 74.6 s and the Python/
   pyosmium extraction approximately 98 s.
2. **Indicator computation repeatedly materializes and fingerprints large input
   sets.** The worker does this before checking whether an identical result set
   already exists. Across 55 indicators, accumulated task time was 527.9 s;
   only 252.2 s occurred after result-set creation. The 275.7 s difference is
   mostly input resolution, fingerprinting, and waiting for serialized DuckDB
   access. Parallel scheduling reduces wall time but does not remove this work.
3. **The two neighbourhood-density indicators define the indicator critical
   path.** They occupy about 77 s of the 134.8 s indicator phase. They correctly
   share one expensive density computation through a lock/cache, but both still
   resolve large inputs and one worker waits for the shared result.
4. **Turin is a large workload under the current sampling model.** It has
   103,473 street sample points, 38,545 grid cells, and 2.41 million persisted
   indicator results. This is 3.5 times the sample-point count and 7.9 times the
   grid-cell count of the repository's medium benchmark fixture.
5. **The loader DAG is executed serially even when branches are independent.**
   Naively making all loaders concurrent would be unsafe because the process
   deliberately serializes DuckDB/native geospatial access. Source downloads,
   however, can be prefetched concurrently before the single-writer transform
   stage.
6. **PMTiles publication adds 19.0 s to data preparation.** It is a serving
   optimization with a dynamic-tile fallback, but it remains on the critical
   path of the canonical data-preparation phase.

The architecture is fundamentally viable. The main problem is not one bad
Dijkstra implementation; it is a combination of regional-source acquisition,
high-cardinality sampling, repeated materialization/fingerprinting, and work
that is placed unnecessarily on the user-visible critical path.

## Evidence and methodology

The review used:

- workflow, phase, event, and task timestamps in `data/global.sqlite`;
- the Turin project DuckDB copied read-only for table cardinality and result-set
  timing analysis;
- the worker diagnostic log and content-addressed artifact manifests;
- static tracing of the loader DAG, orchestrator, indicator worker, input
  resolver, fingerprint computation, DuckDB repositories, accessibility
  kernels, OSM preparation, and PMTiles publication;
- existing synthetic benchmark reports and the real OSM network-extraction
  benchmark under `reports/benchmarks/`;
- targeted unchanged-input measurements against a disposable Turin DB copy.

No production data or implementation code was changed.

### Measurement limitations

- The retained run did not enable `GHSCI_LOADER_TIMING`, so loader `derive`,
  validation, and persistence sub-phases cannot be separated except where
  artifact timestamps provide boundaries.
- Indicator result-set elapsed time starts **after** input resolution and
  fingerprinting. It combines kernel and persistence time; it does not split
  those two costs.
- Accumulated task times overlap because four indicator workers run
  concurrently. They are useful for attributing work and lock wait, but must not
  be summed as workflow wall time.
- The review does not claim that the retained 7:09 run is the same run the user
  experienced as 20 minutes.

## Measured baseline

### Workflow phases

| Phase | Wall time | Share of phase work |
|---|---:|---:|
| Data preparation | 292.337 s | 68.5% |
| Indicator computation | 134.764 s | 31.5% |
| Phase transitions/publication bookkeeping | 2.400 s | — |
| **End-to-end workflow** | **429.501 s (7:09.5)** | **100%** |

### Data-preparation tasks

| Task | Time | Share of data phase | Assessment |
|---|---:|---:|---|
| OSM fetch + prepare + standardize | 189.408 s | 64.8% | Dominant first-run bottleneck |
| Raster grid/population | 27.933 s | 9.6% | Includes a 170 MiB GHSL source acquisition/cache path |
| Network | 23.321 s | 8.0% | Reasonable for 49k nodes / 148k directed edges; current prepared-PBF reuse is working |
| Sample points | 12.209 s | 4.2% | Produces 103,473 points and their containment edges |
| POI | 10.071 s | 3.4% | Produces 7,754 POIs |
| GTFS | 7.008 s | 2.4% | Two feeds, 2,478 stops |
| Open space | 3.359 s | 1.1% | 68,769 polygons scanned to 1,058 public spaces |
| Region | 0.076 s | <0.1% | Not material |
| PMTiles + unassigned phase overhead | 18.952 s | 6.5% | Three versioned tile artifacts; currently blocking phase completion |

The OSM timeline is especially clear:

| OSM sub-event | Timestamp / duration |
|---|---:|
| Regional PBF request begins | 00:48:33.98 UTC |
| 559 MiB raw cache artifact promoted | 00:49:48.60 UTC (~74.6 s) |
| Reference-complete 17 MiB AOI PBF promoted | 00:51:27.61 UTC (~99.0 s after raw promotion) |
| 21 MiB standardized GeoParquet promoted | 00:51:42.72 UTC (~15.1 s) |

### Turin workload size

| Entity | Current rows |
|---|---:|
| Sample points | 103,473 |
| Grid cells | 38,545 |
| POIs | 7,754 |
| Public-transport stops | 2,478 |
| Open spaces | 1,058 |
| Spatial-containment relationships | 125,471 |
| Indicator result sets | 55 |
| Indicator result rows | 2,411,944 |
| Sample-point indicator rows | 2,172,933 |
| Grid-cell indicator rows | 238,992 |
| Project DB size | 141 MiB |

The configured `sample_points.interval_m=30` is methodologically intentional,
but it creates a high-cardinality origin set. The GHS-POP 3-arcsecond raster
also produces a much denser grid than the synthetic medium fixture. Performance
expectations should therefore be stated as a function of sample points, network
nodes/edges, grid cells, and result rows—not city name or population alone.

## Data-preparation pipeline assessment

### 1. OSM regional acquisition and AOI extraction — critical

The OSM loader resolves Turin to Geofabrik's `nord-ovest` extract. This is a
correct and reproducible source-selection strategy, and the cross-project raw
cache prevents repeated downloads of identical daily content. For the first
project using a new publication, however, the city pays to download 559 MiB.

The current pyosmium reference-complete extraction then performs multiple full
passes over that PBF. This is scientifically justified: an ordinary geometric
clip can omit referenced nodes or relation members and silently corrupt roads
and polygons. The implementation is correct-first, but its cost is proportional
to the regional PBF rather than the Turin AOI.

The repository already contains a controlled Chivasso benchmark showing that
native `osmium extract --strategy smart --option types=any` reduced the same
regional extraction from 98.75 s to 1.72 s with exact network parity. The
tradeoff was 3.57 GiB peak RSS and a system-binary dependency. This is the
highest-value optimization candidate, provided it is guarded by memory
admission, parity tests, and a fallback to the current implementation.

The newer network path is already using the prepared AOI PBF. That improvement
is visible: Turin's network task is 23.3 s, rather than the roughly 164–173 s
measured when NetworkLoader rescanned the original regional PBF. OSMnx itself
is not the main issue.

### 2. Serial loader scheduling — important, but requires selective concurrency

After the region is resolved, GTFS, OSM, and raster population are independent.
After OSM, network, POI, and open-space derivation are independent. The
orchestrator nevertheless iterates the topological list one loader at a time.

Full loader threading is not recommended in the present process model:

- DuckDB statements are serialized deliberately to avoid native corruption;
- GDAL, DuckDB-spatial, QuackOSM, OSMnx, and pyosmium are memory-heavy;
- the OSM extractor itself can consume roughly 1.5–2 GiB;
- parallel native transformations could increase peak RSS more than they reduce
  elapsed time.

The safe optimization is a two-stage loader model:

1. **Acquire/preflight:** concurrently resolve validators and download immutable
   OSM, GTFS, and population sources into the content-addressed cache.
2. **Transform/commit:** retain dependency-aware, memory-budgeted execution and
   the single project-DB writer.

On this run, overlapping the population acquisition with OSM could save up to
about 28 s. The exact saving depends on network and disk contention.

### 3. Loader reuse is artifact-aware but not a true no-op — important for warm runs

`LoaderRunner` opens or reuses an ingestion run, but even when `reused=True` it
still invokes the loader and calls `apply_curated_write_batch`. Tier-2 artifacts
avoid reparsing some sources, while canonical rows are retired and reinserted.

Workflow phase freshness normally prevents this path for an unchanged project,
so it does not explain the retained cold Turin run. It does matter for forced
reapply, recovery/resume, partial execution, and operational tooling. A true
loader cache hit should return a durable output manifest/read-back handle
without rebuilding or rewriting canonical features. This also addresses the
known feature-ID churn documented in the runner.

### 4. PMTiles is on the canonical critical path — moderate

PMTiles materialization accounts for approximately 19 s after loader tasks.
Failure is already treated as non-fatal because dynamic MVT remains available.
That makes PMTiles a strong candidate for a separate serving-materialization
phase or post-publication job. Data preparation should publish canonical data
first; tile readiness can be reported independently.

## Indicator-computation assessment

### 1. Repeated input materialization and fingerprinting — critical

Every `IndicatorWorker.run_indicator` currently performs:

1. parameter validation;
2. complete typed input resolution;
3. an input fingerprint over the resolved data;
4. only then, lookup of an existing matching result set;
5. kernel and persistence on a miss.

This ordering makes correctness straightforward, but cache hits are O(input
rows), not O(dependency metadata). Targeted unchanged-input measurements on the
Turin copy took:

| Cache-hit indicator | No-kernel elapsed time |
|---|---:|
| `sp_access_convenience_score` | 0.108 s |
| `pop_pct_access_500m_convenience_score` | 0.368 s |
| `pct_access_500m_convenience_score` | 0.972 s |
| `sp_distance_convenience_m` | 1.408 s |
| `sp_local_nh_avg_pop_density` | 2.009 s |

Those values are individually modest, but an all-catalog validation repeats the
same large scans many times. On the cold run, accumulated indicator task time
was 527.9 s while accumulated result-set-open-to-complete time was 252.2 s. The
275.7 s difference is pre-result work and lock wait.

The best fix is a two-level fingerprint/cache check:

- a **cheap structural fingerprint** from code/version, parameters, scenario
  generation, relevant loader/phase output generations, and upstream result-set
  IDs/fingerprints;
- full input materialization only when that cheap key misses;
- optionally retain the existing row-level digest as an audit assertion in
  tests or debug mode until generation-token correctness is proven.

For cold execution, introduce a run-scoped immutable input snapshot/cache keyed
by feature type, scenario, projection, and canonical generation. Sample-point
features, network sentinel metadata, population values, containment edges, and
destination feature sets should not be decoded independently for every sibling
indicator.

### 2. Database-wide serialization limits useful indicator parallelism — high

The orchestrator schedules up to four independent kernels concurrently. This
is useful once kernels are operating on in-memory data. All DuckDB statements
and eager fetches, however, acquire one per-database serialization lock. Four
workers can therefore queue while each materializes large result/input sets.

This tradeoff exists for a valid reason: prior concurrent native access caused
heap corruption and segmentation faults. Removing the lock is not an acceptable
optimization. Instead:

- resolve shared inputs once before launching a topological generation;
- batch compatible projections into fewer queries;
- keep kernel computation parallel after the serialized snapshot is built;
- keep writes short and Arrow-batched;
- benchmark worker counts 1, 2, and 4 at Turin scale, including peak RSS and not
  just elapsed time. Four is not automatically optimal when the frontier is
  input-I/O-heavy.

### 3. Accessibility preparation is repeated across producer indicators — high

The network artifact's OSMnx graph and edge STRtree are cached. Each producer
still rebuilds its rustworkx graph and KDTree, reloads/decodes 103k sample-point
geometries and attributes, and snaps those points. Eight distance producers and
two density producers repeat much of that preparation.

A run-scoped `AccessibilityPreparedState` should share:

- immutable OSMnx graph and edge index;
- network CRS and node-ID map;
- decoded sample-point IDs/geometries;
- sample-point endpoint metadata and nearest-node mapping;
- normalized destination subsets where categories share a feature type.

The rustworkx graph cannot simply be shared as-is: the current multi-source
Dijkstra temporarily adds/removes a super-source. Either give each concurrent
kernel its own cheap graph clone, make the Dijkstra input immutable, or fuse
sibling destination computations behind a multi-output preparation layer.

### 4. Neighbourhood density is the primary indicator kernel bottleneck — critical

The two density tasks ran for 76.4 s and 70.1 s and completed at nearly the same
time. Their shared cache correctly ensures the expensive computation executes
once; the second task waits under `_DENSITY_PER_SAMPLE_LOCK` and then persists
the other component.

The expensive path constructs reachability sets for distinct sample-point
endpoint nodes, maps reachable network nodes to unique raster cells, and then
performs Python set/dictionary aggregation. Turin's 49,218-node network and
103,473 origins are materially larger than the medium benchmark.

Recommended work:

- add Turin-scale phase probes for routing preparation, grid-cell spatial
  mapping, batched Dijkstra, reachable-set conversion, per-node aggregation,
  row construction, and persistence;
- avoid materializing Python `set[int]` objects for every source if a compact
  CSR/bitset/chunked representation can preserve exact semantics;
- evaluate sparse matrix or grouped-array aggregation from reachable nodes to
  cell IDs;
- represent the paired population/intersection output as one internal compute
  task that publishes two result sets, rather than two catalog tasks where one
  occupies a worker waiting for the other's cache;
- set a regression target of **<30 s** for the shared Turin-scale density
  computation before accepting a rewrite.

### 5. Persistence is large but not proven to be the main bottleneck — medium

The run writes 2.41 million result rows. Arrow insertion and anti-join feature
validation are already present, and result sets are written outside kernel
execution transactions. These are good choices.

Result-set elapsed times include both kernel and persistence, so the current
evidence is insufficient to justify a storage rewrite. Production phase timing
must separate:

- kernel row construction;
- result mapping;
- feature-ID validation;
- Arrow table construction;
- DuckDB insert/commit.

Only after that split should chunk size, schema width, lineage JSON repetition,
or alternative physical layouts be changed.

## Prioritized remediation roadmap

### P0 — instrument and remove the largest deterministic costs

1. **Make phase-level performance telemetry permanent.** Record loader
   resolve/fetch/prepare/standardize/derive/validate/persist times and indicator
   resolve/fingerprint/cache-check/kernel/map/validate/insert times in durable
   task details. Include row counts, bytes, cache-hit flags, peak RSS, and lock
   wait. Do not rely on an environment-gated `print`.
2. **Productionize native osmium extraction behind safety gates.** Require exact
   graph/POI/open-space parity over the sweep corpus, enforce a memory admission
   budget, package/version the binary, and retain the pyosmium fallback. On the
   measured regional source this can save about **96–97 s**.
3. **Move PMTiles out of canonical data-preparation completion.** Expected
   user-visible saving on Turin: about **19 s**.
4. **Implement cheap pre-materialization result reuse.** Use canonical
   generation tokens and upstream result-set identities to return cache hits
   before loading full inputs. Target: **<100 ms per unchanged indicator** and
   **<2 s for an unchanged 55-indicator phase** at Turin scale.

### P1 — reduce repeated cold-run work

5. **Add run-scoped resolved-input and accessibility-preparation caches.** Cache
   by immutable generation/scenario keys; bound memory and expose hit/miss
   metrics.
6. **Optimize/fuse the paired density computation.** Preserve exact published
   semantics and validate bit-for-bit output. Target the shared computation at
   <30 s on the retained Turin fixture.
7. **Prefetch independent raw sources concurrently.** Keep native transforms and
   DB commits memory-budgeted and single-writer. Expected saving on the measured
   run: up to roughly **20–28 s**.
8. **Benchmark indicator worker count adaptively.** Select concurrency from
   workload class and memory budget. A frontier dominated by serialized input
   reads may perform better with fewer workers; a kernel-heavy frontier benefits
   from more.

### P2 — improve warm execution and scaling controls

9. **Make loader reuse a true durable read-back/no-op.** Do not retire/reinsert
   canonical rows for an identical ingestion identity.
10. **Expose workload estimates before execution.** Estimate OSM source bytes,
    raster cells, network size, sample points, result rows, peak memory, and
    cold/warm ETA in the UI. A city with 103k origins should not be described as
    merely “a few minutes” without qualification.
11. **Add first-class performance policies.** Keep the published 30 m method as
    default, but allow an explicitly labelled exploratory/coarse mode only if
    scientific/product requirements permit it. Never silently change spacing or
    raster resolution to meet a runtime target.
12. **Retain representative production fixtures.** Add Turin-scale and
    large-regional-PBF gates alongside small/medium synthetic tests.

## Performance targets

Targets should distinguish acquisition state:

| Scenario | Proposed target | Notes |
|---|---:|---|
| Unchanged config and unchanged sources | <5 s workflow decision; <2 s indicator validation | No row materialization or canonical rewrites |
| Warm source/artifact caches, cold indicator results | <3 min | Turin-scale, published methodology, local workstation reference |
| Cold regional source download | <4.5 min | Network bandwidth reported separately; source prefetch overlapped |
| Indicator computation only | <90 s initially; <60 s stretch | Same 55 slugs and 103k Turin sample points |
| Shared neighbourhood-density kernel | <30 s | Exact-output regression gate |

These are engineering targets, not promises from the current measurements.
They should be calibrated on fixed hardware with p50/p95 runs and peak-RSS
limits.

## Expected impact

The following savings are not fully additive, but establish the opportunity:

- native OSM extraction: ~96 s;
- non-blocking PMTiles: ~19 s;
- overlapped source acquisition: up to ~28 s;
- density critical-path reduction: ~35–45 s;
- shared cold-run input/routing preparation: to be benchmarked, plausibly tens
  of seconds;
- true cache-hit short circuit: changes unchanged reruns from O(total input
  rows × indicators) to metadata-scale work.

A credible staged goal is to reduce the measured fresh Turin workflow from
7:09 to **3:30–4:30**, and then drive warm/cached execution below **3 minutes**,
without changing indicator definitions or spatial resolution.

## Acceptance criteria for optimization work

Every performance change should satisfy all of the following:

1. exact or explicitly tolerance-bounded indicator parity on Turin, Las Palmas,
   and the sweep corpus;
2. no loss of OSM reference completeness or polygon/network topology;
3. p50 and p95 wall-time comparison on fixed hardware;
4. peak RSS and temporary-disk measurement;
5. cold-cache, warm-source, warm-artifact, and unchanged-result scenarios;
6. no bypass of the DuckDB/native safety model without a reproducible crash
   stress test;
7. durable per-phase telemetry sufficient to explain regressions without a
   profiler rerun.

## Final assessment

The 7-minute Turin run is not evidence that the algorithms are universally
pathological; it is the predictable result of a 559 MiB cold OSM source, a
correct but expensive reference-complete clip, a high-resolution 103k-origin
analysis, and repeated per-indicator data preparation. It is also not an
acceptable endpoint for a professional interactive workflow.

The immediate focus should be **native guarded OSM extraction, cheap cache-hit
keys, durable phase telemetry, and removing PMTiles from the canonical critical
path**. The next focus should be **shared run-scoped input/routing preparation
and a lower-allocation exact density computation**. Loader-wide concurrency or
removal of the database safety lock would attack the symptom while increasing
memory and correctness risk; those are not recommended.
