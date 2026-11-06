# Indicator engine rationalization (2026-11-06, version 5)

**Status:** proposed, for approval. Nothing here is implemented yet.

**Version 5 folds in a third review round** (§11.3). Three reviewers worked independently on
version 4:
- one checked every claim and mechanism against the code;
- one compared the architecture with the state of the art in November 2026, checking tool
  facts on the web;
- one ran the implementation plan's code in a scratch copy of the repository.

They confirmed the model, and found that several mechanisms were specified in ways that
would have been unsound or contradicted measured behaviour. Version 5 fixes each one with the
smallest change. The owner's decisions (§0, §10) are unchanged.

**The design in one paragraph.**
- Every piece of work is a node that declares what it reads: a download, a loader, a shared
  structure, an indicator, a map layer, the report.
- From those declarations alone, the engine derives the graph, the order, feasibility and
  the explanation. A read outside the declarations fails, for data and methodology rules
  alike.
- When a node becomes ready, its **key** is computed: its code, libraries, engines and
  platform, its declared rules and parameters, and the **digests** of what it read.
- A stored node with that key is reused. An input rebuilt with identical content moves
  nothing downstream.
- A plan made before running predicts all this, for the preview and the explanation. The
  decision is taken at the node, as a build system does.

This is the build-system model (Bazel's action cache and content store; the topological
scheduler with constructive traces of *Build systems à la carte*) applied to data. It is
built as a few small modules on tools the project already uses.

**Question.** Make the indicator engine efficient, modular, easy to extend with new
indicators, easy to maintain and to trace, with one owner for every rule, no duplication, and
one unique identity for every input. When two indicators need the same data product, it is
downloaded, prepared and computed once.

**Stance.** This is a rationalization, not a reuse of today's engine:
- start from what the engine must do (§2);
- give every current part a verdict (§3): kept on merit, redesigned, merged or removed.

**Scope.**
- **The indicator engine end to end:** planning, reading inputs, the machinery kernels
  share, result identity and reuse, persistence on both editions, checks and tracking.
- **One computation graph for the whole chain:** raw sources, loaders, the data products
  they write, shared structures, indicators, map tiles and the report.
- **Data preparation moves onto the graph late:** demand-driven loaders (S13) and shared
  prepared products (S14).
- **The workflow phases stay** (§0): data preparation, indicator computation, report
  generation. Each runs its slice of the graph.

**Builds on** `docs/INDICATOR_MODULARITY_REVIEW_2026-11-02.md`, whose declaration work has
landed. Its "would not do" list holds: no plugin system, no YAML indicators, no class
hierarchy of indicator types, no renaming of legacy-locked slugs.

**Method.** Superpowers.
- **Mapped first.** Five read-only reviews mapped the current pipeline: authoring;
  execution; identity and tracking; tests and dependencies; data products and the asset
  graph. Measurements: radon complexity, pylint duplicate-code, git churn.
- **Reviewed in three rounds.**
  1. Two independent reviews of version 2: one against the state of the art, one
     adversarial against the code.
  2. A simplicity pass (version 4).
  3. Three independent reviews of version 4: against the code, against the state of the
     art, and of the plan.

  Claims re-checked by hand are marked ✔.
- **Planned next.** After approval, each stage gets a detailed plan of small test-first
  tasks.

---

## TL;DR

- **The arithmetic is good; the engine around it carries accidental complexity:**
  - three identity mechanisms per result, none of which explains itself;
  - expensive shared structures invisible to the scheduler;
  - intermediates recomputed through thunks;
  - scenario handling threaded through the engine but reachable from no API or UI ✔;
  - one graph derived five times;
  - one way to run a phase in production, another in tests ✔.
- **One rule: every node declares what it reads, and the engine enforces it.**
  - Graph, order, feasibility and explanation are derived from the declarations, once.
  - A node can read only the data partitions and methodology rules it declared, just as
    Bazel's sandbox enforces declared inputs.
- **A key and a digest per node, decided when the node is ready.**
  - The key covers code, libraries, engines, platform, declared rules, parameters and the
    digests of what the node read.
  - Data products are digested per declared partition (POIs per category), from a content
    hash stored with every row. So a new pharmacy recomputes only pharmacy access, and a
    rebuild that writes the same rows moves nothing downstream.
  - Every recompute records its reason, from the stored key terms.
- **A plan before running predicts** each node: `reuse`, `compute: <reason>`, or
  `check: <upstream> may change`. The preview, freshness and the explanation read it; the
  decision is taken at the node.
- **Simple, recognized building blocks:**
  - the existing repository ports, returning Arrow;
  - Parquet in the existing artifact cache, pinned by what references it;
  - stdlib `graphlib` and `concurrent.futures`, and numba kernels;
  - checks as aggregate assertions, the way dbt tests and SQLMesh audits work;
  - RO-Crate for reproducibility.

  No orchestration framework, no new service, no new query layer.
- **Numbers.**
  - `v1` and new code move once, to exactly-rounded sums.
  - Legacy region sums get a stable order once, with sign-off. The move is in the last digits
    only, which already vary between projects today.
  - Every other legacy value stays bit-identical.
- **Proven** by committed reference values for every indicator in every methodology, a
  same-database soundness gate, and perturbation tests of the key.
- **Delivery.** Seventeen staged PRs, safety net first, promoted to production in release
  trains so users pay for one recompute per train. After S12, adding an indicator takes at
  most three edits, checked when the registry loads.

---

## 0. Decisions taken

| Decision | Choice |
|---|---|
| Approach | **Rationalize** the current engine: start from what it must do; each part kept on merit, redesigned, merged or removed. No second engine, no orchestration framework, no new query layer (§4.12). |
| May results move? | **Legacy bit-identical, with one exception:** legacy region sums are ordered by a stable record id, once, with sign-off (S9). **`v1` and new code** move once, to exactly-rounded sums (S9). |
| Delivery | **Staged PRs**, each green, shippable and reversible on its own (§7). Production is promoted in release trains, one recompute per train. |
| Recompute cost | **Identity early (S3), in one step.** Recompute hours are measured, and a pre-warm command ships with every train that recomputes. |
| Tracking | **Logs, metrics, reasons; no new services:** no OpenTelemetry collector, no lineage server. |
| Scenarios | **Removed from the engine.** The scenario data model and library stay. A future scenario feature uses overlay versions through the same keys and reads. |
| Intermediates | **Kept as Parquet in the existing artifact cache,** per project, pinned while referenced, and reused across runs. |
| Computation graph | **One graph from raw sources to the report.** A key and a digest per node, and every indicator's chain visible. Everything is fetched, prepared, built and computed once. Preparation is demand-driven, and project-independent prepared products from public sources are shared across projects. |
| Phases | **Keep the workflow phases** (data preparation, indicator computation, report generation). The graph decides demand and order, and each phase runs its slice in its own subprocess. A phase's freshness is read from the last run and the plan. ADR 0021 records this and amends ADRs 0003 and 0016. |
| Provenance | **A reproducibility package (RO-Crate) per published generation** replaces per-task lineage events that nothing would read. |
| Coverage | **Small bundled fixtures** (clipped imagery, a custom-area layer, a heat-enabled variant), and a test that requires reference values for every indicator or a written reason for its exclusion. |

---

## 1. Findings: the engine today

```
workflow phase "data_preparation"          loaders only     (orchestration/worker.py:175-207) ✔
workflow phase "indicator_computation"     indicators only
  -> plan: feasible slugs, topological order      indicators/planner.py:91-272
  -> task DAG (uuid5 ids, stored, resumed)        orchestration/dag.py:85-212; ADR 0003 D5
  -> Orchestrator._dispatch (402 lines)           orchestration/orchestrator.py:480-881
       run caches (input, artifact, ephemeral)    :797-816
       thread pool of IndicatorWorker.run_indicator (315 lines)  indicators/worker.py:249-563
       publish_generation (one transaction)       :838-849
  -> run-level OpenLineage START / COMPLETE       orchestration/lineage.py
```

**Size and shape.**
- 202 indicators, 183 of them generated from tables.
- Engine files measured for the size target:
  - **4,818 lines of identity, caching, resolution and task handling** in `indicators/`:
    `_input_resolver`, `_input_fingerprint`, `_reuse_key`, `_values_digest`,
    `_input_cache`, `_artifact_cache`, `_ephemeral`, `_result_writer`, `worker`, `planner`
    and `execution_class`;
  - **3,504 lines of orchestration** in `orchestration/`: `orchestrator`, `dag`, `worker`
    and `worker_runner`.
- Literal copy-paste is low (0.18%). The duplication that matters is structural.

**F1. Identity is three mechanisms, too broad in places, too narrow in others, and silent.**
- **Three mechanisms:**
  - a reuse key built from stored-data generations (`_reuse_key.py`);
  - a row-by-row fingerprint whenever that key gives up (`_input_fingerprint.py:204-347`);
  - an audit fingerprint read by one test (`worker.py:471-481`).
- **Too broad.** The key covers a shared core of 192 files (storage,
  `settings/deployment.py`, `performance.py`, the editorial labels), 18 library versions
  (loader-only ones included), and the whole methodology policy's SHA-256. So a library bump
  recomputes all 202 indicators in every project, and one rule all 202 in every project on
  that methodology.
- **Too narrow:**
  - The DuckDB spatial extension (with its own GEOS, PROJ and EPSG) is recorded but never
    hashed (`_code_identity.py:263-295`).
  - PostGIS is neither recorded nor hashed, although pushdown runs spatial SQL.
  - The Python version is not hashed. CI and production run 3.12; local environments may
    run 3.13.
  - The grid-cell post-filter reads policy and grid-cell attributes outside
    `ctx.methodology` (`worker.py:448-460`, `_analysed_cells.py`).
- **Silent.** Only the hash is stored, and retention prunes the previous set.

**F2. Expensive structures are invisible to the scheduler.**
- The routing graph, routing preparation, nearest-destination fields, intersections, the
  density pass and grid origins are built inside kernels.
- They are cached by `id(...)` keys, in a 32-entry first-in-first-out cache that the phase
  clears (`accessibility.py:290-1481`, `grid_accessibility.py:329`).
- Their time is booked to whichever indicator waited: on London at 8 workers that was 865 s.
- A shared structure is built with the policy of whichever consumer arrives first, and keyed
  on the policy version (`accessibility.py:301-358, 899-958`). That is sound today, because a
  phase runs one policy, but it ties every consumer to every rule the builder reads.

**F3. Intermediates are never stored.**
- 23 sample-point computations are stored as zero rows.
- When a consumer needs one, the producer is recomputed through a thunk, and the producer's
  time and counters land in the consumer's task (`_ephemeral.py`, `worker.py:604-658`).

**F4. Scenario handling spreads through the engine, but nothing reachable produces it.** ✔
- About 300 mentions across indicators, orchestration and both result stores.
- A Python copy of the SQL aggregation (`builtins/_kernels.py:683-724`) that multiplies in a
  different order from the SQL ✔. The test named "agree exactly" asserts `rel=1e-12` ✔.
- The library can create scenarios (`scenarios/grid_cell.py:134` calls `add_deltas`), and
  the layer routes accept a `scenario_id` (`api/routes/layers.py:168, 345, 614`). But no API
  route or UI page creates one.

**F5. One graph, derived five times; data products are not first-class.** ✔
- **Five derivations of the edges:**
  - the planner (`planner.py:55-88`);
  - the task DAG (`dag.py:41-55, 85-212`);
  - the scheduler (`orchestrator.py:1080-1113`);
  - the loader DAG (`loaders/dag.py:25-123`);
  - the advisory asset graph (`assets/graph.py:64-135`, ADR 0016).
- **The asset graph is incomplete.** It is keyed by name, and leaves out raw sources, data
  products, shared structures, the benchmark (written at provisioning, not by a loader) and
  the map tiles; the report is included. Only the impact preview reads it, and the UI shows
  that as one line of counts.
- **No way to see an indicator's chain:** no API, CLI or UI shows it.
- **Data products have no content identity** ✔. What loaders report as their output
  identity is one of:
  - the random generation UUID of each written scope;
  - an md5 over row ids and the ingestion run (`storage/duckdb/feature.py:559-579`);
  - nothing at all, for loaders that also write files: the OSM PBF and GeoParquet
    (`loaders/runner.py:155-174`).

  All of these are project-local.
- **Input versions are per feature type.** Most destinations live in `poi` (`open_space`
  and `pt_stop` are types of their own), so one new pharmacy invalidates every POI
  destination's field. An input cannot select a partition: `filters` is rejected
  (`decorator.py:145-149`), and the category is applied in Python inside the kernel.
- **Some declarations are incomplete.** `raster_grid` writes an observation under a key taken
  from its parameters but declares none (`raster_grid.py:140-145`), and `greenness` writes on
  other loaders' feature types.

**F6. Downloads are shared; preparation mostly is not; preparation is not demand-driven.**
- **Downloads** go through the shared fetch cache. GTFS is keyed by URL, not content
  (`loaders/builtins/_gtfs_fetch.py:484`).
- **Shared preparation:** the prepared street network and the population clip.
- **Per-project preparation:** the OSM clip and GeoParquet, the NDVI and urban-heat
  composites, and GTFS stats are recomputed per project, although several of their keys
  contain no project.
- **Not demand-driven.** Loaders run because a source is configured, not because a selected
  indicator needs them (`orchestration/resolver/apply_resolution.py:470-927`).
  - The `produces_*` declarations are hand-written and unchecked, and `osm` declares none.
  - An indicator that cannot be fed is dropped silently.

**F7. Two ways to run a phase; one large coordinator.** ✔
- **Two ways to run.** Production runs each phase in a subprocess; the in-process path is
  the test seam (`launch/run_launcher.py:140-164`).
- **One large coordinator:**
  - `Orchestrator` is 1,527 lines with 31 constructor arguments, and is built in three
    places;
  - `_dispatch` is 402 lines (complexity 44);
  - `run_indicator` is 315 lines (complexity 24).

**F8. Rows where columns belong, and locks that are easy to misread.**
- **Rows, not columns.** All nine grid access indicators are written row by row; one null
  sends any batch down the row path; geometry travels as hex WKB.
- **A safety lock, not a throughput lock.** The process-wide DuckDB lock exists because the
  spatial extension's process-global GEOS, GDAL and PROJ state crashes when two connections
  run spatial SQL at once (`storage/duckdb/transactions.py:26-44`) ✔.
- **Thread-dependent tiles.** Tile aggregates use unordered `sum` and `avg` in both editions
  (`storage/duckdb/tile.py:63-68, 355`; `storage_postgres/tile.py:471-477, 635-642`) ✔, so
  their last bits depend on the engine's parallelism.

**F9. Summation is not one rule.** ✔
- Sums are done four ways.
- Region values differ between two fresh projects with identical inputs, by up to 3.4e-15
  relative (about 15 ulps), for 11–16 values per methodology. The cause is
  `ORDER BY child_id`, which follows per-project ids.
- Grid means of intermediates use Python's `sum` in read order, `ORDER BY created_at, id`
  (`_input_resolver.py:142-170`; `storage/duckdb/feature.py:620-623`). Python 3.12's
  compensated `sum` has kept them order-stable in every measurement so far, but nothing
  guarantees it.

**F10. Tracking gaps, two of them defects.** ✔
- **Lost log context.** Indicator threads lose the run's log context: the pool copies only
  the principal (`orchestrator.py:1267-1272`). Copying the *whole* context instead would
  break ADR 0018, because a context variable holds the Postgres connection
  (`ghsci_server/storage_postgres/_connection.py:250`).
- **Defect: no completion guard.** A finished result set can be completed again.
- **Defect: lineage replaced.** An orphan reconcile replaces a result's lineage.

**F11. The safety net does not pin values, and covers about a third of the catalog.**
- **Same commit.** The parity test compares two runs of one commit.
- **Coverage.** The reference project computes values for about 70 of 202 indicators. It
  has no custom areas, urban heat is off, and imagery is stubbed out.
- **Wrong path.** It pins the persisted-intermediates arithmetic, not the production
  default. In production mode the 23 sample-point intermediates are never stored
  (`worker.py:567`), so no production-mode reference can see them.
- **One edition.** Postgres has no reference run.

**F12. Constraints any target must keep** (found by the third review round, §11.3) ✔.
- **Three workflow phases**, not two: `data_preparation`, `indicator_computation` and
  `report_generation` (`workflow/registry.py:322-331`). Map tiles are built when indicator
  computation publishes (`orchestration/publication.py:64-88`).
- **Postgres feature writes already have two transports**, chosen by whether row-level
  security is active for the session (`storage_postgres/columnar_apply.py:281-312`): text
  `COPY` for the deployed owner role, measured 24.7% faster on London's 1.6M points, and
  `unnest` for the restricted role, where Postgres refuses `COPY FROM`. A per-write
  partition `ANALYZE` is measured as essential (2,802 s against 0.7 s,
  `_partitions.py:94-110`).
- **The artifact cache prunes** every project artifact not touched during a full loader run
  (`cache/maintenance.py:227-250`, called at `orchestrator.py:869`), and its shared LRU budget
  knows no roots.
- **The network product stores absolute paths** under randomly named generation directories
  (`loaders/builtins/network.py:984-985`; `cache/artifacts.py:488-490`), so a content-identical
  rebuild changes the row.
- **The API never opens the project database during a phase** (ADR 0016, decision 2;
  `launch/run_launcher.py:155-158`). Today's preview is three-state for that reason
  (`assets/impact.py`).
- **Keys are decided when a task runs**, not when it is planned (`indicators/worker.py:320`):
  a consumer's key needs its upstream's values digest, which exists only after the upstream
  has run.

---

## 2. What the engine must do

1. **Declare** an indicator once: inputs (with the partitions they read), grain,
   parameters, the methodology rules it reads, its kernel, its copy.
2. **Decide** what to compute and why, and **predict** it before running. Recompute exactly
   what changed, and stop as soon as values stop changing (early cutoff).
3. **Read inputs** as columns, with filtering and grouping pushed into the database.
4. **Compute** in dependency order, within one CPU budget, cancellable and resumable.
5. **Share expensive structures** across indicators, and account for them like any other
   work.
6. **Write** results as columns, and publish a generation atomically.
7. **Check** every data product and result against a contract before anything downstream
   uses it.
8. **Explain** every node: its chain, what it did, how long it took, whether it was reused
   or computed, and why.
9. **Two editions** (DuckDB, Postgres) with one logic.
10. **Reproduce legacy methodologies bit for bit**, apart from the one signed-off ordering
    in §0.
11. **One identity per node.** A key says what produced it, and a digest says what it
    contains. The same data product is recognised wherever it is needed in a project, and
    across projects by key.
12. **Do every piece of work once:**
    - download each source once, prepare each product once, build each structure once,
      compute each result once;
    - reuse them across indicators and runs, and across projects where the product depends
      only on public sources;
    - prepare only what the requested outputs need.
13. **Be reproducible outside the app.** A published result can be exported with everything
    needed to cite and re-derive it.

---

## 3. Verdicts: every current part against §2

| Current part | Verdict | Target |
|---|---|---|
| Indicator specs, family tables, `register_from_table` | **Keep, trimmed** | Dead surfaces removed; each spec declares the partitions and rules it reads (family defaults); checked at load. |
| Reuse key + row fingerprint + audit fingerprint | **Merge into one key** | One key per node, complete and narrowed (§4.2), computed when the node is ready, as today. The row and audit fingerprints are deleted once scenarios leave the engine. |
| Values digest | **Keep** | The digest of results, as today. |
| Generation stamps and md5s as product "identity" | **Replace** | Partition digests from a stored per-row content hash (§4.2). |
| Planner, task DAG, scheduler, loader DAG, asset graph | **Merge into one graph** | `ghsci.graph` derives every edge once from the nodes' `reads`. The planner and asset graph become views of it; the task DAG, which chains every loader and makes every indicator wait for all of them, is superseded (S4). |
| Phase freshness beside node keys | **Merge the authority** | Freshness is read from the last run's manifest and the plan, including what was published (§4.3). ADR 0021. |
| Shared artifacts cached by `id()` | **Redesign as structure nodes** | Declared, keyed with their own parameters and rules, built once, released when their last consumer finishes (§4.4). |
| Ephemeral intermediates with thunks | **Redesign** | Parquet in the existing artifact cache, per project, pinned while referenced (§4.7). |
| `GHSCI_PERSIST_SAMPLE_GRAIN` research override | **Retire in S8** | The Parquet intermediates serve the same research use, and DuckDB reads them in place. |
| Scenario paths in the engine | **Remove** | Gone from the planner, resolver, key, stores and the Python arithmetic. The scenario data model and library stay. Layer routes refuse a `scenario_id` until a scenario feature exists. |
| `InputResolver` and five `isinstance` switches | **Redesign** | One `InputKind` per input model with two methods, `reads` and `read`. Reads go through the existing repository ports, scoped to the node (§4.5). |
| Python aggregation copies; the persisted vs ephemeral rollup paths | **One path** | The ports filter and group in SQL and return per-parent lists; `reduce.py` does the arithmetic by one rule, for both editions and both storage modes (§4.6). |
| `run_indicator`; row and batch write paths | **Redesign** | Node steps: read → compute → check → write → record. `ResultBatch` is the only output. |
| `Orchestrator` built three times; in-process path | **Split, one entry** | `run_phase(job)` is the only entry, in production and in tests. It ships under a new phase version, and the old one is kept while workflows reference it (ADR 0003 D11). |
| Three single-flight caches | **Merge** | One read cache per run, structure nodes, and the artifact cache. |
| Two result repositories | **Merge the core** | `ResultStoreCore` plus edition adapters. Completion is status-guarded. Postgres keeps today's transport choice (§4.7). |
| Methodology policy | **Keep, trimmed** | `legacy_v4_16 = replace(legacy_v0, …)`, typed access, a view that enforces each node's declared rules, and a new `reduction` rule. |
| Process-wide DuckDB lock | **Keep** | It prevents native crashes. Narrowing it needs a stress test on DuckDB 2.0 and a measurement that it matters; Turin says it does not today. |
| Artifact-cache pruning | **Keep, add pins** | Published generations and running plans pin what they reference; both prunes skip pinned artifacts (§4.7). |
| Run-level lineage; nothing per task | **Redesign** | A task record per node, a run manifest per run, the OpenLineage terminal event derived from the manifest, and an RO-Crate per published generation, built on request (§4.9). |
| Syntax-tree code identity; numba kernels; atomic publish; subprocess worker; two editions; repository ports; Postgres write transports | **Keep, on merit** | Each meets §2. |

---

## 4. The target engine

**Five rules the design follows.**
1. **Declare, derive, enforce.** A node declares what it reads, data and rules. The edges,
   order, feasibility, key and explanation are derived from that declaration, and a read
   outside it fails.
2. **Input-addressed work, content-addressed data.** A key says what produced a node; a
   digest says what it contains.
3. **One mechanism per concern.** One graph, one key, one digest rule, one reduction path,
   one record per node.
4. **Existing seams and recognized tools first.** Repository ports, the artifact cache, the
   standard library, Arrow, Parquet. A new tool enters only where §4.12 shows it pays.
5. **Measure before optimizing.** No speculative fast paths. Each performance change states
   its numbers before and after.

### 4.1 Shape

```
Node     declares reads(); run() produces its output
         kinds: source · loader · data product · structure · indicator · output
Graph    {node: reads}, derived once (ghsci.graph), ordered by graphlib
Plan     before running: demand, feasibility, order, and a predicted mark per node:
         reuse | compute: <reason> | check: <upstream> may change
Decide   when graphlib releases a node, after everything it reads is written and digested:
         key = hash(code, libraries, engines, platform, declared rules, parameters,
                    digests of reads)
         reuse if the key is stored, its output present and its checks current; else run
Run      one subprocess per phase; a thread pool within one CPU budget; cancel;
         resume under the same code, or supersede after a deploy
         node:  read ──► compute ──► check ──► write ──► record
                 │                     │         │          │
         scoped ports → Arrow    assertions  ResultBatch  TaskRecord → log, run manifest
Store    edition adapters behind the ports; artifact cache (Parquet, pinned) for
         intermediates; atomic generation publish
Export   RO-Crate per published generation, built on request
```

### 4.2 Identity: a key and a digest per node

**The key: what produced the node.** It hashes these terms:

- **Code.** The import closure reached from the node's entry: its kernel or builder, its
  input kinds and the value path.
  - The walk **stops at excluded modules**, rather than subtracting them afterwards. Without
    that, `decorator.py` reaches `registry.py`, `metrics.py` and every family module, and
    `idl.py` reaches `methodology.py`: 93 files from one family module.
  - Excluded, each with a reason and a test:
    - `methodology.py`: rules are key data, declared per node;
    - `registry.py`, `metrics.py`, and the `ghsci.indicators` package facade: catalog
      plumbing;
    - `observability`, `performance`, `api`, editorial copy, catalog projections,
      `settings/deployment`, `settings/reporting`;
    - storage bookkeeping (completion, retention, reconcile), which moves into modules of
      its own;
    - the inactive edition's storage adapter.
  - So editing one family module recomputes that family only, as today's two-level identity
    already intends (`_input_fingerprint.py:95-101`).
  - Value-path code leaves `worker.py` in S3, so its log lines are outside every key.
- **Libraries.** The third-party packages the closure imports directly, plus a curated list
  of the native numeric libraries they load (llvmlite for numba, the GEOS of shapely, the
  PROJ of pyproj and its data). Other installed distributions are recorded, not hashed: the
  transitive closure reaches `certifi`, `urllib3` and `tzdata`, and security bumps of those
  must not recompute anything. The Python version is hashed.
- **Engines.** Read once per phase:
  - DuckDB, with its spatial extension and that extension's GEOS, PROJ and EPSG;
  - or PostgreSQL, with `postgis_full_version()` normalised (install paths removed).
- **Platform.** One term: machine architecture, operating system and libc, NumPy's enabled
  CPU features, numba's target CPU, and the environment variables that change values
  (`NUMBA_*`, `NPY_DISABLE_CPU_FEATURES`, `PROJ_NETWORK`). NumPy's runtime SIMD dispatch can
  change float64 results between machines. The reference values are pinned to the CI
  platform.
- **Methodology rules: declared and enforced.**
  - Each node declares the rules it reads; families set a default. Declared names are
    checked against the policy's rule list (`methodology.py:667`) at load.
  - A node receives a **view**: a `MethodologyPolicy` subclass (the IDL requires one,
    `idl.py:346`) in which every undeclared rule raises `UndeclaredRuleError`, naming the
    node and the rule.
    - The error is deliberately not an `AttributeError`, so `getattr(policy, name, default)`
      cannot swallow it. Rules are read that way today, sometimes with a computed name
      (`accessibility.py:521`, `_spatial_ops.py:41`, `city_profile.py:843`), which is why
      declaration beats static analysis.
    - Operations that read every rule (equality, hashing, `asdict`, `replace`, iteration)
      raise too. The engine compares, hashes and serialises the full policy outside the
      view.
    - `version` is not a rule, and the view does not expose it. Caches that key on it today
      (`accessibility.py:356, 956`; `grid_accessibility.py:336`) key on structure keys
      instead.
  - Rules read outside `ctx.methodology` today become declared reads:
    - the grid-cell post-filter (`worker.py:448-460`);
    - the resolver's `regional_mean_missing_cells` and `population_border_cells`
      (`_input_resolver.py:292, 1190`), through the view passed to `read()`;
    - the report's `gtfs_coverage_gate` (`reports/about.py:65`).

    Loaders take rules only through their parameters (`apply_resolution.py:372-925`), which
    are in their key.
  - **Shared structures, until S6 makes them nodes:** every consumer of a shared structure
    declares the union of the rules its builder reads, checked at load. Otherwise the first
    consumer to build it could fail, or a sibling's build could be reused under a key that
    lacks a rule.
  - An undeclared read can no longer cause a stale result. At worst, one node fails loudly.
- **Data files.** `scientific_resources` and bundled data (the taxonomy YAML, the 25-city
  benchmark) are source nodes, hashed by content.
- **What it read.** The digest of every node in `reads()`:
  - a data product partition: its partition digest;
  - an upstream result: its values digest (today's early cutoff, kept);
  - a structure: its key;
  - a source: its content checksum. GTFS is keyed by content. Imagery uses STAC item ids,
    plus `file:checksum` or the ETag, plus the processing baseline.
- **The node itself:** slug, spec version and network mode (`_reuse_key.py:275-282`), its
  parameters, and one **schema version**: an integer that replaces three scattered switches.

**The digest: what the node contains.**
- **Results** keep the values digest.
- **Data products** are digested per declared partition, from a **content hash stored with
  every row**: the "hashdiff" column of Data Vault, and the checksum data-diff tools sum.
  - **Written by the writer, in Python, identically in both editions.** It is a 128-bit
    BLAKE2b over the row's canonical bytes:
    - features: id, WKB, canonical JSON attributes, source record;
    - observations: feature id, value type, the IEEE-754 bytes of `value_numeric`,
      `value_text`, `value_json`, quality flag;
    - relationships: kind, child id, parent id.

    Engine hash functions are not used. They follow SQL equality rather than bytes (−0.0
    equals +0.0; NaNs are equal), and nothing promises they are stable across versions.
  - The upsert compares this hash instead of four fields (`storage/duckdb/feature.py:263-270`).
  - **The partition digest** is the row count plus the sum of the row hashes modulo 2¹²⁸.
    It is order-independent: one aggregate, the same in both editions.
    - It is recomputed in the write transaction on every mutation: writes, retirements,
      reconciles. Every such path already bumps a generation term in that transaction
      (`storage/duckdb/feature.py:479-495`, `observation.py:240-283`,
      `columnar_apply.py:187-200`; Postgres `feature.py:166-172`).
    - Existing rows are backfilled in S3, and S0b measures what that costs.
  - **Partitions are declared on the product.** `poi` is partitioned by category, and
    relationships by kind and child type; most products are a single partition.
  - **What it guarantees:**
    - A new pharmacy changes only `poi[pharmacy]`. Its consumers benefit once inputs select
      partitions (S7); until then an input that reads `poi` keys on all of it.
    - A loader rerun that writes identical rows changes no digest. The store keeps a
      feature's id when its content is unchanged (DuckDB `feature.py:263-299`, Postgres
      `feature.py:126-152`). Postgres replaces relationships and observations even on an
      identical apply, so their hashes leave out their own row ids.
    - Read order follows `created_at, id`. Ids are in the hash and rows are never updated in
      place, so an unchanged digest means an unchanged read order.
  - **Locators are not content.**
    - File products are identified by the member checksums the artifact catalog already
      records.
    - A feature that points at files stores a relative, content-addressed locator
      (ADR 0008 D2). Today the network product stores absolute paths under random directory
      names (F12); with relative locators, an identical rebuild keeps its row and id.
  - **Digests identify content within a project.** Changed rows get fresh random ids, so the
    same data in two projects digests differently; across projects, products are recognised
    by key (S14).

**Stored and explained.**
- Terms are stored before hashing. Diffing them against the previous set gives
  `recompute_reason`, for example:
  - `code: builtins/access_scores.py`
  - `library: numba 0.68.1→0.69.0`
  - `input: poi[pharmacy]`
  - `methodology: population_density_integer`
  - `engine: postgis 3.5→3.6`
- **Reuse** requires three things: the same key, the stored output present, and every check
  current and not blocking (§4.8).
- **Proven sound** by the same-database gate and the perturbation tests (§5).

### 4.3 The computation graph, the plan and the decision

**One node model.** The graph is plain data, with no graph library: a project has a few
thousand nodes.

```python
@dataclass(frozen=True)
class NodeId:
    kind: Literal["source", "loader", "product", "structure", "indicator", "output"]
    name: str          # "poi", "nearest_destination", "pct_access_500m_pt_any_score"
    part: str = ""     # partition or mode: "pharmacy", "walk"
    params: str = ""   # digest of a structure's own parameters, e.g. its distance cap
```

- `NodeId` lives in a leaf module that loaders and indicators can both import, since the
  import contract forbids loaders to import the indicators.
- Every node exposes `reads() -> tuple[NodeId, ...]`. It is computed from declarations:
  - IDL inputs, which gain a partition selector in S7;
  - `upstream_loaders`;
  - `produces_*`, which becomes a function of a loader's parameters and feature types (F5:
    `raster_grid`, `greenness`);
  - the layer registry: map layers are data-driven, and a layer reads the indicators it
    draws;
  - for the report, `REPORT_SLUGS` plus the methodology, the basemap, templates,
    translations and `settings/reporting`.
- `graphlib.TopologicalSorter` orders the graph.

| Kind | Example | Reads, from | Digest | Phase |
|---|---|---|---|---|
| Source | OSM extract, population raster, GTFS feed, imagery item, bundled YAML | — (locator + pin) | content checksum | data preparation |
| Loader | `osm`, `network`, `poi`, `sample_points`, `raster_grid`, `gtfs`, the benchmark (now a loader) | `upstream_loaders`, sources | — (its products carry digests) | data preparation |
| Data product | `network`; `poi[pharmacy]`; `sample_point`; observation `grid_cell.population`; relationship `spatial_containment[grid_cell]` | its loader (`produces_*`) | partition digest | data preparation |
| Structure | routing preparation, nearest-destination field per category and distance cap, density pass, intersections, grid origins | its builder's declarations (§4.4) | its key; content when persisted | indicator computation |
| Indicator | `sp_distance_pt_osm_any_m` … `pop_pct_access_500m_pt_any_score` | IDL inputs, via `InputKind.reads` | values digest | indicator computation |
| Output | map tiles; the PDF report | the layer registry; the report's inputs | file checksums | tiles when indicator computation publishes; the report in report generation |

Checks are not nodes. They belong to the node they check (§4.8).

**One indicator's chain** (from the live registry, abridged):

```
pop_pct_access_500m_pt_any_score                    indicator · region
└─ pct_access_500m_pt_any_score                     indicator · grid cell
   ├─ pct_access_500m_pt_osm_any_score              indicator · grid cell
   │  ├─ nearest_destination[pt_osm_any]            structure: shared by sample-point,
   │  │  ├─ routing[network]                        structure   grid and custom-area access
   │  │  │  └─ network ← loader network ← loader osm ← source OSM extract
   │  │  └─ poi[public transport] ← loader poi ← loader osm ← the same extract, fetched once
   │  ├─ sample_point ← loader sample_points ← network
   │  ├─ grid_cell ← loader raster_grid ← source population raster
   │  └─ region ← loader region
   ├─ pct_access_500m_pt_gtfs_any_score
   │  ├─ nearest_destination[pt_gtfs_any]           structure, on the same routing[network]
   │  └─ pt_stop ← loader gtfs ← source GTFS feed (keyed by content)
   └─ sp_access_pt_any_score ← sp_access_pt_{osm,gtfs}_any_score
                             ← sp_distance_pt_{osm,gtfs}_any_m   intermediates (artifact cache)
weights: observation grid_cell.population ← loader raster_grid
```

**The plan predicts; the node decides.** A consumer's key contains its upstream's digest,
which does not exist until the upstream has run. So:
- **The plan**, made before running, gives demand, feasibility, order, and a predicted mark
  per node. A node whose inputs may change is marked `check: <upstream> may change`; that is
  the same three-state answer today's preview gives (`will_update`, `will_check`).
- **The decision** is taken when `graphlib` releases the node, once everything it reads is
  written and digested: compute the key, then reuse or run. Today's worker already decides
  this way (F12). This is the topological scheduler with constructive traces of
  *Build systems à la carte*.
- **The run manifest** stores both marks for every node. The invariant is that the final
  marks equal what ran, and that every predicted `reuse` was a final `reuse`.

**What the graph is used for:**

1. **Demand.** The plan walks back from the requested outputs: enabled indicators, map
   layers, the report. An inventory test checks that every layer and report read is
   declared.
2. **Feasibility.** A node is feasible when everything it reads is. A requested output that
   cannot be fed becomes an incident with its reason, not a silent drop.
3. **Order.** Within a phase, a node waits only for the nodes it reads.
4. **Preview and freshness.**
   - The API never opens the project database during a phase (F12). So the impact preview
     and the freshness view read the last run's manifest, plus the difference in
     configuration and code since then.
   - A phase is current when that run's final marks cover everything now requested, nothing
     changed since, and the published generation holds exactly that run's results. A run
     cancelled or crashed before publishing is therefore not current.
5. **Resume.**
   - A run resumed under the same deployed code re-plans. Every finished node is reused by
     key, and persisted tasks absent from the new plan are cancelled.
   - A run interrupted by a deploy is not resumed. A new phase run supersedes it and reuses
     what finished, by key.
   - Persisted task rows stay the record of what ran (ADR 0003 D5, D6), and the executor is
     chosen by phase version, which the worker job starts to carry in S5.
6. **Explanation.**
   - `GET /api/v1/projects/{id}/graph?target=<slug>` returns the chain with kind, key,
     digest, marks, checks and reason, under project-read authorisation.
   - Engine and library versions are shown to administrators only.
   - The indicator page draws the chain (S4b).
7. **Run manifest.** Each run stores its plan, its decisions and its outcomes, so any past
   run can be explained and diffed. A manifest is kept while a published generation
   references a result it produced.

**Sources advance only by an explicit refresh.** An optional observe step (an ETag, STAC's
`updated`) lets the plan show "newer upstream available" without recomputing, as Dagster's
observable source assets and dbt's source freshness do.

**Declarations are verified in both directions.** A loader's written partitions must equal
its `produces_*` set, computed from its parameters (an empty product is allowed). This catches
undeclared writes, the direction that starves consumers. `osm` declares its file products.

**ADR 0021, written in S4, records:**
- the three phases are kept, each running its slice of one graph;
- keys, decided at each node, decide reuse; the graph decides demand and order; the plan
  predicts;
- freshness and the preview are read from the last manifest and the plan;
- resume re-plans under the same code, and a deploy supersedes;
- the import contract lets the scheduler use `ghsci.graph`, while `ghsci.assets` stays an
  API-layer view.

It amends:
- ADR 0003: D5's persisted edges remain the record; D10's stamped fingerprints become stored
  key terms; D11's phase versions govern the executor change;
- ADR 0016: "a no-op data preparation still publishes" becomes "a phase whose nodes are all
  reused publishes nothing new".

### 4.4 Structure nodes

- **Each structure is a declared node:**
  - routing preparation;
  - the nearest-destination field, per destination category and distance cap;
  - intersections, the density pass, and grid origins.

  Each one:
  - declares its reads and the rules its builder uses;
  - carries its own parameters in `NodeId.params` (the distance cap, `density_buffer_m`,
    the intersection tolerance, the snap rules), so two consumers with different parameters
    never share a field;
  - has a key and a task record, and its time is its own.
- **Built once per run, released after its last consumer.**
  - It is built before its first consumer and held in memory.
  - The plan gives it a reference count of its consumers, and it is dropped when the last
    one finishes.
  - The scheduler prefers ready consumers of structures that are already built, which
    bounds how many are alive at once.
- **Fine-grained by construction.** A nearest-destination field reads `poi[category]`, so a
  new POI rebuilds only its own category's field.
- **Persistence across runs** is decided on S6's measurements. The candidates are the
  nearest-destination fields and the density pass, kept as Parquet in the artifact cache.

### 4.5 Reading inputs

```python
class InputKind(Protocol[I]):
    def reads(self, inp: I) -> tuple[NodeId, ...]: ...                    # edges, key terms
    def read(self, inp: I, ports: Ports, rules: MethodologyView) -> pa.Table: ...
```

- **Two methods, and the second is held to the first.** `read` receives ports scoped to the
  node.
  - Each port call maps to a `NodeId`, and a call outside `reads(inp)` raises
    `UndeclaredReadError`: the same enforcement as for rules.
  - Inputs gain a partition selector, and `read` pushes it into the query, so a kernel
    receives only the partitions it declared. Today `filters` is rejected and the category
    is applied in Python (F5).
  - A perturbation contract test per input kind, per edition, on the bundled fixture,
    checks two things:
    - changing a declared partition changes the key;
    - changing anything undeclared leaves `read`'s output unchanged.
- **Reads go through the existing repository ports** (`storage/interfaces/`).
  - S7 changes the read methods the engine uses to return Arrow tables, with geometry as
    binary WKB, decoded once per run. Today they return row objects and small typed
    containers.
  - Each edition's adapter keeps its SQL. The ports filter, join and group in the database,
    and return per-parent lists; the arithmetic is `reduce.py`'s (§4.6).
- **Intermediates are read from Parquet with pyarrow, in both editions.** Postgres cannot
  query Parquet in place.
- **Kernels never get a database handle.** Builtins receive Arrow inputs, and an import
  contract enforces it.
- **The DuckDB lock stays.** DuckDB 2.0 is stress-tested before anyone narrows it, and only
  if a measurement shows it matters. Turin's 85.7 s at 1 worker against 83.9 s at 8 says it
  does not today.

### 4.6 Computing and writing

- **Node steps:** read → compute → check → write → record, each about 60 lines or fewer.
- **One output type.** `ResultBatch` is an Arrow record batch with nulls as validity bits.
  Lineage is a batch constant plus optional per-row columns, and the stored `lineage_json`
  text is produced exactly as today.
- **One reduction path,** `indicators/reduce.py`, with the methodology rule `reduction`. It
  covers every reduction (region sums, grid means of intermediates, weighted means), not
  only region sums:
  - **`ordered`** (legacy): today's order until S9. From S9 on, sums are ordered by
    `(source_record_ref, feature id)`. A record reference is unique only per type and
    source, hence the tie-break. This is the signed-off one-time move, and comparisons are
    exact after it.
  - **`exact`** (`v1` and new indicators): products as `(value × weight) × multiplier`, and
    sums by `math.fsum`. It is measured at London scale (1.6M points) before it is adopted.
  - One path serves both editions and both storage modes, so the persisted and ephemeral
    rollups stop diverging.
- **One CPU budget.**
  - A single setting, `executor.cpus`, defaults to the CPUs this process may use:
    `os.process_cpu_count()` on Python 3.13+, which honours `PYTHON_CPU_COUNT` for
    containers with a CPU quota; on 3.12, `os.sched_getaffinity` on Linux and
    `os.cpu_count()` elsewhere.
  - It is divided among the indicator workers, the reach workers
    (`_reach_worker_count`, `_accessibility_core.py:1238`) and DuckDB's threads, so they
    never oversubscribe. No kernel uses numba's `parallel=True`.
- **Order-stable tiles first.** Tile aggregates become order-stable (`SUM(… ORDER BY …)`) in
  both editions *before* any thread count changes. A test at 1 and 8 threads is the gate.

### 4.7 Storing

- **One store core.** `ResultStoreCore` plus the DuckDB and Postgres adapters.
- **Guarded transitions.** Completion requires `status = 'running'`, and the orphan
  reconcile merges lineage instead of replacing it.
- **Postgres writes keep today's transport** (F12).
  - Text `COPY` when row-level security is inactive for the session, as for the deployed
    owner role; `unnest` when it is active, as for the restricted role, where Postgres
    refuses `COPY FROM`. The predicate exists already.
  - Result writes adopt the same predicate in S8, if a measurement shows a gain.
  - The per-write partition `ANALYZE` stays: it is measured as essential.
  - New tables (key terms, digests, manifests, pins) get row-level-security policies under
    ADR 0018.
- **Intermediates** go into the existing artifact cache (`loaders/_artifact_cache.py:222`,
  `get_or_build_cached`; `docs/architecture/CACHING.md`). That cache already has a
  catalog, staging, leases, checksums and garbage collection.
  - They are stored as Parquet with zstd: values keyed by feature id, with no geometry,
    since the geometry is in the product already.
  - They live under the project's own tier-2 path, as today's project-scoped catalog keys
    require (`_artifact_cache.py:244-274`).
- **Pins, so garbage collection cannot delete what is referenced.**
  - Publishing a generation pins the intermediates its results reference.
  - A running plan pins what it will read, as a lease that ends with the run.
  - Both prunes skip pinned artifacts: the per-project prune after a loader run, and the
    shared LRU budget.
  - Deletion is by pressure and by missing pins, never because a product stopped being
    requested.
- **The shared tier (S14)** holds only products whose key has no project term *and* whose
  sources are all public: OSM, public imagery, public GTFS URLs. Uploaded data never
  qualifies, which a test checks.

### 4.8 Checks

- **A check is a declared assertion attached to a node,** with a severity:
  - `block` stops the node's consumers;
  - `warn` is recorded.

  dbt tests, SQLMesh audits and Dagster asset checks all work this way.
- **Checks run where the data is.**
  - Product checks are aggregate queries through the product's port: counts, invalid
    geometries, CRS, nulls in required attributes, conservation. One query per product.
  - Result checks run on the in-memory `ResultBatch`: range and type, which is today's
    validation, generalized.
- **A check outcome is keyed** on the node's digest and the check definition's hash.
  - A reused node keeps its outcome only while both match.
  - A new or tightened check re-runs on reused products without recomputing them: checks
    are cheap.
- **First checks:**
  - CRS and geometry validity;
  - schema and attribute types;
  - row-count bounds, with an explicit policy for empty products;
  - population conservation (the audit exists, ADR 0009);
  - network connectivity;
  - GTFS calendar validity and expiry;
  - plausible POI counts;
  - for results, value range and type.
- **Where results go:** into the task record and the run manifest, and drawn in the graph
  view.
- **Why.** In city comparisons, bad inputs are the most common real failure. This makes them
  visible where they enter.

### 4.9 Tracking and provenance

- **Log context per thread, without connection state.**
  - The submitting thread captures only the log-context dictionary, and the pool thread
    rebinds it. No other context variable crosses the thread boundary, as ADR 0018
    requires.
  - The task id is bound. Each task is one node, which its task record names.
  - The log format already has a W3C `trace_id` field, so a collector could be added later
    without changing the records.
- **One `TaskRecord` per node,** holding:
  - kind, outcome, duration and step phases;
  - rows written;
  - predicted and final marks, and `recompute_reason`;
  - check results;
  - execution class;
  - peak memory, for structures.

  It goes to the JSON log, to `task_run_performance` and to the run manifest.
- **One run manifest per run:** the plan, the decisions and the task records. The existing
  run-level OpenLineage terminal event is derived from it, so there is one source of truth.
- **Reproducibility package (S11).**
  - A detached RO-Crate 1.3: JSON-LD served by an API endpoint, built on request, not
    stored. It follows the Workflow Run Crate profiles, with Provenance Run Crate for
    per-node detail.
  - It is built from each member result's stored key terms. A generation holds results
    reused from earlier runs, whose manifests are kept while referenced.
  - It contains:
    - sources, with checksums and DOIs; for OSM, the extract's checksum and its replication
      sequence number;
    - software, Python, engine and platform versions;
    - methodology and settings;
    - each node's key terms, separating what was predicted from what ran.
  - It can be downloaded from the results page and cited. Per-task lineage events are not
    added.

### 4.10 Authoring after the rationalization

- **An explicit registry.** `build_builtin_registry()` builds it, and `Registry.validate()`
  runs at load, checking:
  - every target exists;
  - grains come from one enum, in the IDL;
  - a grouped input is finer than its result grain;
  - parameter models forbid extra fields;
  - every input kind is implemented;
  - no indicator depends on itself;
  - every declared methodology rule and partition exists (S3, S7);
  - every consumer of a shared structure declares its builder's rules (S3).
- **Less boilerplate.** One `FamilyRow` with spec defaults (the rules and partitions read
  among them), and shared input constants.
- **Fewer special cases.** `pt_any` becomes a `Combined` destination, and rollup metadata is
  derived from the base spec.
- **Copy outside identity,** validated both ways at load.
- **Adding an indicator** is a row or an `@indicator`, its copy, and optionally a
  translation. Snapshots regenerate with one command.

### 4.11 Delivered behaviour, by level

| Level | Unit | Identity | Kept in | Shared across | Today |
|---|---|---|---|---|---|
| Download | source | content checksum (GTFS by content; imagery by STAC item) | shared fetch cache | projects, runs | mostly; GTFS by URL |
| Preparation | data product partition | partition digest (in a project); key (across projects) | project DB; shared tier of the artifact cache when project-free and public (S14) | runs; projects when project-free and public | network and population only |
| Structure | structure node | key, with its own parameters; content when persisted | memory; artifact cache when persistent | indicators, grains; runs when persistent | one run, invisible |
| Result | indicator | key; values digest | result store; intermediates in the artifact cache | runs | over-invalidated, unexplained |
| Output | tiles, report | key over values digests, report inputs and tool versions | as today | runs | no key |
| Check | assertion | node digest + check definition | task record, run manifest | — | none |

### 4.12 Tools, as of November 2026

**Built on** (all already dependencies, unless marked):

| Concern | Tool | Note |
|---|---|---|
| Local engine | **DuckDB 2.0** (LTS, 21 October 2026), spatial extension | Pinned `duckdb==2.0.0`; the first patch release is announced for November 2026, and the pin moves to it after the reference values pass. GEOMETRY has been a core type since 1.5; most spatial functions are still in the extension. |
| Server engine | **PostgreSQL + PostGIS**, through **psycopg 3** | Row-level security per ADR 0018. PostgreSQL 19 still refuses `COPY FROM` under row-level security. |
| Data in memory | **Apache Arrow** (pyarrow) | The interchange between ports, kernels and stores. |
| Kernels | **numba** (≥ 0.67) | All five kernels are compiled with `nogil=True`. |
| Intermediates | **Parquet** in the artifact cache | Values keyed by feature id; no geometry. |
| Graph and execution | stdlib **`graphlib`** and **`concurrent.futures`** | A few thousand nodes need no graph library or cluster. |
| Declarations | **Pydantic 2** | IDL, parameters, settings. |
| Architecture rules | **import-linter**, ruff's banned imports | Extended: kernels cannot import storage; `duckdb` stays confined by ruff `TID251`. |
| Row content hashes | stdlib **`hashlib.blake2b`** | Engine-independent. |
| Provenance | **RO-Crate 1.3**, Workflow Run Crate profiles (Provenance Run Crate 0.5) | New in S11; a JSON-LD document, no dependency required. |
| Imagery identity | **STAC** item ids, `file:checksum` | New in S4. |
| Run lineage | **OpenLineage**, run-level | Kept; derived from the manifest. |
| Tests | **Hypothesis**, **syrupy** (new, test-only) | Oracles, snapshots. |

**The model, borrowed rather than adopted:**
- Bazel and Buck2: action cache and content store, which give a key and a digest per node;
  declared inputs enforced; the execution platform in the key; outputs that must be present
  to count.
- *Build systems à la carte*: a topological scheduler with constructive traces and early
  cutoff, deciding at each node.
- Salsa and Shake: early cutoff.
- Nix: garbage-collection roots, here pins.
- Dagster: the terms asset, materialization, data version, stale cause and check; observable
  sources.
- Data Vault and data-diff tools: the stored row hash, and summed hashes as a table checksum.

**Considered and rejected:**

| Option | Why not |
|---|---|
| Dagster (1.13) as the runtime | Graphs differ per project and would become dynamic partitions; its data versions would be a second source of truth beside the result store; the step-per-subprocess model clashes with one DuckDB writer and the native-state lock; it adds a daemon, instance storage and a second UI (ADR 0007). |
| Apache Hamilton, Kedro | They wire functions by name, which would fight 183 table-generated slugs, and own none of: pushdown reads, two editions, atomic publish, bit-identical numerics. |
| Snakemake, Nextflow | File-oriented workflows; results here are database rows. |
| Ray, Dask | One project runs on one machine, and a thread pool already saturates it. |
| Ibis or SQLGlot as a query layer | The repository ports already isolate each edition's SQL; a portable layer would be a second query path beside them, and the spatial SQL differs by edition anyway. |
| ADBC for reads | No measured need: reads are not the bottleneck today. |
| DuckLake, Iceberg, lakeFS, DVC | Atomic generations already give snapshots, and the Postgres edition needs row-level security. |
| Free-threaded Python 3.14 | No GIL contention has been measured: the numba kernels and DuckDB already run outside the GIL. numba called its free-threading support experimental as of 0.65 (March 2026). |
| OpenTelemetry collector | Owner decision (§0). The log format already has a W3C `trace_id` field. |
| Pandera, Great Expectations | Product checks are aggregates best run in the database; a dataframe validator would pull whole products into memory. |
| Engine hash functions for digests | They follow SQL equality rather than bytes, and are not promised stable across versions. |
| H3 | g1 and the block pyramid already partition space. |
| Polars in numerics | Parallel sums break exactness. |

---

## 5. Safety net (comes first)

- **Reference values for every indicator, in every methodology.**
  - The Las Palmas project, plus small bundled fixtures (S0b): clipped imagery tiles, a
    custom-area layer, and a heat-enabled variant.
  - A coverage test requires every registered slug to have reference values in every
    methodology, or to sit on an exclusion list with a reason and the stage that removes it.
  - Runs use the production default for intermediates, so the 23 sample-point intermediates
    are not stored. They are excluded until S8, when the reference reads them from the
    Parquet intermediates. Until then, a nightly run in the persisted mode covers them and
    checks that every other value matches production mode.
  - Per slug, the values store a digest over rows sorted by `source_record_ref`, the row
    count, and samples. Small (region) slugs keep their exact values.
  - Until S9, region figures compare within 32 ulps (the measured spread is about 15); so
    does any slug that a second fresh project shows varying, which then keeps its values
    instead of a digest. From S9 on, everything compares exactly.
  - A regeneration lists only values that moved beyond the tolerance, with the largest ulps
    per slug, and keeps old values that are within it.
  - Values are read through a stable storage-interface method, not internal tables, so S8's
    storage change does not break the oracle.
  - Reference values are pinned to the CI platform (§4.2).
- **When they run:**
  - the default methodology on every value-path PR from S0a;
  - every methodology on every value-path PR from S0b, when one shared run per methodology
    serves every reference-based check;
  - Postgres nightly;
  - production promotion waits for the value-path reference job.
- **The same-database soundness gate** (from S3), per methodology:
  1. Take the base: main's post-merge reference database, cached by commit and lock-file
     hash.
  2. Upgrade to the head on that database, and run, letting each node decide.
  3. Force a recompute of everything: loaders, structures, intermediates, indicators and
     shared products. This run doubles as the head's shared reference run.
  4. Fail any node that was reused in step 2 but whose recompute differs.
  - Lock-file PRs run base and head in their own environments.
  - "Value-path PR" is decided by path rules, independent of the closure under test.
- **Perturbation tests**, for the keys the gate cannot exercise:
  - **S3, once:** perturb each excluded module and each unhashed library; the values must
    not move. At S3 every key changes, so the gate alone would prove nothing about S3's own
    key.
  - **Per input kind, per edition (S7):** changing a declared partition changes the key;
    changing anything undeclared leaves the read unchanged.
  - **S14:** the same project-free product reached from two projects has one key, and a
    product built from an upload never enters the shared tier.
- **Generated catalog snapshots** replace hand-pinned counts.
- **Catalog-wide invariants on synthetic data:**
  - running twice gives the same bits;
  - 1 worker equals N workers;
  - values stay within their range and type;
  - final marks equal what ran, and every predicted `reuse` is a final `reuse`.
- **Deterministic budgets** per execution class: statements, rows materialised, structures
  built.
- **Costs measured once, used by every stage:**
  - recompute hours per project size (Las Palmas, Turin, London-scale);
  - the row content hash: write overhead, and backfill time at London scale.
- **A test kit,** and local registries instead of the global one.

---

## 6. Invariants kept, and their proof

| Invariant | Proof |
|---|---|
| Legacy values bit-identical, except legacy region sums once in S9 | Reference values for both legacy methodologies on every value-path PR; the rule-by-rule legacy oracles |
| `v1` moves only in S9, last bits | Reference values exact before and after; S9's regeneration reviewed |
| No stale reuse | Same-database soundness gate per methodology; perturbation tests; declared data and rule reads enforced; generation-bump contract test |
| Routing renumbering moves nothing | `tests/e2e/test_reference_project_layout_parity.py` |
| Atomic publish, upstream binding, resume, cancel | `tests/integration/test_orchestrator.py`; e2e suites, run against `run_phase` |
| Editions agree | `tests/contract/`; the nightly Postgres reference run |
| Kernels bit-exact against scipy | Hypothesis oracles (`test_leg_cap_kernel.py`, `test_reached_cell_means.py`) |
| Map values independent of thread count | Order-stable tile aggregates in both editions, tested at 1 and 8 threads |
| Nothing referenced is garbage-collected | Pins; a test that prunes during a run and after a publish |

---

## 7. Delivery: seventeen staged PRs, in release trains

**Every stage:**
- is test-first;
- passes the full CI, with the soundness gate from S3 on;
- reports Las Palmas and Turin numbers before and after;
- has a **compatibility section** in its detailed plan, covering:
  - read-compatibility with the previous release's stored data, for one release;
  - a version N against N−1 test on the same database;
  - the recompute it causes;
  - its feature flag, where the stage is risky.

**Release trains.** PRs merge one by one. Production is promoted in trains, so users pay for
one recompute per train, with one pre-warm.
- Every file in `indicators/` is hashed into today's keys. So even S0a's registry check
  recomputes every project under today's identity, and S1 and S2 do too.

| Train | Stages | Why together |
|---|---|---|
| 1 | S0a–S3 | Today's identity recomputes on each; S3's new identity recomputes once more. One recompute, with S3's pre-warm command. |
| 2 | S4–S8 | Executor, structures, reading and writing change engine closures. |
| 3 | S9–S12 | The signed-off move, checks, the reproducibility package, authoring. |
| 4 | S13 | Behind a flag, after a dry run. |
| 5 | S14 | Behind a flag. |

Recompute is lazy: a project pays on its next run, not on deploy.

| Stage | Content | Recomputes | Compatibility / flag |
|---|---|---|---|
| **S0a** Reference values, validated registry | §5 reference values (Las Palmas, production config, the default methodology on every value-path PR); coverage test with exclusions; `Registry.validate()`; `build_builtin_registry()` | all, under today's identity (train 1) | — |
| **S0b** Coverage and gates | Bundled fixtures; storage-interface read of values; same-database gate harness; one shared reference run per methodology; Postgres nightly; persisted-mode nightly; cost measurements; snapshots, invariants, budgets; test kit | none | — |
| **S1** Defects | Completion guard; lineage merge on reconcile; log context without connection state | all, under today's identity (train 1) | — |
| **S2** Scenarios out of the engine | Engine paths removed; layer routes refuse `scenario_id`; library and data model kept | all (train 1) | old result sets stay readable |
| **S3** Identity | §4.2 in one step: the closure walk stopping at exclusions; direct libraries plus native ones; engine and platform terms; declared rules enforced by the view, with consumers of shared structures declaring their builders' rules; value-path code out of `worker.py`; row content hashes, backfilled, and partition digests (whole types until S7 adds selectors); stored terms and `recompute_reason`; row and audit fingerprints deleted; schema version; pre-warm command; soundness gate on; the one-time perturbation test | **all, once**; then only what changes touch | one release of reading the old key form |
| **S4** Graph as a projection | `ghsci.graph` (`NodeId`, `reads`); feasibility and indicator edges tested equal to today's planner, the task DAG superseded; `produces_*` as functions of parameters, verified both ways; source ids (GTFS by content, imagery by STAC item) and observe steps; relative locators for file-backed features; requested-but-infeasible incidents; predicted marks, manifest, preview and freshness from the manifest; explain endpoint; ADR 0021 | none in values | — |
| **S4b** Graph view | The indicator page draws its chain | none | — |
| **S5** Executor | `run_phase`, `Orchestrator` split into node steps, decisions at each node, `TaskRecord`, resume and supersede; the worker job carries the phase version | engine closures (train 2) | **new phase version (ADR 0003 D11)**; the old one kept while referenced |
| **S6** Structures and CPU budget | Order-stable tile aggregates in both editions first; structure nodes with their own parameters and rules, reference-counted; `executor.cpus` | accessibility closures (train 2) | flag on persistence |
| **S7** Reading | `InputKind` (`reads`, `read`); partition selectors pushed into the ports; node-scoped ports raising `UndeclaredReadError`; ports return Arrow; `InputResolver` removed; no database handles in kernels; perturbation contract tests. Tested: a new pharmacy recomputes only pharmacy access | engine closures (train 2) | — |
| **S8** Writing and storing | `ResultBatch` only; intermediates as Parquet in the artifact cache (per project, no geometry) with pins; `ResultStoreCore`; Postgres result writes on the existing transport predicate, if measured faster; the persisted-mode override and its nightly retired; intermediates enter the reference values | affected closures (train 2) | reuse requires the intermediate to be present; old rowless sets recompute once |
| **S9** Reduction | `reduction` rule over every reduction; `v1` exact, measured at London scale; legacy ordered by `(source_record_ref, feature id)`; then exact comparison | `v1`, and legacy reductions (train 3) | **signed-off one-time last-bit move**; CHANGELOG |
| **S10** Checks | §4.8 assertions with severities, keyed by node digest and check definition; blocked nodes never reused | none in values | warn-only for one release, then block |
| **S11** Reproducibility package | Detached RO-Crate 1.3 per published generation, from members' key terms, served on request | none | — |
| **S12** Authoring | `FamilyRow`, shared inputs, `pt_any`, derived metadata, typed methodology, one grain enum, dead surfaces removed, generated docs | affected closures (train 3) | — |
| **S13** Demand-driven preparation | Loaders scheduled on graph edges (closed PR #423 revisited); only requested loaders run; layer and report demands declared; products kept when a demand is toggled off, retired when their source is removed (as today) | changed loaders | **flag, with a dry-run report first** |
| **S14** Shared prepared products | A shared tier of the artifact cache for project-free keys over public sources: OSM clip and parse, NDVI and heat composites, GTFS stats | none in values | **flag**; cache budget measured |

---

## 8. Success measures

| Measure | Today | Target |
|---|---|---|
| Identity mechanisms per result | 3 + values digest | key + digest |
| Ways a data product is identified | 3 (generation UUID, md5 of ids, none) | 1 (partition digest from row hashes) |
| Inputs that can move a value but are not in the key | spatial extension, PostGIS, Python, platform, out-of-context reads | none (gate, perturbation tests, enforced declarations) |
| Indicators recomputed by a log edit outside the value path / by a loader-only library bump | 202 / 202 | 0 / 0 |
| Indicators recomputed by editing one family module | 202 | that family's |
| Indicators recomputed by one methodology rule | 202 on that methodology | only those that declare it |
| Indicators recomputed by an engine or platform change | none hashed | all (by design) |
| Nearest-destination fields rebuilt when one POI category changes | all | the changed category only |
| Recomputes with a recorded reason | 0% | 100% |
| Indicators with committed reference values | ~70 of 202 | all, or excluded with a reason and a stage |
| Places that derive edges / switch on input kind | 5 / 5 | 1 / 1 |
| An indicator's full chain visible | no | API (S4), UI (S4b) |
| Data products checked against a contract | 0 | all (S10) |
| Shared structures visible and accounted | 0 of 6 kinds | all |
| Intermediates recomputed for a consumer | every forced use | never |
| Rollup arithmetic paths | 3 | 1 per reduction rule |
| Ways to run a phase | 2 | 1 entry |
| Grid access results written row by row | 9 of 9 | 0 |
| Indicator log lines with run and task ids | 0% | 100% |
| Longest engine function | 402 lines | ≤ 150 (node steps ≤ 60) |
| Region figures identical across fresh projects | no | yes, all methodologies (S9) |
| Map tile values independent of thread count | no | yes, both editions |
| Recomputes users pay over the programme | — | one per release train |
| Files edited to add a routed destination | 5 + snapshots + counts | 2 + one regeneration |
| Projects re-preparing a shared OSM parse or composite for the same extract and area | all | none (S14) |
| Engine code in the files named in §1 | 4,818 / 3,504 lines | at least a third less (an indicator, not a goal) |

---

## 9. Risks

| Risk | Mitigation |
|---|---|
| A key misses an input (stale reuse) | Same-database soundness gate per methodology, forcing every node kind; perturbation tests; declared data and rule reads enforced; engine, platform and library terms |
| A shared structure is built under one consumer's rules and reused under another's | Until S6, every consumer declares its builder's rules (checked at load); from S6, structures are nodes with their own rules and parameters |
| An undeclared read fails a node in production | Reference values for every indicator in every methodology exercise the declarations in CI; the error names the node and what it read; one node fails, not the run |
| The row content hash costs too much | Write overhead and backfill measured at London scale in S0b; computed in the writer from bytes it already holds |
| Garbage collection deletes a referenced intermediate | Pins from published generations and running plans; both prunes skip them; tested |
| Shared products leak data across tenants | The shared tier admits only project-free keys over public sources; uploads never qualify; tested |
| Recomputes surprise users | Release trains, one recompute each; hours measured per project size; pre-warm command; a notice in the UI's update preview; lazy recompute |
| Rollback across a stage | Read-compatibility for one release; N against N−1 test; phase versions kept while referenced (ADR 0003 D11) |
| A deploy interrupts a run | The run is superseded, not resumed across code versions; finished nodes are reused by key |
| Demand-driven planning starves an output | `produces_*` computed and verified both ways; layer and report reads inventoried; requested-but-infeasible incidents; S13 behind a flag with a dry run |
| Structure memory | Reference-counted release; consumers of built structures first; the worker memory limit; S6 measured on London-scale networks |
| Values that depend on parallelism or read order | Order-stable tile aggregates in both editions before any thread change; one reduction rule over every reduction (S9); ids in the row hash fix read order |
| Snapshot diffs approved unread | No protected branches here (ADR 0013), so the regeneration lists moves beyond tolerance in the PR, and S9's move is signed off explicitly |
| A new DuckDB major has early bugs | The pin moves to 2.0's first patch release only after the reference values pass on it |
| CI cost | The default methodology first; one shared run per methodology from S0b; the gate's base cached from main; Postgres nightly |

---

## 10. Decisions taken

**At approval (2026-11-06):**
1. **Legacy region sums** are ordered by `source_record_ref` in S9: a signed-off one-time
   last-bit move, with exact comparison after it.
2. **Persisting structure nodes** is decided on S6's measurements.
3. **The Postgres default executor workers** stay at 1 until the CPU budget is measured.
4. **One computation graph from raw sources to the report** is added, at the owner's request.

**After the two reviews (2026-11-06):**

5. **Phases:** the workflow phases are kept. The graph decides demand and order, and
   freshness comes from the last run and the plan (ADR 0021).
6. **Provenance:** a reproducibility package (RO-Crate) per published generation replaces
   per-task lineage events.
7. **Coverage:** small bundled fixtures, and a coverage test over every indicator.

**Versions 4 and 5 (2026-11-06), for approval:** the simplicity pass (§11.2) and the third
review round (§11.3) change mechanisms, not decisions. Release trains (§7) change how
production is promoted, not the staged PRs.

The implementation plan is `docs/INDICATOR_ENGINE_PLAN_2026-11-06.md`.

---

## 11. Review record

### 11.1 Round one: two independent reviews (version 2 → 3)

Version 2 was reviewed independently twice: once against the state of the art (with web
sources), and once adversarially against the code. Their verified findings, and what
changed:

| Finding | Verified | Change in version 3 |
|---|---|---|
| The soundness gate compared two fresh projects, whose keys always differ (random ids), so it could never fire | ✔ | Same-database gate (§5) |
| "Content id" for data products: the code has only project-local version stamps, and nothing for file products | ✔ | Key + digest per node (from version 5: partition digests from stored row hashes, §4.2) |
| One graph across phases conflicts with production's two phases, ADR 0003 (D5, D11) and ADR 0016 | ✔ | Phases kept; ADR 0021; freshness from the plan; resume by re-planning; executor under a new phase version |
| Concurrent DuckDB reads (the old S6) misread the lock, which prevents native crashes | ✔ | Lock kept (§4.5) |
| The key missed the spatial extension, PostGIS, Python, transitive libraries and out-of-context reads; a dynamic proxy under-approximates the rules read | ✔ | §4.2 terms (from version 4: declared rules, enforced) |
| The reference tolerance (4 ulps) was below the measured spread (about 15) | ✔ | 32 ulps until S9, then exact |
| The legacy stable ordering contradicted "legacy never moves" | ✔ | Owner decision: signed-off one-time move (S9) |
| The reference covered about 70 of 202 indicators, pinned the non-default path, and ran two methodologies only nightly | ✔ | Fixtures, coverage test, production config, every methodology on value-path PRs, Postgres nightly, a stable read interface |
| Copying the whole context into threads would carry the Postgres connection (ADR 0018) | ✔ | Capture and rebind only the log context (§4.9; S1) |
| Postgres binary `COPY` is refused under row-level security | ✔ | `unnest` for the restricted role (from version 5: today's `COPY` path for the owner role kept too, §4.7) |
| Tile aggregates depend on DuckDB's thread count | ✔ | Order-stable before the CPU budget |
| No migration, rollback or pre-warm story | ✔ | Compatibility section per stage; pre-warm; N against N−1 tests; flags |
| Missing: checks and contracts, a run manifest; also input versions too coarse, outputs and imagery outside the graph, a new file cache duplicating the artifact cache, products retired on toggle | ✔ | §4.8; §4.3 manifest; partitioned inputs; output and source nodes; artifact cache; GC by roots |
| Per-task OpenLineage that nothing reads; a second resume mechanism; "content id everywhere" as a slogan | ✔ | RO-Crate instead; resume by re-planning; key + digest |
| "Nothing produces scenarios" was too strong | ✔ | §1 F4 names the library code and layer routes; S2 decides both |
| Numbers without a named file list; `os.sched_getaffinity` absent on macOS; CODEOWNERS unenforceable here | ✔ | Files named in §1; a CPU setting with a portable default; per-slug diff in the PR |

Both reviews agreed on the core: build in-house, use Dagster's and Bazel's vocabulary, and do
not adopt a framework runtime.


### 11.2 Round two: the simplicity pass (version 3 → 4)

Each mechanism was asked whether it is the simplest one that meets §2. Seven were not, and
were replaced; round three then corrected three of the replacements (marked ‡):

| Version 3 | Version 4 | Status after round three |
|---|---|---|
| Three ways to identify a data input: a version stamp, a later content digest, and "selection backdating" | One partition digest, written with the data | Kept; the digest now comes from a stored row hash ‡ |
| Methodology reads found by static analysis, recorded at run time, and compared in CI | Declared rules, enforced by a view | Kept; the view's edge cases specified, and shared structures covered |
| `ReadQuery` objects rendered to SQL by per-edition dialects | The existing repository ports return Arrow | Kept; the ports are now scoped to the node |
| `InputKind` with four methods | Two (`reads`, `read`) | Kept; `read` is now held to `reads` by enforcement ‡ |
| Structure memory estimates, a budget-driven store, consumer-draining eviction | Reference-counted release | Kept; structures now carry their own parameters |
| Postgres binary `COPY` where allowed, `unnest` elsewhere | `unnest` only | Reversed ‡: today's two transports stay, because production runs as the owner role, where `COPY` works and is measured faster |
| A mutation test of S3's exclusion list | Dropped | Restored as a one-time perturbation test, because at S3 every key changes and the gate alone proves nothing about S3's own key |

### 11.3 Round three: three independent reviews of version 4 (version 4 → 5)

One reviewer checked the design against the code, one against the state of the art in
November 2026 (with web sources), and one ran the plan's code in a scratch copy. Every
finding below was re-checked by hand before it changed the design.

| Finding | Change in version 5 |
|---|---|
| A plan made before running cannot know a consumer's key, which needs its upstream's digest; "plan marks equal what ran" fails whenever early cutoff fires | The plan predicts in three states; the key is decided when the node is ready (§4.3), as the worker does today |
| Data reads were declared but not enforced; relationships and the parent filter were missing from the digests | Node-scoped ports raise `UndeclaredReadError`; perturbation tests per input kind; relationship partitions (§4.2, §4.5) |
| Shared structures are built under the first consumer's policy, so rule views could fail nondeterministically or reuse under a key lacking a rule | Consumers declare their builders' rules until S6; structure nodes carry their own rules and parameters from S6 (§4.2, §4.4) |
| The import closure reaches every family module and `methodology.py` through `decorator.py` and `idl.py` | The walk stops at exclusions; `methodology.py`, `registry.py`, `metrics.py` and the facade excluded (§4.2) |
| Transitive library collection reaches `certifi`, `urllib3`, `tzdata` | Direct imports plus a curated native list; the rest recorded, not hashed |
| The execution platform (CPU features, libc, numba target) is outside the key | One platform term; reference values pinned to the CI platform |
| The digest arithmetic was unspecified; engine hashes follow SQL equality and may change across versions | A stored BLAKE2b row hash computed by the writer; the digest is a modular sum of those (§4.2) |
| Observation digests omitted `value_json` and `value_type`, which the z-score kernel reads | Every column a consumer reads is hashed |
| The network product's absolute paths under random directories defeat early cutoff | Relative, content-addressed locators; file products identified by member checksums |
| A structure's identity lacked its own parameters (distance cap, buffers) | `NodeId.params` |
| Partition reads are not declarable today (`filters` is rejected) | A partition selector pushed into the ports (S7); until then inputs key on whole types |
| Rules read outside `ctx.methodology` were under-counted; `version` is not a rule | Listed and routed through the view or parameters; caches re-keyed on structure keys |
| Three workflow phases, not two | Phases named; outputs assigned (§4.3) |
| The API cannot read the project database during a phase | Preview and freshness from the last manifest and the plan |
| Freshness ignored publication | Current only if the published generation holds the run's results |
| Resume by re-planning conflicts with ADR 0003 D5/D6 across a deploy | Resume under the same code; a deploy supersedes; the worker job carries the phase version |
| The task DAG cannot be reproduced from `reads` (it chains every loader); layers are data-driven; some `produces_*` are wrong | S4 tests feasibility and indicator edges; the task DAG is superseded; `produces_*` computed from parameters |
| Artifact pruning would delete intermediates; the proposed roots were unreachable | Pins written to the cache catalog at publish and per run |
| Postgres premises were false: `COPY` is live for the owner role, measured 24.7% faster; the per-write `ANALYZE` is essential | Today's transports and `ANALYZE` kept |
| Check outcomes were not keyed, so a tightened check never re-ran on reused products | Outcomes keyed by node digest and check definition |
| Shared products and intermediates sit outside row-level security | Intermediates per project; the shared tier only for public sources |
| An RO-Crate from one manifest misses results reused from earlier runs | Built from members' key terms; manifests kept while referenced; detached crate |
| "No deletion on toggle" conflicted with retirement on source removal | Toggles keep products; removing a source retires them, as today |
| Grid means of intermediates also depend on read order | The reduction rule covers every reduction |
| Users would pay about six full recomputes over the programme | Release trains |
| The persisted-intermediates override would keep two storage modes | Retired in S8 |
| Tool facts: RO-Crate 1.3 is current, Provenance Run Crate 0.5, numba's floor is 0.67, Dagster 1.13 was April 2026, the DuckDB 2.0 source | Corrected (§4.12, appendix) |
| Smaller facts: 31 constructor arguments and three construction sites; the asset graph includes the report; `duckdb` is confined by ruff; most, not all, destinations are POIs; Postgres tiles are unordered too | Corrected in §1 and §4 |

All three reviewers confirmed the core model and the decision to build in-house. None found a
defect that requires reversing an owner decision.

---

## Appendix: evidence

- **Mapping reviews:** five read-only reviews of `125e050`:
  - authoring and registration;
  - planning and execution;
  - identity, caching, persistence and lineage;
  - tests, quality gates and dependencies;
  - data products and the asset graph.
- **Design reviews:** three rounds (§11).
- **Measurements:**
  - radon and pylint `symilar`;
  - `git log` churn over 60 days (91 engine commits);
  - the reference-project comparisons of 2026-10-27, which measured F9;
  - the Postgres write measurements recorded in `storage_postgres/columnar_apply.py` and
    `docs/architecture/POSTGRES_RLS_INGESTION_EXPERIMENT.md`.
- **Tool facts, checked in November 2026:**
  - DuckDB 2.0.0, released 21 October 2026, long-term support; a first patch release
    announced for November 2026 (duckdb.org/2026/10/21/announcing-duckdb-200). GEOMETRY a
    core type since 1.5 (duckdb.org/docs/1.5/sql/data_types/geometry).
  - PostgreSQL's `COPY` reference, still in version 19: `COPY FROM` is not supported on tables
    with row-level security active (postgresql.org/docs/19/sql-copy.html). A patch to lift
    it (commitfest 6178) is uncommitted.
  - numba 0.65 (31 March 2026) called its free-threaded 3.14t support experimental; the
    project's floor is 0.67 (August 2026).
  - RO-Crate 1.3, June 2026 (researchobject.org/ro-crate/blog/2026-06-23/announcing-ro-crate-1-3);
    the Workflow Run Crate profiles, Provenance Run Crate 0.5
    (researchobject.org/workflow-run-crate/profiles).
  - Dagster 1.13, April 2026 (dagster.io/blog/dagster-1-13-octopuss-garden).
  - `os.process_cpu_count()` and `PYTHON_CPU_COUNT`, Python 3.13.
  - Mokhov, Mitchell, Peyton Jones, "Build systems à la carte: Theory and practice",
    *Journal of Functional Programming* 30 (2020).
