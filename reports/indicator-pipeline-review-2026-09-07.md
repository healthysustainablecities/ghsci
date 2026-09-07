# Indicator computation pipeline review

Reviewed 2026-09-07 against local commit `f298cebd`, including the working tree. Local `main` was four commits behind its recorded remote-tracking branch. Existing uncommitted loader and observation changes were preserved. This report describes the local code, not a verified deployment.

## Assessment

The architecture has useful foundations: typed indicator declarations, a dependency scheduler, scoped input identities, shared routing preparation, bounded compiled searches, columnar persistence, and atomic publication of result generations. A rewrite is unnecessary. However, there are correctness defects and a gap between the optimized persisted-result path and the now-default in-memory intermediate path. The latter reintroduces Python objects, copying, and whole-phase retention.

Priority P1 means wrong results, stale results, or failure of a supported workflow. P2 means material performance, extensibility, or verification weakness. Findings below distinguish executable reproductions from code-path evidence. No production computations, application restarts, or source fixes were performed.

## Correctness findings

### 1. P1 — Empty destination categories crash all-origin grid accessibility

Locations: `src/ghsci/indicators/builtins/grid_accessibility.py:292`, `:377`.

For street-sample support, routing origins deliberately contain `(None, location)`; their cell identities live separately in `cell_ids` and `origin_cell_index`. The no-destination branch still iterates origins as if each origin carried a grid feature ID and constructs a result row using that `None`.

Reproduced by supplying two street origins assigned to one cell and an empty destination iterator. Actual result: Pydantic `ValidationError`, `feature_id: UUID input should be a string, bytes or UUID object`. An empty category should produce a defined result for each cell, not fail the indicator and its dependents.

Use the common cell-scoring/output path for empty searches, with explicit no-destination provenance. Test representative-point and street-sample support, multiple origins per cell, empty cells, and disconnected origins.

### 2. P1 — Combined public-transport access aggregates in the wrong order

Location: `src/ghsci/indicators/builtins/grid_accessibility.py:650`.

`grid_access_pt_any` takes the element-wise maximum of already-aggregated OSM and GTFS cell values. With many origins per cell, `max(mean(OSM), mean(GTFS))` is not `mean(max(OSM, GTFS))`.

Counterexample: two equally weighted origins in one cell. OSM serves only the first and GTFS only the second. Both source indicators report 50%; the current combined kernel returns 50% (verified by direct invocation). Access to either source is actually 100%. The regional population-weighted rollup inherits the undercount.

Combine destinations or source-specific accessibility at origin grain before cell aggregation. Retain per-source products separately. Test disjoint, overlapping, identical, absent, and disconnected source support.

### 3. P1 — Code identity misses real cross-family computation dependencies

Locations: `src/ghsci/indicators/_input_fingerprint.py:24`, `:94`; `src/ghsci/indicators/builtins/grid_accessibility.py:42`; `src/ghsci/indicators/builtins/covariates.py:60`.

The code hash explicitly assumes public builtin modules do not import computational helpers from other public builtin modules. Actual code violates this: grid accessibility imports routing/destination helpers from `accessibility.py`; covariates import intersection and sample-point helpers from that same module.

The defining-module hash for these consumers does not include `accessibility.py`, and that public module is excluded from the shared hash. A change to its helper logic can therefore reuse scientifically stale grid accessibility or intersection results. Executable hash probe confirmed both consumers' hashes remain unchanged when the accessibility module hash changes.

Move genuinely shared computation into shared helper modules, or declare/hash implementation dependencies explicitly. Add tests that change each consumed helper's identity and require dependent result invalidation. Audit storage-side aggregation and external formula helpers too: the current hash does not generally cover computation outside the selected indicator/spatial files.

### 4. P1 — Resuming a partially completed run loses ephemeral producer values

Locations: `src/ghsci/orchestration/orchestrator.py:708`, `:1126`; `src/ghsci/indicators/worker.py:257`; `src/ghsci/indicators/_ephemeral.py:154`.

A resumed phase constructs a fresh intermediate store. The scheduler's completed-task branch accepts a succeeded producer result set and skips `worker.run_indicator`. Consequently, the worker's duplicate guard never registers the lazy reconstruction thunk for that rowless result set. An unfinished downstream consumer then has neither persisted rows nor in-memory values and raises `EphemeralValuesUnavailableError`.

This is established by the connected code paths. Existing resume scheduling tests use a fake worker; existing intermediate tests exercise reuse through the real worker, not the scheduler's skip branch. Neither covers the combination.

Restore intermediate reconstruction hooks for resumed producers before releasing their consumers. Add an integration test that terminates after a producer completes, resumes with a fresh worker/store, and verifies downstream values and final publication.

### 5. P2 — Shared-cache immutability can be bypassed by ordinary mutation

Location: `src/ghsci/indicators/_input_cache.py:32`.

`FrozenDict` overrides item assignment and update but not `dict.__ior__`. Verified: `f = FrozenDict({'x': 1}); f |= {'x': 2}` changes the shared mapping. Freezing is also shallow; nested mutable payloads are not protected by this wrapper.

This is a contract defect rather than evidence that a shipped kernel currently mutates inputs. Because sibling indicators share objects, a future normal in-place merge can corrupt another indicator's input and invalidate the assumption behind cached proofs.

Prefer a Mapping-oriented input contract with truly read-only views, or close the mutation paths and explicitly define ownership of nested objects. Test against accidental mutation in concurrent consumers.

## Performance and memory findings

### 6. P2 — Ephemeral intermediates bypass aggregation pushdowns and multiply copies

Locations: `src/ghsci/indicators/_input_resolver.py:797`, `:817`; `src/ghsci/indicators/_ephemeral.py:132`; `src/ghsci/orchestration/orchestrator.py:732`.

Projected consumers receive a new dictionary per resolution. Grouped consumers create a `_EphemeralResultRow` per point, build parent-to-row lists and a child-to-parent dictionary, then aggregate in Python. Their relationship lists are also enumerated/sorted for detailed fingerprints. The original intermediate maps remain in the store until the entire phase ends; there is no last-consumer eviction or memory-based admission.

This path applies to the four sample-to-grid composite/density rollups. Earlier SQL optimizations do not optimize this execution path. Avoiding disk writes is useful, but does not establish the source comment's claim that the change is memory-neutral for every chain.

Use a shared feature index with immutable numeric arrays and validity masks; cache containment as integer group indices. Aggregate arrays directly with a tested grouped-reduction operator. Release intermediates after their last scheduled consumer and support bounded spill for large live sets. Preserve reconstruction for retries/resume.

### 7. P2 — Composite kernels rebuild Python structures and row models around simple arithmetic

Locations: `src/ghsci/indicators/builtins/_kernels.py:132`, `:250`; `src/ghsci/indicators/worker.py:64`; `src/ghsci/indicators/_result_writer.py:37`.

Walkability creates per-component value lists and feature dictionaries, a union set, and one validated result object per sample point. The worker then drains the full result list, may adapt it to columnar lists, validates/converts it again, and reconstructs a UUID-to-float dictionary for the intermediate store. Other element-wise helpers similarly construct per-feature alias dictionaries.

The automatic columnar adapter improves persistence but runs after row-model allocation. It cannot remove that allocation peak. Nonuniform per-row quality/lineage also prevents adaptation.

A local synthetic probe used 100,000 aligned UUID origins and three finite, nonconstant components. Three untraced timing trials and a separate traced allocation run produced:

| Component path | Median wall time | Peak Python-tracked allocation |
| --- | ---: | ---: |
| Current z-score kernel → worker materialization → intermediate values | 295 ms | 79.13 MB |
| NumPy aligned-array prototype → UUID value dictionary | 13.6 ms | 13.16 MB |

The prototype was approximately 21.7× faster with 83.4% lower tracked allocation. Maximum absolute output difference: `2.842170943040401e-14`.

These are component measurements, not end-to-end city timings or process RSS. Inputs were prebuilt; the prototype assumes aligned feature universes and does not reproduce the worker's complete validation/lineage contract. A production implementation must cover missing/null values, zero variance, sample standard deviation, alias subsets, feature alignment, and validation. Establish whether numerical tolerance or bitwise equality is required before replacing reductions.

### 8. P2 — Grid-origin geometry preparation occurs outside its cache

Location: `src/ghsci/indicators/builtins/grid_accessibility.py:282`.

`_derive_street_origins` runs before `get_or_compute('grid_network_origins', ...)`. Therefore each destination-specific grid indicator still decodes point/cell geometries, unions the region, clips cells, reprojects points, and queries containment. Only the subsequent network connection is inside the cache. The eight direct destination products can repeat the same city-scale geometry work.

Cache the complete origin-support product: cell IDs, origin-to-cell positions, geometry/coordinate arrays, and network locations. Include the actual geometry generation, CRS, methodology and origin policy in its identity. Verify one preparation per unique support across the whole run.

### 9. P2 — Sample and grid products repeat destination routing work

Locations: `src/ghsci/indicators/builtins/accessibility.py:674`; `src/ghsci/indicators/builtins/grid_accessibility.py:357`.

The distance producers used by daily living/walkability and the direct grid accessibility products independently filter the same destination categories, snap entries, copy the routing graph, and execute a nearest-destination search. Shared network preparation avoids rebuilding the base graph but does not share the per-category distance field.

A shared immutable distance-field artifact can serve both products when network, destinations, routing cutoff, travel direction and entry policy match. Derive consumers from that artifact without conflating their different origins or aggregation semantics. Preserve parameter-specific searches; do not share solely by category name.

### 10. P2 — Memory-pressure fallback selects an unbounded reachability representation

Locations: `src/ghsci/indicators/builtins/accessibility.py:1354`; `src/ghsci/indicators/builtins/_accessibility_core.py:637`; `src/ghsci/storage/duckdb/scratch.py:31`.

When the bounded relational density reduction raises, a broad exception handler falls back to `_reachable_nodes_batch`, which collects reachable-node sets for all requested sources. The fallback is proportional to the complete reachable-pair relation, precisely the large representation the streaming reduction avoids. A scratch-memory failure can therefore trigger a larger Python memory demand while the scratch object remains alive until worker cleanup.

Separate cancellation, corruption, unsupported operations and resource exhaustion. For resource exhaustion, release failed scratch state and retry a bounded block reduction or spill strategy. Never materialize the complete reachable relation as the automatic recovery path for memory pressure. Test under an intentionally small budget and assert bounded RSS as well as output parity.

### 11. P2 — Thread and memory budgets are not coordinated across execution layers

Locations: `src/ghsci/storage/duckdb/scratch.py:49`; `src/ghsci/indicators/worker.py:327`; `src/ghsci/orchestration/orchestrator.py:997`; `src/ghsci/indicators/builtins/_accessibility_core.py:738`.

The scheduler bounds indicator count, but not estimated live memory. Scratch databases receive a per-instance 2 GB limit; the worker passes no thread limit, leaving DuckDB's default threads in use. Network searches have their own thread policy. Multiple native execution layers can compete for cores while Python intermediate caches remain outside the scratch memory cap.

Use a worker-wide resource policy to divide native threads and scratch allowances and admit heavy tasks according to live memory. Measure this before increasing indicator concurrency. The source does not justify interpreting a per-scratch limit as a process-memory ceiling.

## Duplication, dead code, and verification

### 12. P2 — Benchmark coverage no longer represents default intermediate execution

Locations: `tests/perf/test_indicator_benchmarks.py:159`, `:209`; `tests/perf/certify_indicator_execution.py:572`; `tests/perf/phase_split.py:103`.

The catalog benchmark creates a new worker for each indicator. Each worker owns a fresh ephemeral store. A later consumer cannot read the previous worker's rowless intermediates without reconstruction registration. The benchmark also records disk row counts, which are zero by design for successful ephemeral intermediates. The focused certification harness requires persisted fixtures and currently selects only `local_walkability` and `pop_walkability`; those results do not certify the default in-memory whole-DAG path.

The older phase profiler also names `ghsci.indicators.worker:to_persisted_rows`, which is no longer a worker module attribute. Its hook set does not fully describe current batch and intermediate persistence. This is concrete obsolete instrumentation, not proof that all profiling infrastructure is unusable.

Add a whole-phase benchmark using production scheduling and shared stores, with fresh cloned fixtures/processes for repeated trials. Cover cold, fully reused, partially invalidated, resumed, scenario and constrained-memory executions. Report logical output counts, observed execution class, process peak RSS and time by phase. Keep persisted-path benchmarks as explicitly separate coverage.

### 13. P2 — Default daily-living computation requires an unused component

Location: `src/ghsci/indicators/builtins/composites.py:106`.

The declaration requires public-open-space access, while the default `sum` formula uses only food, convenience and public transport. The unused component is resolved and fingerprinted; its failure can block daily living and walkability. It is used by the optional weighted formula, so the component itself is not globally dead.

Represent effective formula dependencies explicitly at planning time. Keep the alternate formula supported without scheduling or gating the default on an input it ignores. Test disabled/failed public-open-space data with each formula.

### Cleanup conclusions

- An AST/name-reference scan found no confidently unreachable private indicator functions: single-occurrence candidates were decorator-invoked validators. Do not delete those on name-count evidence.
- `to_persisted_rows` has no production call site found outside its own implementation/documentation; current production uses batch/iterator mapping. It remains test-used. Remove it only after deciding whether it is a supported API and moving validation coverage onto production entry points.
- The shared rollup registration table is a useful deduplication already in place. The main remaining duplication is physical work and multiple input representations, not a need to compress the table further.
- SQL implementations in DuckDB and PostgreSQL are backend adapters, not automatically redundant code. Keep shared semantics and backend parity tests; avoid forcing unlike engines through a brittle universal SQL string.
- Documentation is stale in several places: the worker header still lists cancellation as deferred; the rollup header describes former access chains; some family counts and phase hooks predate ephemeral storage. Update contracts with the implementation changes so old performance assumptions are not reused.

## Verification performed

Command: `.venv/bin/python -m pytest -q tests/unit/test_grid_accessibility.py tests/unit/test_reuse_key.py tests/unit/test_input_cache.py tests/unit/test_indicator_ready_set_scheduling.py tests/integration/test_ephemeral_sample_grain.py`

Result: **39 passed in 2.71 seconds**. Separate executable probes reproduced the no-destination validation failure, grid PT combination result, unchanged cross-family hashes and FrozenDict mutation. The walkability component experiment is described above. No full metropolitan fixture, live PostgreSQL query-plan capture, deployed-version audit, or exhaustive backend parity suite was run; conclusions about those environments are limited to inspected source and existing committed measurements.

## Recommended implementation order

1. Fix empty-category output, origin-level PT union, cache dependency identity and resume reconstruction. Add regression tests at kernel and real scheduler/worker boundaries.
2. Introduce one immutable indexed numeric intermediate contract, grouped reduction, and last-consumer release. Preserve explicit null and quality semantics; do not broaden value-only intermediates to arbitrary row consumers silently.
3. Share complete origin preparation and compatible destination distance fields across indicator families.
4. Make density fallback and native concurrency obey a worker-wide memory/thread budget.
5. Replace obsolete measurement hooks with production whole-phase certification, then remove superseded wrappers and update architecture documentation.

Accept each performance change only with representative cold and reused runs, median/tail time and process-RSS comparisons, matching feature coverage and null states, a documented numerical equality criterion, and resume/cancellation/resource-pressure tests. The measured vectorization opportunity is large enough to justify this work; it is not evidence that every indicator will improve by the same factor.
