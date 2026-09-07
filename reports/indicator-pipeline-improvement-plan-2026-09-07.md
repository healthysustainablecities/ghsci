# Indicator pipeline implementation plan

Status: proposed implementation sequence. No computation code changed by this plan.

Deployment baseline: PostgreSQL is GHSCI's default database. PostgreSQL is the primary correctness, integration, performance and release-certification target throughout this plan. DuckDB is a secondary supported backend and an existing optional analytical scratch implementation; its measurements cannot substitute for PostgreSQL production-path evidence.

Scope: all registered indicators and the shared planning, input resolution, computation, intermediate storage, result persistence, resume, and publication path. Spatial optimizations target routing consumers; numeric and lifecycle improvements apply throughout the catalog. Preserve the existing database adapters, scheduler, and atomic publication architecture.

Companion evidence: `reports/indicator-pipeline-review-2026-09-07.md`.

## Required delivery workflow for every phase

The user requires every phase, including Phase 0, to finish with commit, push and merge. This is part of the implementation workflow, not a single release operation deferred until Phase 9.

1. Start a focused `codex/` phase branch from current remote `main`, preserving unrelated local work in its existing checkout or an isolated worktree.
2. Implement the phase, remove the code it replaces, update relevant documentation and run its acceptance checks. Each phase must leave the application usable; any temporary migration adapter must have its removal phase recorded.
3. Commit only the phase's scoped changes and push the branch. Open or update its pull request with the problem, resulting behavior, verification evidence and relevant performance measurements.
4. Complete required CI and review checks. Resolve integration conflicts and rerun affected checks on the updated candidate before merging. Do not bypass branch protections, failed checks or required independent review.
5. Merge the validated phase into `main`, verify the remote merge and any resulting required checks, then report the PR, merged commit and phase outcome. Start the next phase from that merged state.

Commit, push and merge are already authorized for each implementation phase; routine delivery does not require another confirmation. If a required external approval or repository permission blocks merging, report the exact blocker and retain the completed, reviewable PR. Ask before implementation only when a material unresolved scientific or product decision requires the user's direction.

Before the first merge, inspect the repository's merge-triggered workflows and report whether merging also deploys the app. Follow existing deployment automation; do not equate a successful merge with verified deployment or introduce a separate deployment action without authorization.

All phase-specific commit scopes below operate within this workflow. A phase is complete only after its acceptance gate and commit/push/merge cycle have succeeded.

## Engineering decisions

- Extend existing result-batch and execution contracts. Do not introduce a second workflow engine, plugin framework, distributed service, or generic query compiler.
- Use NumPy for numeric kernels; Arrow for typed batch interchange and spill where appropriate; existing SQL adapters for durable relational aggregation. Avoid converting between all three inside each operator.
- Optimize PostgreSQL reads, aggregation and writes first: inspect representative query plans and buffer usage, projection and batch sizes, bulk-write paths, connection-pool contention, transaction duration, statistics and indexes. Evaluate database CPU, memory and temporary I/O alongside application-worker RSS. Keep PostgreSQL-resident computation in PostgreSQL when that avoids unnecessary transfer; choose in-process reduction for already-resident numeric intermediates from measured cost. Do not add a PostgreSQL-to-DuckDB transfer as a default optimization.
- Keep UUIDs and external identifiers at input/output boundaries. Share a feature index and use integer positions inside computation.
- Represent validity independently of values. Retain quality, confidence and provenance when a consumer or published result requires them. Never replace undefined measurements with apparently measured zeros for convenience.
- Let builtins declare inputs, parameters and formulas; let execution own caching, resource allocation and lifetime; let storage own persistence and publication.
- Replace old paths as their consumers migrate. A temporary migration adapter must have a named removal phase. Keep small reference implementations in tests when useful, not an unbounded production fallback.
- Use descriptive existing names or domain names such as origin support, destination distance field and numeric result batch. Avoid numbered architecture names and abstractions used by only one trivial call site.

These choices follow the current Apache Arrow columnar/validity specification, NumPy array/ufunc guidance, and DuckDB resource/spill guidance. Their suitability must still be demonstrated by this application's benchmarks; “SOTA” is not a substitute for evidence.

## Quantitative decision rules — required before optimization merges

1. Establish where time goes before choosing a physical operator. Compare relevant candidates with equivalent inputs and outputs, including PostgreSQL fetch, network transfer, decoding, identifier alignment, validation, computation and writing. A faster numerical loop with slower total execution is not accepted. SQL aggregation is the first candidate for data already in PostgreSQL; array reduction is the first candidate for data already in numeric memory. Benchmark alternatives only where they address a measured bottleneck.
2. Separate correctness/instrumentation phases from optimization phases. Correctness fixes may legitimately perform work the broken implementation omitted; quantify that cost. Phases 4–7 must show a repeatable benefit in their affected execution path and no unexplained material full-phase regression before merging. Add an early full-phase check to every such phase rather than waiting for Phase 9. Contract-only changes in Phase 4 must migrate a real consumer in the same phase and demonstrate the benefit; do not merge unused architecture.
3. Test both fixed-resource latency and multi-project throughput. Compare baseline and candidate with the same total CPU, RAM, PostgreSQL configuration, pool capacity and fixture state. Use one active project and at least two simultaneous projects; measure queue delay, analysis completion time, database waits and representative read-API latency during computation. More threads, more RAM or reduced correctness checks do not count as algorithmic improvement.
4. Define cache states separately: first execution including compilation/setup, new process with unchanged OS/database cache, warm application artifacts, and result-reuse hits. Do not label a process restart as a cold database test. Alternate baseline/candidate trial order and repeat noisy comparisons; store raw trials, medians, dispersion and paired differences. Tail claims require sufficient observations and an uncertainty statement.
5. Attribute PostgreSQL memory correctly. Summing backend RSS double-counts shared pages. Prefer isolated instance/container accounting or proportional/private memory where available, and report shared buffers separately. Pair this with worker/subprocess memory, server temporary I/O, WAL volume, result storage growth and sampled peak memory. Record measurement limitations explicitly when database-host telemetry is unavailable.
6. Define success as both faster execution and lower memory at full-phase scale. The proposed final targets remain at least 25% lower PostgreSQL-backed cold median time and 30% lower worker peak RSS, without an unexplained increase in total-system memory, I/O or loss of concurrency performance. Phase 0 must calculate the baseline time/memory breakdown and show whether these targets are feasible: an optimization of a small fraction of runtime cannot justify a large whole-run promise. Targets are not guaranteed measurements and must not be lowered silently to declare success.
7. Track simplicity through production representations, conversion passes, execution branches, cache implementations and source dependencies. Every added abstraction must replace duplicated behavior or support a demonstrated consumer. Report deleted/replaced code per phase; do not use line-count reduction alone as a quality gate or remove validation merely to make the code shorter.
8. Preserve science at decision boundaries. Floating reductions use documented tolerances, but values around accessibility thresholds must produce the correct classification, including exact-threshold and adjacent representable values. Test permutation, chunk-size and concurrency invariance; use analytically derived cases and independent small reference calculations rather than comparing only with the old code.

## Phase 0 — Establish a reproducible baseline and acceptance contract

1. Recheck HEAD, local changes and available fixtures. Pin the reviewed revision and fixture hashes. Isolate implementation from unrelated loader work without discarding or silently incorporating it.
2. Repair the benchmark's per-indicator fresh-store assumption. Drive the production orchestrator with its actual shared intermediate/cache lifecycle. Preserve separate cold and reused measurements.
3. Use a small analytical fixture, Turin, and a metropolitan fixture such as Melbourne or London, primarily on PostgreSQL. Record feature counts, network size, backend, versions, machine, thread limits and storage conditions. Capture representative PostgreSQL EXPLAIN (ANALYZE, BUFFERS) evidence on isolated benchmark data, distinguishing warm database buffers from cold application caches. Run secondary DuckDB parity measurements separately.
4. Capture wall time, sampled process RSS including relevant subprocesses, native/SQL phases, bytes read/written/spilled, logical result counts, cache activity and origin/search invocation counts. Separate traced allocation experiments from timing trials.
5. Reproduce the four P1 findings with real regression tests, including scheduler/worker resume integration. Keep these commits green by landing each failing case with its minimal correction in the following phases rather than weakening assertions.
6. Define numerical contracts: exact identifiers, coverage, validity, categories, integer counts and binary classifications; explicit per-operator floating tolerances. Start evaluation at `rtol=1e-12, atol=1e-12` for continuous reductions, tightening or justifying changes by scale. Preserve any existing bitwise scientific contracts until explicitly replaced by an approved numerical contract.
7. Record expected corrections separately: broken empty-category handling and incorrect PT union are not outputs to preserve. Establish analytical expected values independently of the current implementation.
8. Build disposable, end-to-end operator experiments for the measured bottlenecks before committing to the larger refactor: numeric batch versus current row conversion; PostgreSQL aggregation versus transfer plus local reduction; complete origin-cache scope; and distance-field sharing. Include realistic nulls and shuffled IDs. Record the winning physical path and its break-even behavior by fixture size. Keep only reusable benchmark cases; remove exploratory production scaffolding.
9. Inventory deployed PostgreSQL/PostGIS, driver and numeric-library versions. Match diagnostics to supported capabilities and pin benchmark versions. This plan does not require a PostgreSQL upgrade or new extension simply to follow current documentation.

Gate: the baseline is reproducible, measures the default whole-DAG path, and identifies which old results are intentionally corrected. Run repeated fresh-process trials; use at least five full trials for expensive fixtures, with additional trials where differences are within noise. Do not claim reliable p95 from five samples; collect enough observations for a tail estimate or report range/maximum instead.

Commit scope: production-path benchmark and fixture/acceptance documentation.

## Phase 1 — Correct accessibility output and origin-level PT union

1. Unify empty-search and populated-search output handling so street support emits exactly one result per declared cell with a valid feature ID.
2. Define and test separate states: valid origin with no reachable destination, unconnected origin, cell without usable origins, and missing required source data. Specify validity, quality and coverage denominators for each; preserve existing valid scientific definitions and document any proposed change to undefined-state semantics before coding it.
3. Compute PT-any at common origin support before cell reduction. Combine source-specific origin scores with their actual scoring parameters. A unioned destination search is equivalent only when scoring/routing policies match; enforce that condition rather than assuming it.
4. Test disjoint and overlapping OSM/GTFS coverage, absent optional GTFS, empty loaded categories, soft and binary scores, boundary cells, unconnected origins and multiple origins per cell.
5. Invalidate affected grid and regional results when deploying the fix, through the computation identity mechanism. Do not rewrite historical results in place.

Gate: the 50%/50% disjoint-source example produces 100% combined access; empty categories succeed; result coverage is explicit and downstream regional summaries use the corrected values.

Commit scope: accessibility correctness and regression coverage.

## Phase 2 — Make dependency identity and resumed execution correct

1. Move routing/destination/intersection helpers consumed across families into appropriately scoped existing or new shared modules. Enforce that family modules do not depend on each other's implementation details.
2. Build deterministic computation identities from the resolved operator dependencies, scientific parameters, relevant source/adapter computation, methodology and input generations. Include a reproducible dependency/runtime identity where it can affect results. Prefer a small explicit dependency declaration plus import checks over a general Python import-graph engine.
3. Use the same resolved identity for execution, reuse and reconstruction. Persist enough identity to detect a resumed run under changed code, parameters or inputs. If the original computation cannot be reconstructed, require a new coherent run rather than attach new values to an old result identity.
4. Give the worker one method to prepare a succeeded result for consumption. Both the normal reuse branch and scheduler resume branch use it; rowless results register a lazy reconstruction hook before consumers become runnable.
5. Validate transitive reconstruction, single-flight behavior, failures, cancellation and fully reused runs. No reconstruction should execute when all consumers also reuse their results.

Gate: each relevant dependency change invalidates consumers; a fresh process resumes a partial chain successfully; incompatible resume is detected; no duplicate reconstruction occurs.

Commit scope: separate identity and resume commits, each independently tested.

## Phase 3 — Resolve formula-specific inputs once

1. Resolve selected formula and parameters before constructing dependency edges.
2. Make one effective-input declaration the source for scheduler edges, feasibility, input resolution, fingerprints and intermediate consumer counts.
3. Remove public-open-space input from default three-component daily living; include it when the selected weighted formula uses it.
4. Preserve the distinction between an absent optional source and a scheduled source that failed. Do not silently publish partial results after a required computation incident.

Gate: the default daily-living/walkability chain is unaffected by an unused public-open-space source failure; the weighted variant requires the appropriate inputs; planning and execution have identical dependency sets.

Commit scope: effective formula dependencies and contract tests.

## Phase 4 — Adopt one indexed, immutable numeric batch contract

1. Extend `IndicatorResultBatch` to carry a shared feature index, numeric buffers and validity, plus uniform or columnar quality/confidence metadata when needed. Use compact fixed-width identifiers at boundaries and integer indices internally.
2. Define alignment explicitly: identical-index fast path, validated reindexing for different order, and declared union/intersection semantics for missing features. Reject duplicate IDs. Never assume two dictionary iteration orders align.
3. Normalize repository results once per scoped input. Return shared views rather than `dict(values)` copies. Cache alignment and containment mappings by input identity.
4. Make ownership explicit: execution owns buffers, producers cannot mutate published buffers, consumers receive read-only views. Migrate remaining mapping consumers to `Mapping` contracts, then remove `FrozenDict` and dict-specific shape tests. Protect nested metadata as needed; avoid copying whole feature payloads to achieve immutability.
5. Keep scalar/text/JSON indicators on their legitimate typed path. Validate numeric batches at the execution boundary without reconstructing one Pydantic model per point.

Gate: shuffled IDs, missing/null values, duplicate IDs and mixed metadata are handled correctly; concurrent consumers cannot mutate shared inputs; conversion counts demonstrate a single input normalization.

Commit scope: batch contract, resolver migration and mutation/alignment tests. Any temporary adapter is removed by Phase 5.

## Phase 5 — Vectorize shared numeric operators and grid rollups

1. Implement array-based sum, maximum, weighted mean, access scoring and z-score operators used by all applicable builtins.
2. Preserve sample standard deviation, constant-column handling, missing-value rules, component selection, numeric bounds and threshold classification. Use reusable output buffers and component-at-a-time processing when a full matrix adds unnecessary memory.
3. Cache integer containment mappings. Reduce intermediate batches directly by group without `_EphemeralResultRow`, parent-to-row lists or per-point alias dictionaries.
4. Keep regional population weighting scientifically separate: population times overlap fraction, with explicit treatment of undefined cell measurements and observable denominator coverage. Test backend and in-memory parity on the same fixtures.
5. Stream or batch validated durable output through existing writers, outside long-running kernel transactions. Remove obsolete list/adaptation paths for migrated kernels and the test-only persistence wrapper if it is not a supported public API.
6. Reuse scoped immutable identity proofs for audit fingerprints; do not sort the same million-row relationship/identity data once per consumer. Preserve provenance without retaining full inputs only for hashing.
7. Optimize measured PostgreSQL adapter bottlenecks in a dedicated commit within this phase. Measure bounded projected reads and their actual client decode cost; validate existing COPY/bulk-write paths before changing them. Use representative EXPLAIN (ANALYZE, BUFFERS) evidence to correct poor cardinality estimates, redundant scans, unsuitable joins or missing indexes. Evaluate index write/storage costs and statistics maintenance on the full workload. Preserve atomic result completion, foreign-key validation, project isolation and rollback. Do not disable durable writes or integrity constraints, globally force query plans, or assume a faster EXPLAIN time includes client transfer. Refresh statistics where appropriate after large benchmark loads; tune per-query settings only with measured justification.

Gate: catalog parity tests pass; no migrated numeric operator creates per-point result models or rebuilds UUID dictionaries between operators. Target at least 3× faster composite calculation and 50% lower incremental peak RSS on representative fixtures. These are targets to validate, not promised gains; revise the implementation if it fails them.

Commit scope: operator families and grouped reduction in reviewable commits, each deleting the replaced production path.

## Phase 6 — Share complete origin preparation and destination distance fields

1. Cache complete origin support inside the single-flight computation: cell selection, decoded/projected geometry, origin-to-cell mapping and network connection.
2. Represent destination filtering/entries and nearest-destination node distances as immutable reusable artifacts. Share between sample and grid consumers only when their network generation, travel direction, CRS, destination generation, entry policy and cutoff match.
3. Include scenario overlays and methodology in artifact identity. For a larger-radius field to serve a smaller request, define and test truncation explicitly; otherwise use exact-match reuse.
4. Avoid mutable graph copies for read-only consumers. Change the current super-source approach only if correctness and measured graph-copy/search costs justify a simpler multi-source implementation.
5. Keep modes and origin sampling policy independent. Sharing an origin index does not make pedestrian, cycling and driving network connections interchangeable.

Gate: one origin preparation and one destination search per unique compatible request; identical outputs and correct one-way behavior; no unintended cross-scenario/mode cache reuse. Record invocation counters alongside timing so eliminated work is provable.

Commit scope: origin-support caching, followed by distance-field reuse.

## Phase 7 — Bound intermediate lifetime and resource consumption

1. Derive consumer lifetimes from the effective DAG. Release an intermediate after its last active consumer, including failure, skip, cancellation and lazy reconstruction paths. Use explicit ownership/leases where nested reconstruction makes a simple static counter insufficient.
2. Track managed buffer bytes and reserve headroom for graphs, geometry, native libraries, database state and subprocesses. Observe actual RSS; managed-buffer counts alone are not a process-memory limit.
3. Add bounded spill only at intermediate/artifact boundaries. Use Arrow IPC/memory mapping for suitable buffers, explicit null handling and measured conversions; “zero copy” is not guaranteed for every type or layout. Define scratch disk limits and available-space checks.
4. Allocate native thread and scratch-memory budgets from one worker policy. Avoid multiplying indicator concurrency by independently unrestricted DuckDB/search thread pools. For PostgreSQL, coordinate connection-pool size, concurrent queries, parallel query workers and per-operation work_mem with server capacity. Application RSS excludes PostgreSQL server memory, so report and budget the two separately; a lower worker RSS obtained by moving unbounded work into PostgreSQL is not an accepted improvement.
5. Replace the unbounded density fallback with a bounded reduction of reachable-pair blocks. On resource exhaustion, dispose failed scratch state before retrying smaller blocks or spilling. Propagate cancellation/corruption immediately; never retry an identical OOM path indefinitely.
6. Ensure error, cancellation and process restart clean up run-owned spill files safely, without deleting canonical or published data.
7. Validate the resource policy across concurrent projects sharing PostgreSQL. Per-worker budgets must respect deployment-wide worker admission and database capacity; a bounded worker multiplied by unrestricted project concurrency is not a bounded deployment. Reuse the existing job-admission mechanism and record its configured maximum rather than adding a second scheduler. Keep interactive database reads responsive under the supported analysis load.

Gate: metropolitan fixtures complete under an explicitly recorded memory budget with headroom; reducing the budget causes controlled block/spill behavior or a clear preflight failure, not runaway allocation. The old 12 GiB budget is a regression target where the pinned fixture and available machine support it, not a universal promise for arbitrary cities. Repeated runs leave no accumulating intermediates or spill files.

Commit scope: lifetime management, bounded reduction, then shared resource policy/spill.

## Phase 8 — Remove obsolete code and make the architecture enforceable

1. Remove replaced row-materialization helpers, obsolete benchmark hooks, temporary adapters and duplicate cache-key builders. Check imports, reflection, registered indicators and external interfaces before deleting apparent unused functions.
2. Keep meaningful backend-specific SQL; share contracts and validators rather than forcing both engines through one universal query abstraction.
3. Update architecture documentation around the actual pipeline, numerical/null contracts, cache dependencies, resources, resume and storage ownership. Remove stale family counts and “deferred” claims for implemented features.
4. Add inexpensive architecture checks: no cross-family implementation imports, a declared execution class for every builtin, consistent effective dependencies, and no stale profiling hook targets.
5. Run formatting, lint, typing, targeted contracts, backend parity and full relevant test suites. Inspect changes for unused branches and catch-all fallbacks that conceal defects.

Gate: every remaining abstraction has a production consumer or an explicit public contract; all temporary migration paths are gone; documentation and measured execution classes agree.

Commit scope: final removal and architecture documentation. Cleanup also occurs in every preceding phase.

## Phase 9 — Certify the whole pipeline and prepare release

1. Compare the pinned baseline, a correctness-corrected reference and the optimized implementation. This separates intended scientific corrections from performance regressions.
2. Exercise small, Turin and metropolitan fixtures on PostgreSQL as the mandatory primary gate; cover cold, warm, partially invalidated, resumed, scenario, constrained-memory and cancelled runs. Run DuckDB as secondary supported-backend parity coverage. If PostgreSQL fixtures or execution are unavailable, production certification remains incomplete; DuckDB results do not satisfy that gate.
3. Verify exact output feature sets, validity and quality states, counts and binary classifications; check continuous values against the operator contract. Include boundary thresholds, mismatched indices, malformed weights, empty datasets and degenerate networks.
4. Target at least 25% lower full-phase cold median time and 30% lower application-worker peak RSS on the representative PostgreSQL metropolitan fixture, while recording PostgreSQL server resource consumption and ruling out a hidden shift of excessive memory or I/O into the database. Require warm reuse to avoid real kernels and full input reads. Treat regressions greater than 5% as requiring repeat measurement and explanation rather than accepting noisy single-run comparisons.
5. Verify publication stays atomic across compute/persistence failures and cancellation. The UI/export generation must never mix old and new values.
6. Publish measured results, remaining limitations, reviewed commits and rollout instructions. Invalidate affected current computations through identities; retain historical manifests and use the existing release rollback mechanism. Do not maintain broken formulas as runtime compatibility modes.

Gate: all correctness criteria pass; the exact release candidate is tested; performance targets are demonstrated with stored comparative measurements. If a target is not met, report the shortfall and continue relevant optimization or obtain explicit agreement to a revised target; do not label the performance objective achieved. Commit, push and merge this final certification phase using the same delivery workflow as every earlier phase. Deployment status is verified separately according to the existing release automation and user authorization; creating this plan does not deploy anything.

## Finding coverage

| Review finding | Primary implementation phase |
| --- | --- |
| 1 Empty-category crash; 2 PT union | 1 |
| 3 Code identity; 4 resume | 2 |
| 5 immutability | 4 |
| 6 copying/Python rollups | 4, 5, 7 |
| 7 composite allocation | 5 |
| 8 repeated origin preparation; 9 duplicate searches | 6 |
| 10 unbounded fallback; 11 resource coordination | 7 |
| 12 obsolete/misaligned benchmarks | 0, 8, 9 |
| 13 unused formula dependencies | 3 |
| Dead-code/documentation cleanup | Every phase, finalized in 8 |

## Technical references checked for this plan

- PostgreSQL: [EXPLAIN and its measurement limits](https://www.postgresql.org/docs/current/sql-explain.html), [per-operation and parallel resource consumption](https://www.postgresql.org/docs/current/runtime-config-resource.html), and [COPY and ANALYZE guidance](https://www.postgresql.org/docs/17/populate.html). Apply the corresponding documentation for the deployed major version.
- Apache Arrow: [columnar layout and validity buffers](https://arrow.apache.org/docs/format/Columnar.html).
- NumPy: [universal functions](https://numpy.org/doc/stable/reference/ufuncs.html) and [copies versus views](https://numpy.org/doc/stable/user/basics.copies.html).
- DuckDB: [workload tuning and spilling](https://duckdb.org/docs/current/guides/performance/how_to_tune_workloads) and [out-of-memory guidance](https://duckdb.org/docs/current/guides/performance/oom).

These references support the implementation techniques, not the projected GHSCI performance numbers. Performance and correctness acceptance belongs to the fixtures and gates above.
