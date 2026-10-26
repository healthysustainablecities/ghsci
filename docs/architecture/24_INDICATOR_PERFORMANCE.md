# Indicator Performance Architecture

Status: **normative** for new or materially changed indicators.

This document defines the common execution architecture for indicator performance. The objective is not to hand-tune every slug. The engine provides efficient defaults, indicator families expose reusable work once, and one catalog-wide benchmark automatically covers every registered indicator.

The architecture follows the same principles used by modern analytical and geospatial systems: reduce data before Python, represent large data columnarly, vectorize homogeneous work, share immutable derived artifacts within a run, bound cache lifetime, and measure the complete production path.

## Performance tiers

Use the earliest tier that can solve the operation:

1. **Storage pushdown.** Filters, projections, joins, counts, and grouped aggregates execute in DuckDB against only required columns. Do not load geometries or result rows merely to count them.
2. **Run-scoped shared artifacts.** Expensive derived structures used by sibling indicators—spatial indexes, routing graphs, node tables, factorisations, transformed geometries, or shared family outputs—are computed once through `RunScopedArtifactCache`.
3. **Vectorized kernels.** Homogeneous arrays use NumPy, Arrow, Shapely ufuncs/STRtree, SciPy spatial indexes, or native graph batches. Python loops remain acceptable only over small groups or genuinely irregular control flow.
4. **Columnar result transport.** Large homogeneous numeric/integer results use `IndicatorResultBatch`; the worker validates ranges as arrays and the repository performs `INSERT ... SELECT` from Arrow. Existing row kernels are automatically adapted when their output is large and uniform.

**Float reductions are exactly-rounded or they are not parity-safe.** A mean over a *set* has no defined summation order, so only a correctly-rounded sum makes the result independent of one. CPython's `sum` (Neumaier since 3.12) and `math.fsum` agree; DuckDB's `sum` and `kahan_sum` and NumPy's pairwise `mean` do not. Reducing the density means with `np.add.reduce` still passes a small-fixture unit test while shifting the real published Turin values by `1.09e-11` — a silent revision of every density value and of the walkability chain downstream, disguised as a pure refactor. Reduce with `math.fsum`, and size the guarding test until it can actually detect the swap.

The storage rollups obey this too. `aggregate_by_parent` collects each parent's values and reduces them with `math.fsum`, so a grid mean has the same bits on either engine and on every run (a SQL `AVG` summed in parallel-aggregation order and did not), and the same bits as the Python rollup the default run uses. The one exception is `aggregate_weighted_by_parent`, which sums in child `feature_id` order: deterministic too, and the order Postgres already summed the published `pop_*` values in, so they did not move. Making it exactly rounded would revise each of them in its last bit, which is a separate decision.

This is a decision order, not a requirement to use every tier. A scalar regional aggregate should normally finish in storage or return one row; a million-cell numeric indicator should normally use pushdown plus a columnar batch.

## Shared artifact contract

`RunScopedArtifactCache` is the only cache for derived indicator work and immutable artifact decodes used by indicator execution. Canonical repository reads use `RunScopedInputCache` instead.

- The orchestrator creates one artifact cache per indicator phase and clears it deterministically when the phase ends.
- Keys identify all inputs and parameters that affect the value. A content digest is preferred; identity of an immutable canonical input is valid only within the same run-scoped cache.
- A namespace names the reusable computation family, not an indicator slug.
- Per-key single-flight locking prevents sibling tasks from computing the same cold artifact concurrently.
- Exceptions are never cached.
- Retention is bounded. No module-global or process-lifetime data cache is allowed.
- Values are shared by reference and must be immutable. A consumer that needs mutation makes a private copy.

The cache records hit, miss, wait, and compute telemetry automatically. This makes duplicated family work visible without indicator-specific instrumentation.

## Kernel and result contract

The authoring surface supports two output shapes:

| Shape | Use it for | Engine behavior |
|---|---|---|
| `Iterable[IndicatorResultRow]` | small, sparse, nullable, text/JSON, or heterogeneous results | streamed row validation and batched repository writes |
| `IndicatorResultBatch` | large, dense, homogeneous numeric/integer results | vectorized validation and Arrow/DuckDB persistence |

The worker may adapt a sufficiently large uniform row result to the columnar path. Performance-critical kernels should return `IndicatorResultBatch` directly so they also avoid allocating one Pydantic object per feature.

Result transport is an execution detail. Both paths preserve the same durable schema, feature-ID validation, range flags, lineage, transactionality, and result-set lifecycle.

## Constant-time input identity

Baseline indicator reuse and audit fingerprints use transactionally maintained,
scoped generations instead of rescanning or materializing high-cardinality row
lineage. A fingerprint is a version vector containing only the generations for
the declared inputs: feature type, `(feature type, observation attribute)`,
`(child feature type, relationship kind)`, and scenario. Grouped upstream
results additionally include the digest of the values the upstream result set
stored (`values_sha256`), so an upstream that recomputes to the same values
moves nothing. Parent feature generations are included whenever a relationship
query filters current parents.

The generation table is metadata, not a cache:

- Every canonical row and columnar writer bumps affected scopes inside the same
  DuckDB transaction as the mutation. A rollback therefore rolls back both.
- Exact feature no-ops do not bump a generation. Observation and relationship
  replacement writes do, because they retire and insert canonical rows.
- Existing databases are backfilled by the schema migration. If a scope row is
  absent, the repository fails safely to the legacy deterministic row digest.
  Direct writes to canonical tables are prohibited: mutating an existing scope
  outside a supported writer would bypass its generation and cannot be detected.
- A generation may over-invalidate a narrower projection, but it must never
  under-invalidate. Scope refinement is allowed only with mutation and parity
  tests covering every legal writer.
- Generation UUIDs are opaque identity tokens. Code must not infer ordering or
  time from them; `changed_at` is operational metadata only.

This makes fingerprint cost proportional to the number of declared inputs,
not city cardinality, while preserving deterministic cache invalidation.

## The fast path is measured, not assumed

Both efficiencies above degrade **silently** by construction: input resolution
falls back from a SQL pushdown to materialising Python rows whenever a
declaration shape is unsupported, and the reuse key returns `None` at seven
sites. In both cases the values are identical and only the cost changes, so no
correctness test can notice. Each therefore publishes what it actually did, as
counters on the task's existing `TaskPerformanceRecorder` — a free-form
`counters` dict, so no schema change and no new machinery.

| Counter | Meaning |
|---|---|
| `input_strategy_<strategy>` | one per resolved alias; `*_pushdown` ran in SQL, `*_rows_*` / `*_materialized` / `rollup_python` / `feature_count_python` came back as Python rows |
| `execution_class_<class>` | the class the **resolved plan** executed as; a `_python` suffix means a declared pushdown degraded |
| `execution_class_mismatch` | observed ≠ declared on a baseline (non-scenario) run |
| `reuse_key_derived` | the O(1) identity path produced a fingerprint |
| `reuse_key_bail_<reason>` | it could not, and why — exactly one fires per call |

Two derivations of the execution class are kept deliberately independent:
`execution_class_for_spec` (what the declaration promises, and the stable string
the certification baselines budget against) and `observed_execution_class` (what
resolution did). **Their disagreement is the signal** — collapsing them into one
function would delete the guarantee while looking like a simplification.

`tests/unit/test_catalog_execution_contract.py` pins both across the whole
catalog. Scenario runs record the class but are exempt from the mismatch
counter: the overlay rewrites rows in Python by design, so flagging it would be
a standing false alarm rather than a finding.

Known limits, so nobody reads more into the counters than they carry: a
reuse-key hit skips resolution entirely and therefore records no
`execution_class_*` at all (`reuse_key_derived` on that task is what explains
the absence), and the DuckDB adapters' own scenario fallbacks are invisible to a
resolver-level label.

### Fused relational validation

Set-based operators must not repeat a high-cardinality join merely to validate
the rows they aggregate. When invalid input requires a concrete witness for a
domain error, the grouped query carries a deterministic filtered witness (for
example, the first invalid child id and its weight) beside the aggregate. The
adapter applies the shared domain validator to that bounded witness after the
query. This preserves fail-closed errors and avoids a separate validation scan.

The population-weighted rollup is the reference implementation: one statement
joins indicator values, containment, current features, population observations,
and boundary multipliers; it returns each regional weighted mean plus any
invalid weight/multiplier witness. A contract test pins the repository method to
one existence guard and one fused statement so the duplicated join cannot
silently return.

## Geospatial rules

- Reproject once per reusable dataset, not once per feature or indicator.
- Build a spatial index once per shared geometry set and use bulk predicates or indexed queries.
- Avoid materializing a full routing graph for topology-only indicators; load node tables when edges and weights are irrelevant.
- Run graph searches for unique sources in native batches, then fan results back to features.
- Partition unions and overlays by connected component, tile, or spatial bin when this preserves semantics; never create an unbounded all-to-all intermediate.
- Keep geometry as WKB/Arrow until geometry operations are required, and project only required columns.
- Preserve exact boundary predicates and prove parity when replacing a spatial algorithm.

### Bounded network searches

A search with a radius pays for what lies within it, not for the graph. scipy's
`dijkstra` returns a dense row over every node per source, so a 500 m search in a
600k-node city costs the city each time. The searches that run per source are
therefore compiled numba kernels (`cache=True, nogil=True`) that write only what
they settle, run on threads over 4,096-source chunks, and check for
cancellation between chunks:

| Search | Kernel | Measured against the scipy search it replaced |
|---|---|---|
| Neighbourhood density (`reached_cell_means`) | `_reach_kernel.reached_cell_means_chunk` | London, 33,018 sources at 1,600 m: one thread 7.9x faster than scipy on six processes |
| `legacy_v4_16` nearest destination (`_leg_capped_distances`) | `_leg_cap_kernel.leg_capped_min_chunk` | synthetic 608,400-node graph, 4,000 seeds at 500 m: 33.7 s to 0.12 s (`tests/perf/test_leg_capped_distances_bench.py`) |

Each is bit for bit the scipy search it replaced, which stays in the tests as the
oracle. That holds because the kernel adds a path's lengths one at a time from
the source, in float64, as scipy does, and Dijkstra's answer is then the smallest
such sum whatever order equal nodes settle in. Both bounds are inclusive. A
reduction over sources is either exactly rounded (`fsum_cells`) or a minimum,
which does not depend on order, so neither chunking nor threads change a value.
Neither kernel can take a negative length; `_leg_capped_distances` refuses one.

### Node order of the routing graph

A routing graph's node indices are the network table's row order, which is OSM
id order. A street's nodes are numbered together, but a neighbourhood's streets
are spread over the whole range (on Las Palmas the two ends of a street are on
average 16% of the range apart; numbered at random they would be 33%), so a
bounded search jumps across its distance array and the CSR at every step. The searches therefore run on the
routing CSR renumbered by reverse Cuthill-McKee (`_reach_layout`, built once per
graph and cached beside the CSR). Sources go in through its `rank` and answers
come back through it, and a batch of sources is searched in layout order, so
consecutive searches touch the same memory. Nothing outside the three searches
(`reached_cell_means`, `distances_from_snaps`, `_leg_capped_distances`) sees a
renumbered index.

The stored tables keep their order. Their bytes are the network's
`artifact_sha256`, and the tie-breaks that read a position run on it: the
nearest node in the KDTree and the nearest edge in the STRtree (between two
equally near, the tree built in table order decides), the parallel-edge fold (a
NaN length seen first sticks) and the first cell of a node on a cell boundary.

Renumbering moves no value. A distance is the smallest sum of lengths over the
paths, added one at a time from the source, so it does not depend on which of
two equally far nodes is settled first; the bounds are inclusive; a mean is
exactly rounded and a minimum is a minimum. `tests/unit/test_routing_layout.py`
renumbers random graphs (ties, zero lengths, parallel and one-way streets) every
way and requires the same bits. `tests/e2e/test_reference_project_layout_parity.py`
computes every indicator of the Las Palmas reference project in the graph's own
order and on the layout, under each methodology, and requires the same bits,
flags and lineage.

| Searches | Graph order | Layout |
|---|---:|---:|
| Density search, 20,000 sources at 1 km, on a 608,400-node street grid numbered like OSM ids (`tests/perf/test_routing_layout_bench.py`) | 5.6 s | 2.9 s |
| Every search of a Las Palmas `legacy_v0` run (12k nodes), median of 11 | 0.53 s | 0.53 s |

Las Palmas fits in cache in either order, so it gains nothing. The layout takes
2 ms to build there and 0.2 s on the 608k-node grid, once per run.

### Network digests

`semantic_network_tables_sha256` and `legacy_network_sha256` name a network in
its `meta.json` and its sentinel, so their bytes are part of every cache's
identity. They are defined row by row (`str(id)`, `struct.pack` fields, WKB).
`ghsci.spatial.table_digest` builds each field for 65,536 rows at a time and
feeds SHA-256 the same bytes, so the hex is the row loop's: 26 s to 9 s on
London-sized tables (1.69M edge rows), 0.45 s to 0.11 s on Las Palmas. Most of
what remains is `_canonicalize_edges` (3.7 s at London scale), which the build
also calls. `tests/unit/test_network_digests.py` keeps the row loop as its
oracle and pins the hex of a fixture network.

## Automatic qualification

Performance is evaluated at two levels:

1. **Execution-class tests** validate shared primitives: single-flight and bounded cache behavior, columnar validation/persistence, transaction rollback, vectorized range handling, and row-path parity. A fix here benefits every indicator in the class.
2. **Catalog-wide end-to-end benchmark** (`tests/perf/test_indicator_benchmarks.py`) parametrizes over the registry in dependency order. Adding an indicator automatically adds a production-path measurement; no per-slug benchmark file is required.

Benchmark metadata includes category, computation kind, result grain, value type, result rows, dataset scale, and optional peak memory. Runtime telemetry adds result transport mode, row count, shared-artifact hits/misses, phase timings, SQL statement count, and RSS samples. Regressions should be grouped first by execution class and phase; inspect an individual slug only when it is an outlier after shared causes are excluded.

Synthetic benchmarks must represent scale classes (small, medium, city-scale) and preserve input shape, selectivity, and cardinality. Timing a tiny geometry or a warm duplicate-run lookup is not evidence for city-scale performance.

### Quantitative certification gate

A material optimization to a shared execution class is incomplete until it is
compared with its pre-change commit using
`tests/perf/certify_indicator_execution.py`. Certification uses an immutable
fixture, fresh subprocess/database clone per trial (with what a worker process
pays once, imports and the code identity, outside the timed window), external
process-tree RSS, phase telemetry, and a canonical result snapshot. Structural
fields and flags match exactly; floating values use the indicator contract's
`1e-12` relative and absolute tolerance because parallel aggregates are not
bitwise-order stable. Both relative improvement and absolute deployment budgets
must pass.
Correctness is a hard prerequisite: a candidate with different rows never
receives a performance score.

The certified relational classes are `relational_rollup.mean` (the four
sample-point to grid-cell generated rollups — daily living, walkability and
the two neighbourhood densities; the nine access grids moved to the direct
fused kernel, certified as `kernel.direct.grid_cell`) and
`relational_rollup.weighted_mean` (the thirteen population-weighted regional
rollups). Further physical operators add a class fixture and thresholds here,
rather than adding one-off benchmarks for individual slugs.

## Review checklist

- Can the computation be pushed into a projection or grouped query?
- Is a sibling indicator deriving the same structure or family output?
- Is the cache run-scoped, bounded, single-flight, correctly keyed, and immutable?
- Does the kernel avoid per-row Pydantic/geospatial object construction at large cardinality?
- Are spatial and graph operations bulk/indexed and intermediates bounded?
- Does the output use the appropriate row or columnar path?
- Does every canonical mutation bump each affected input generation in the same transaction?
- Do parity tests cover values, nulls, quality flags, boundaries, and duplicates?
- Does the catalog-wide benchmark and task telemetry expose its workload class without custom instrumentation?

## Prohibited patterns

- Module-global data caches or caches whose lifetime is the server process.
- Re-reading or rebuilding the same artifact independently in sibling indicators.
- `iterrows`, row-wise geometry transforms, or one SQL statement per result at city scale.
- Full graph construction for a node-only statistic.
- Unbounded Cartesian spatial joins, unions, or Python result-object lists when a columnar path applies.
- Raising a memory ceiling as the primary performance fix. Limits remain a safety backstop; algorithms and representations must fit below them with operational headroom.
