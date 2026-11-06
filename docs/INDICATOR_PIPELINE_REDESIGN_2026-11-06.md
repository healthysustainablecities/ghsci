# Indicator engine rationalization (2026-11-06, version 3)

**Status:** proposed, for approval. Nothing here is implemented yet.

**Version 3** folds in two independent reviews and the owner's decisions on them (§11):
- one review compared the design with the state of the art;
- the other tried to break it against the code.

Both agree the approach is right: one content-keyed, incremental computation graph that
explains itself, built in this codebase. Version 2 still had errors that would have failed in
implementation; §11 lists each one and what changed.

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
- **The two workflow phases stay** (decision §0). Each runs its slice of the graph.

**Builds on** `docs/INDICATOR_MODULARITY_REVIEW_2026-11-02.md`, whose declaration work has
landed. Its "would not do" list holds: no plugin system, no YAML indicators, no class
hierarchy of indicator types, no renaming of legacy-locked slugs.

**Method.** Superpowers.
- **Mapped first.** Five read-only reviews mapped the current pipeline: authoring;
  execution; identity and tracking; tests and dependencies; data products and the asset
  graph. Measurements: radon complexity, pylint duplicate-code, git churn.
- **Reviewed twice.** The design was then reviewed independently, once against the state of
  the art and once adversarially against the code. Claims re-checked by hand are marked ✔.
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
- **The target is the build-system model (Bazel/Buck2, Shake, Salsa) applied to data.**
  - **Two ids per node.** Every node of one computation graph has an input **key** (what
    produced it) and an output **digest** (what it contains): the action-cache and
    content-store split.
  - **A plan before running.** The plan walks back from what was asked for and marks every
    node `reuse`, `compute: <reason>` or `check after upstream`.
  - **Stop when values stop changing.** Early cutoff, plus backdating at the level of the
    selection a node actually reads.
  - **Vocabulary from Dagster, not its runtime:** asset, materialization, data version,
    stale cause, check.
- **Identity covers everything that can move a value, and nothing else:**
  - the code the node's entry reaches;
  - libraries (transitively), the Python version, the database engine and spatial library
    versions, and bundled data files;
  - the methodology rules read (found statically);
  - inputs and parameters.

  It is proven by committed reference values for every indicator in every methodology, and
  by a same-database soundness gate.
- **Numbers.**
  - `v1` and new code move to exactly-rounded sums, once.
  - Legacy region sums get a stable order, once, with sign-off: the move is in the last
    digits only, which already vary between projects today.
  - Every other legacy value stays bit-identical.
- **Production concerns built in:**
  - checks and contracts on every data product;
  - a run manifest;
  - a compatibility section per stage: read-compatibility, pre-warm, version N against N−1,
    and feature flags for risky stages;
  - a reproducibility package researchers can cite.
- **Delivery.** Sixteen staged PRs, safety net first. After S12, adding an indicator takes
  at most three edits, checked when the registry loads.

---

## 0. Decisions taken

| Decision | Choice |
|---|---|
| Approach | **Rationalize** the current engine: start from what it must do; each part kept on merit, redesigned, merged or removed. No second engine, no external orchestration framework (§4.12). |
| May results move? | **Legacy bit-identical, with one exception:** legacy region sums are ordered by a stable record id, once, with sign-off (S9). **`v1` and new code** move once, to exactly-rounded sums (S9). |
| Delivery | **Staged PRs**, each green, shippable and reversible on its own (§7). |
| Recompute cost | **Identity early (S3).** Recompute hours are measured, and a pre-warm command ships with every stage that recomputes. |
| Tracking | **Logs, metrics, reasons; no new services:** no OpenTelemetry collector, no lineage server. |
| Scenarios | **Removed from the engine.** The scenario data model and library stay. A future scenario feature uses overlay versions through the same keys and queries. |
| Intermediates | **Kept as Parquet in the existing artifact cache,** with leases and garbage collection, and reused across runs. |
| Computation graph | **One graph from raw sources to the report.** Two ids per node, and every indicator's chain visible. Everything is fetched, prepared, built and computed once. Preparation is demand-driven, and project-independent prepared products are shared across projects. |
| Phases (version 3) | **Keep both workflow phases.** The graph decides demand and order, and each phase runs its slice in its own subprocess. A phase's freshness is read from the plan: one answer to "is this current?". ADR 0021 records this and amends ADRs 0003 and 0016. |
| Provenance (version 3) | **A reproducibility package (Workflow / Provenance Run RO-Crate) per published generation** replaces per-task lineage events that nothing would read. |
| Coverage (version 3) | **Small bundled fixtures** (clipped imagery, a custom-area layer, a heat-enabled variant), and a test that requires reference values for every indicator or a written reason for its exclusion. |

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
  or one rule recomputes all 202 indicators in every project.
- **Too narrow:**
  - The DuckDB spatial extension (with its own GEOS, PROJ and EPSG) is recorded but never
    hashed (`_code_identity.py:263-295`).
  - PostGIS is neither recorded nor hashed, although pushdown runs spatial SQL.
  - The Python version is not hashed. CI and production run 3.12; local environments may
    run 3.13.
  - The grid-cell post-filter reads policy and grid-cell attributes outside
    `ctx.methodology` (`worker.py:448-460`, `_analysed_cells.py`).
  - Routing preparation is keyed on the policy version while it reads a separate rule
    (`accessibility.py:311-356`).
- **Silent.** Only the hash is stored, and retention prunes the previous set.

**F2. Expensive structures are invisible to the scheduler.**
- The routing graph, routing preparation, nearest-destination fields, intersections, the
  density pass and grid origins are built inside kernels.
- They are cached by `id(...)` keys, in a 32-entry first-in-first-out cache that the phase
  clears (`accessibility.py:290-1481`, `grid_accessibility.py:329`).
- Their time is booked to whichever indicator waited: on London at 8 workers that was 865 s.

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
  the outputs. Only the impact preview reads it, and the UI shows that as one line of
  counts.
- **No way to see an indicator's chain:** no API, CLI or UI shows it.
- **Data products have no content identity** ✔. What loaders report as their output
  identity is one of:
  - the random generation UUID of each written scope;
  - an md5 over row ids and the ingestion run (`storage/duckdb/feature.py:559-579`);
  - nothing at all, for loaders that also write files: the OSM PBF and GeoParquet
    (`loaders/runner.py:155-174`).

  All of these are project-local.
- **Input versions are per feature type.** Every destination lives in `poi`, so one new
  pharmacy invalidates every nearest-destination field.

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
  - `Orchestrator` is 1,527 lines with 33 constructor arguments, and is built in two
    places;
  - `_dispatch` is 402 lines (complexity 44);
  - `run_indicator` is 315 lines (complexity 24).

**F8. Rows where columns belong, and locks that are easy to misread.**
- **Rows, not columns.** All nine grid access indicators are written row by row; one null
  sends any batch down the row path; geometry travels as hex WKB.
- **A safety lock, not a throughput lock.** The process-wide DuckDB lock exists because the
  spatial extension's process-global GEOS, GDAL and PROJ state crashes when two connections
  run spatial SQL at once (`storage/duckdb/transactions.py:26-44`) ✔.
- **Thread-dependent tiles.** Tile aggregates use unordered `sum` and `avg`
  (`storage/duckdb/tile.py:63-68, 355`) ✔, so their last bits depend on DuckDB's thread
  count.

**F9. Summation is not one rule.** ✔
- Sums are done four ways.
- Region values differ between two fresh projects with identical inputs, by up to 3.4e-15
  relative (about 15 ulps), for 11–16 values per methodology. The cause is
  `ORDER BY child_id`, which follows per-project ids.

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
  default.
- **One edition.** Postgres has no reference run.

---

## 2. What the engine must do

1. **Declare** an indicator once: inputs, grain, parameters, the methodology rules it reads,
   its kernel, its copy.
2. **Decide before running** what to compute and why. Recompute exactly what changed, and
   stop as soon as values stop changing (early cutoff and backdating).
3. **Read inputs** as columns, with aggregation pushed into the database.
4. **Compute** in dependency order, within one CPU and memory budget, cancellable and
   resumable.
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
    contains. The same data product is recognised wherever it is needed.
12. **Do every piece of work once:**
    - download each source once, prepare each product once, build each structure once,
      compute each result once;
    - reuse them across indicators and runs, and across projects where the product does
      not depend on the project;
    - prepare only what the requested outputs need.
13. **Be reproducible outside the app.** A published result can be exported with everything
    needed to cite and re-derive it.

---

## 3. Verdicts: every current part against §2

| Current part | Verdict | Target |
|---|---|---|
| Indicator specs, family tables, `register_from_table` | **Keep, trimmed** | Dead surfaces removed; methodology reads found statically; checked at load. |
| Reuse key + row fingerprint + audit fingerprint | **Merge into one key** | One input-addressed key per node, complete (§4.2). The row and audit fingerprints are deleted once scenarios leave the engine. |
| Values digest | **Keep, generalized** | Becomes the output **digest** of every node: results now, data products in S8, structures where persisted. |
| Planner, task DAG, scheduler, loader DAG, asset graph | **Merge into one graph** | `ghsci.graph` derives every edge once and the others become views of it. A test proves it reproduces today's edges exactly (S4). |
| Phase freshness beside node keys | **Merge the authority** | A phase is current exactly when every node it is asked for is marked `reuse`. Freshness, the impact preview and the executor read one plan (ADR 0021). |
| Shared artifacts cached by `id()` | **Redesign as structure nodes** | Keyed, scheduled before their consumers, budgeted, recorded, and backdated on the selection they read (§4.4). |
| Ephemeral intermediates with thunks | **Redesign** | Parquet in the existing artifact cache, with leases and garbage collection. A node counts as reused only when its key is stored *and* its blob is present (§4.7). |
| Scenario paths in the engine | **Remove** | Gone from the planner, resolver, key, stores and the Python arithmetic. The scenario data model and library stay. Layer routes refuse a `scenario_id` until a scenario feature exists. |
| `InputResolver` and five `isinstance` switches | **Redesign** | One `InputKind` per input model, compiling to one read query that the edition's dialect runs, returning Arrow (§4.5). |
| Python aggregation copies; the persisted vs ephemeral rollup paths | **One path** | SQL returns per-parent values or lists, and `reduce.py` reduces over Arrow, for both editions and both storage modes (§4.6). |
| `run_indicator`; row and batch write paths | **Redesign** | Node steps: read → compute → check → write → record. `ResultBatch` is the only output. |
| `Orchestrator` built twice; in-process path | **Split, one entry** | `run_phase(job)` is the only entry, in production and in tests. It ships under a new phase version, and the old one is kept while workflows reference it (ADR 0003 D11). |
| Three single-flight caches | **Merge** | One input cache per run, structure nodes, and the artifact cache. |
| Two result repositories | **Merge the core** | `ResultStoreCore` plus dialects. Completion is status-guarded. Postgres uses binary `COPY` where row-level security allows it, and `unnest` where it does not. |
| Methodology policy | **Keep, trimmed** | `legacy_v4_16 = replace(legacy_v0, …)`, typed access, and a new `reduction` rule. |
| Process-wide DuckDB lock | **Keep** | It prevents native crashes. A read that never touches the spatial extension might be freed from it, but only after a stress test, and only if a measurement shows it matters. |
| Run-level lineage; nothing per task | **Redesign** | A task record, a run manifest, and a reproducibility package per published generation (§4.9). |
| Syntax-tree code identity; numba kernels; atomic publish; subprocess worker; two editions | **Keep, on merit** | Each meets §2. |

---

## 4. The target engine

### 4.1 Shape

```
Graph = source ─► loader ─► data product ─► structure ─► indicator ─► tiles / report
        every node: key (what produced it) + digest (what it contains) + checks

Plan  = the graph walked back from the requested outputs; each node marked
        reuse | compute: <reason> | check after upstream
        phase "data_preparation" runs the loader slice; "indicator_computation" the rest

Executor (one CPU and memory budget; cancel; resume by re-planning: finished nodes are reuse)
   node = read ─► compute ─► check ─► write ─► record
          │                    │        │        │
   InputKind.query        contracts  ResultBatch  TaskRecord ─► log, run manifest
   ─► dialect ─► Arrow                (Arrow)
Store = ResultStoreCore + dialects; artifact cache (Parquet) for intermediates and
        persistent structures; atomic generation publish
Export = reproducibility package per published generation (RO-Crate)
```

### 4.2 Identity: a key and a digest per node

**The key: what produced the node.** It hashes these terms:

- **Code.** The import closure reached from the node's executor entry: kernel, input kinds
  and value path.
  - Every module is included by default, minus an explicit list of modules that never
    affect values, each with a reason and a test: `observability`, `performance`, `api`,
    editorial copy, catalog projections, `settings/deployment`, `settings/reporting`, and
    storage bookkeeping (completion, retention, reconcile), which moves into modules of its
    own.
  - Log calls stay code in the modules that remain in the key. Value-path code leaves
    `worker.py`, and the success measure counts only log edits outside the value path.
- **Libraries.**
  - Collected transitively from distribution metadata, not only from direct imports.
  - The Python version.
  - The edition's database engine and spatial versions, read once per phase: DuckDB with
    its spatial extension, GEOS, PROJ and EPSG; or PostgreSQL with PostGIS, GEOS and PROJ.
  - GEOS and PROJ of shapely and pyproj.
- **Methodology rules.** Found **statically**: every policy attribute read anywhere in the
  closure, an over-approximation, so a rule cannot be missed.
  - At run time, reads are recorded and compared: a read outside the key fails in CI, and a
    declared rule that is never read is reported.
  - Reads outside `ctx.methodology`, such as the grid-cell post-filter, become declared
    inputs.
- **Data files.** `scientific_resources` and bundled data (the taxonomy YAML, the 25-city
  benchmark) are source nodes, hashed by content.
- **Inputs.** Each upstream node's version:
  - a data product: its version, and its digest from S8;
  - an upstream result: its values digest;
  - a structure: its key;
  - a source: its content checksum. GTFS is keyed by content. Imagery uses STAC item ids,
    plus `file:checksum` or the ETag, plus the processing baseline, rather than every byte.
- **Selection backdating.** When an input's coarse version moves (a new POI), the input kind
  digests its actual selection in SQL (pharmacies only). If that digest is unchanged, the
  node is backdated and reused, as Salsa does.
- **Parameters**, and **`IDENTITY_SCHEMA`**: one integer replacing three scattered switches.

**The digest: what the node contains.**
- **Results** keep the values digest.
- **Data products** gain one in S8, computed from the Arrow batches before they are written:
  rows ordered by logical key (`source_record_ref`, `cell_key`), geometry as canonical WKB,
  row ids and run ids excluded.
  - Its cost is measured at London scale first.
  - Until then, products are identified by their version stamp, and the documents and API
    call it that: a "version", never a "content id".
- **File products** use the member checksums the artifact catalog already records.

**Stored and explained.**
- Terms are stored before hashing. Diffing them against the previous set gives
  `recompute_reason`, for example:
  - `code: builtins/access_scores.py`
  - `library: numba 0.68.1→0.69.0`
  - `input: poi[pharmacy] selection`
  - `methodology: population_density_integer`
  - `engine: postgis 3.5→3.6`
- A node that failed a blocking check is never reused (§4.8).
- **Proven sound** by the same-database gate (§5).

### 4.3 The computation graph and the plan

**Node kinds**, all derived from declarations, never written twice:

| Kind | Example | Key | Digest | Edges from |
|---|---|---|---|---|
| Source | OSM extract, population raster, GTFS feed, imagery search, bundled YAML | locator + pin | content checksum | project config, pins |
| Loader | `osm`, `network`, `poi`, `sample_points`, `raster_grid`, `gtfs`, the benchmark (now a loader) | §4.2 | — | `upstream_loaders`, sources |
| Data product | feature type `network`, `poi`, `sample_point`; observation `grid_cell.population` | the producing loader's key + scope | version stamp; content digest from S8 | `produces_*` |
| Check | CRS, validity, counts, conservation, calendar | its target's key | pass / warn / fail | check declarations (§4.8) |
| Structure | routing graph, nearest-destination field per destination, density pass, intersections, grid origins | §4.2 | when persisted | structure declarations (§4.4) |
| Indicator | `sp_distance_pt_osm_any_m` … `pop_pct_access_500m_pt_any_score` | §4.2 | values digest | IDL inputs |
| Output | map tiles, the PDF report | values digests + template, Typst and tippecanoe versions | file checksums | layer declarations, `REPORT_SLUGS` |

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

**Uses of the graph:**

1. **Demand.** The plan walks back from the requested outputs: enabled indicators, map
   layers, the report.
   - Map-layer and report reads are declared as demands, and an inventory test checks that
     every such read is declared.
   - A requested output that cannot be fed becomes an incident, not a silent drop.
2. **Order.** Within a phase, a node waits only for the nodes it reads.
3. **Freshness.** A phase is current exactly when every node it is asked for is `reuse`.
   One plan answers the freshness view, the impact preview and the executor.
4. **Resume.** Resuming re-plans, so every finished node is `reuse`. Stored task rows remain
   the record of what ran, not a second mechanism.
5. **Explanation.** `GET /api/v1/projects/{id}/graph?target=<slug>` returns the chain with
   kind, key, digest, status, checks and reason. The indicator page draws it (S4b).
6. **Run manifest.** Each run stores its plan (nodes, keys, marks, reasons) and its
   outcomes, so any past run can be explained and diffed, even after retention has pruned
   its result sets.

**Declarations are verified in both directions.** A loader's written scopes must equal its
`produces_*` set (an empty product is allowed). This catches undeclared writes, the direction
that starves consumers. `osm` declares its file products.

**ADR 0021, written in S4, records:**
- the two phases are kept, each running its slice of one graph;
- ids decide reuse, and the graph decides demand and order;
- phase freshness is a projection of the plan;
- resume re-plans;
- the import contract lets the scheduler use `ghsci.graph`, while `ghsci.assets` stays an
  API-layer view.

It amends ADR 0003 (D5's persisted edges remain the record; D11's phase versions govern the
executor change) and ADR 0016.

### 4.4 Structure nodes

- **Each structure is a declared node.** Routing preparation, nearest-destination fields,
  intersections, the density pass and grid origins each have a key (§4.2), a memory
  estimate and their own task record.
- **Budgeted.** The budget is derived from the worker's memory limit
  (`worker_memory_limit_bytes`). The store drains a structure's remaining consumers before
  evicting it, so "at most once per run" holds.
- **Backdated.** Selection backdating (§4.2) keeps a new POI from rebuilding every
  destination's field.
- **Persistence across runs** is decided on S6's measurements. The candidates,
  nearest-destination fields and the density pass, would be kept as Parquet in the artifact
  cache.

### 4.5 Reading inputs

```python
class InputKind(Protocol[I]):
    model: type[I]
    def feasible(self, inp: I, plan: PlanState) -> Feasibility: ...
    def version(self, inp: I, plan: PlanState) -> str: ...           # key term
    def selection_digest(self, inp: I, ctx: ReadContext) -> str: ...  # backdating
    def query(self, inp: I, ctx: ReadContext) -> ReadQuery: ...      # one query
```

- **One query per input.** Each dialect renders a `ReadQuery` to SQL and returns Arrow, with
  geometry as binary WKB, decoded once per run.
- **Kernels never get a database handle.** Builtins receive Arrow inputs, and an import
  contract enforces it.
- **The DuckDB lock stays.** A non-spatial read might be freed from it later, but only after
  a stress test and a measurement that it matters. Turin's 85.7 s at 1 worker against
  83.9 s at 8 says it does not today.

### 4.6 Computing and writing

- **Node steps:** read → compute → check → write → record, each about 60 lines or fewer.
- **One output type.** `ResultBatch` is an Arrow record batch with nulls as validity bits.
  Lineage is a batch constant plus optional per-row columns, and the stored `lineage_json`
  text is produced exactly as today.
- **One reduction path,** `indicators/reduce.py`, with the methodology rule `reduction`:
  - **`ordered`** (legacy): products in today's order. From S9, sums are ordered by
    `source_record_ref` (the signed-off one-time move), and comparisons are exact after it.
  - **`exact`** (`v1` and new indicators): products as `(value × weight) × multiplier`, and
    sums by `math.fsum`. It is measured at London scale (1.6M points) before it is adopted.
  - One path serves both editions and both storage modes, so the persisted and ephemeral
    rollups stop diverging.
- **`ComputeBudget`.**
  - Divides CPUs among workers, numba threads and DuckDB threads.
  - Counts CPUs with `os.sched_getaffinity`, falling back to `os.cpu_count()` on macOS.
  - Tile aggregates become order-stable (`SUM(… ORDER BY …)`) *before* any thread count
    changes, so map values never depend on threads.

### 4.7 Storing

- **One store core.** `ResultStoreCore` plus `DuckDBDialect` and `PostgresDialect`.
- **Guarded transitions.** Completion requires `status = 'running'`, and the orphan
  reconcile merges lineage instead of replacing it.
- **Postgres writes.**
  - Binary `COPY` where row-level security allows it.
  - `unnest` under the restricted runtime role (ADR 0018), which refuses `COPY FROM`.
  - `ANALYZE` once per phase, through the privileged function ADR 0018 provides.
- **Intermediates and persistent structures** go into the existing artifact cache
  (`loaders/_artifact_cache.py:222`, `get_or_build_cached`; `docs/architecture/CACHING.md`),
  which already has a catalog, staging, leases, checksums and garbage collection.
  - Stored as Parquet with zstd, which DuckDB queries in place.
  - The garbage-collection roots are the published generations of every project, as in Nix.
  - Deletion is by pressure and reference, never because a product stopped being requested.
- **Product digests** (§4.2) land here, after a London-scale measurement.

### 4.8 Checks and contracts (new)

- **A check** is a declared assertion on a data product or result, with a severity:
  - `block` stops downstream nodes;
  - `warn` is recorded.
- **First checks:**
  - CRS and geometry validity;
  - schema and attribute types;
  - row-count bounds, with an explicit policy for empty products;
  - population conservation (the audit exists, ADR 0009);
  - network connectivity;
  - GTFS calendar validity and expiry;
  - plausible POI counts;
  - for results, value range and type (today's validation, generalized).
- **Where results go:** into the task record and the run manifest, and drawn in the graph
  view. A node that failed a blocking check is never reused.
- **Why.** In city comparisons, bad inputs are the most common real failure. This makes them
  visible where they enter.

### 4.9 Tracking and provenance

- **Log context per thread, without connection state.** The submitting thread captures only
  the log-context dictionary, and the pool thread rebinds it. No other context variable
  crosses the thread boundary, as ADR 0018 requires. `task_id` and the node are bound.
- **One `TaskRecord` per node,** holding:
  - kind, outcome, duration and step phases;
  - rows written;
  - plan mark and `recompute_reason`;
  - check results;
  - execution class;
  - memory, for structures.

  It goes to the JSON log, to `task_run_performance` and to the run manifest.
- **Reproducibility package (S11).** For each published generation, a Workflow / Provenance
  Run RO-Crate containing:
  - sources, with checksums, DOIs and OSM replication time;
  - software, Python and engine versions;
  - methodology and settings;
  - each node's key terms, separating what was planned from what ran.

  It can be downloaded from the results page and cited. Run-level OpenLineage stays as it is;
  per-task events are not added.

### 4.10 Authoring after the rationalization

- **An explicit registry.** `build_builtin_registry()` builds it, and `Registry.validate()`
  runs at load, checking:
  - every target exists;
  - grains come from one enum;
  - a grouped input is finer than its result grain;
  - parameter models forbid extra fields;
  - every input kind is implemented;
  - no indicator depends on itself.
- **Less boilerplate.** One `FamilyRow` with spec defaults, and shared input constants.
- **Fewer special cases.** `pt_any` becomes a `Combined` destination, and rollup metadata is
  derived from the base spec.
- **Copy outside identity,** validated both ways at load.
- **Adding an indicator** is a row or an `@indicator`, its copy, and optionally a
  translation. Snapshots regenerate with one command.

### 4.11 Delivered behaviour, by level

| Level | Unit | Identity | Kept in | Shared across | Today |
|---|---|---|---|---|---|
| Download | source | content checksum (GTFS by content; imagery by STAC item) | shared fetch cache | projects, runs | mostly; GTFS by URL |
| Preparation | data product | loader key; content digest from S8 | project DB; Tier-1 artifact cache when project-free (S14) | runs; projects when project-free | network and population only |
| Check | contract result | target key | run manifest | — | none |
| Structure | structure node | key; digest when persisted | memory; artifact cache when persistent | indicators, grains; runs when persistent | one run, invisible |
| Result | indicator | key; values digest | result store; intermediates in the artifact cache | runs | over-invalidated, unexplained |
| Output | tiles, report | key over values digests and tool versions | as today | runs | no key |

### 4.12 Frameworks, standards, vocabulary

| Option | Verdict | Why |
|---|---|---|
| Dagster as runtime | **Reject; borrow vocabulary** | Graphs differ per project; code versions are declared by hand; the step-per-subprocess model clashes with one DuckDB writer and the native-state lock; it adds a daemon, instance storage and a second UI (ADR 0007). Asset, materialization, data version, stale cause and check are adopted as terms. |
| Hamilton, Kedro, Snakemake, Nextflow | **Reject** | Function- or file-oriented; none owns pushdown reads, the two editions or bit-identical numerics. |
| Bazel / Buck2, Shake, Salsa, SQLMesh | **Borrow the model** | Key and digest per node (action cache and content store), early cutoff and backdating, a plan made before running. |
| Nix | **Borrow garbage-collection roots** | Universal content addressing is costly (Nix's own experience); keys plus digests is the chosen balance. |
| OpenLineage per task | **No** | Nothing would read it; run-level events stay. |
| RO-Crate (Workflow / Provenance Run) | **Adopt (S11)** | The research standard for reproducible runs. |
| STAC `file:checksum` | **Adopt for imagery sources** | Identity without hashing every byte of windowed reads. |
| Parquet (GeoParquet 1.1) for the cache | **Adopt** | DuckDB queries it in place, and researchers can export it. Arrow IPC only if a measurement demands it. |
| pyarrow end to end; psycopg 3 binary `COPY` | **Adopt** (already dependencies) | Binary `COPY` where row-level security allows it. |
| syrupy | **Adopt** (test-only) | Snapshot updates with one flag. |
| H3, lakeFS, Iceberg, DVC, OpenTelemetry, Polars in numerics | **Do not** | g1 and the block pyramid already partition; atomic generations already snapshot; §0 rules out a collector; parallel sums break exactness. |

---

## 5. Safety net (comes first)

- **Reference values for every indicator, in every methodology.**
  - The Las Palmas project, plus small bundled fixtures (S0b): clipped imagery tiles, a
    custom-area layer, and a heat-enabled variant.
  - A coverage test requires every registered slug to have reference values, or to sit on an
    exclusion list with a reason.
  - Runs use the production default for intermediates. A nightly test asserts that the
    persisted-intermediates mode gives the same values.
  - Per slug, the values store a digest over rows sorted by `source_record_ref`, the row
    count, and samples. Small (region) slugs keep their exact values.
  - Until S9, region figures compare within 32 ulps (the measured spread is about 15). From
    S9 on, they compare exactly.
  - Values are read through a stable export interface, not internal tables, so S8's storage
    change does not break the oracle.
  - **When they run:**
    - every methodology, on every value-path PR, as one shared run per methodology reused by
      every reference-based check;
    - Postgres nightly;
    - production promotion waits for the value-path reference job.
- **The same-database soundness gate** (from S3):
  1. Run the base commit.
  2. Upgrade to the head on the *same* database, and let the plan reuse.
  3. Force a recompute of every slug.
  4. Fail any slug that was reused but whose recompute differs.
  - Lock-file PRs run base and head in their own environments.
  - S3 itself is mutation-tested: perturb every module the new closure drops, and either the
    key must move or the values must not.
  - "Value-path PR" is decided by path rules, independent of the closure under test.
- **Generated catalog snapshots** replace hand-pinned counts.
- **Catalog-wide invariants on synthetic data:**
  - running twice gives the same bits;
  - 1 worker equals N workers;
  - values stay within their range and type;
  - plan marks equal what ran.
- **Deterministic budgets** per execution class: statements, rows materialised, structures
  built.
- **Recompute cost** measured in hours per project size (Las Palmas, Turin, London-scale), so
  every stage that recomputes states its cost.
- **A test kit,** and local registries instead of the global one.

---

## 6. Invariants kept, and their proof

| Invariant | Proof |
|---|---|
| Legacy values bit-identical, except legacy region sums once in S9 | Reference values for both legacy methodologies on every value-path PR; the rule-by-rule legacy oracles |
| `v1` moves only in S9, last bits | Reference values exact before and after; S9's regeneration reviewed |
| No stale reuse | Same-database soundness gate; static methodology reads; generation-bump contract test |
| Routing renumbering moves nothing | `tests/e2e/test_reference_project_layout_parity.py` |
| Atomic publish, upstream binding, resume, cancel | `tests/integration/test_orchestrator.py`; e2e suites, run against `run_phase` |
| Editions agree | `tests/contract/`; the nightly Postgres reference run |
| Kernels bit-exact against scipy | Hypothesis oracles (`test_leg_cap_kernel.py`, `test_reached_cell_means.py`) |
| Map values independent of thread count | Order-stable tile aggregates, tested at 1 and 8 DuckDB threads |

---

## 7. Delivery: sixteen stages

**Every stage:**
- is test-first;
- passes the full CI, with the soundness gate from S3 on;
- reports Las Palmas and Turin numbers before and after;
- has a **compatibility section** in its detailed plan, covering:
  - read-compatibility with the previous release's stored data, for one release;
  - a version N against N−1 test on the same database;
  - the recompute it causes, in hours, with the pre-warm command;
  - its feature flag, where the stage is risky.

Recompute is lazy: a project pays on its next run, not on deploy.

| Stage | Content | Recomputes | Compatibility / flag |
|---|---|---|---|
| **S0a** Reference values, validated registry | §5 reference values (Las Palmas, all methodologies, production config); `Registry.validate()`; `build_builtin_registry()` | none | — |
| **S0b** Coverage and gates | Bundled fixtures, coverage test, export interface, same-database gate harness, Postgres nightly reference, one shared reference run, snapshots, invariants, budgets, recompute-cost measurement | none | — |
| **S1** Defects | Completion guard; lineage merge on reconcile; log context without connection state | all, under today's identity | pre-warm |
| **S2** Scenarios out of the engine | Engine paths removed; layer routes refuse `scenario_id`; library and data model kept | all | old result sets stay readable |
| **S3** Identity | §4.2 key terms complete and narrowed; static rule reads; undeclared reads made inputs; stored terms and `recompute_reason`; row and audit fingerprints deleted; `IDENTITY_SCHEMA`; pre-warm command; soundness gate on | **all, once**; then only what changes touch | one release of reading the old key form |
| **S4** Graph as a projection | `ghsci.graph` with all node kinds, tested to reproduce today's planner, task DAG and loader edges exactly; source ids (GTFS by content, imagery by STAC item); `produces_*` verified both ways; requested-but-infeasible incidents; explain endpoint; run manifest; ADR 0021; phase freshness as a plan projection | none in values | — |
| **S4b** Graph view | The indicator page draws its chain | none | — |
| **S5** Executor | `run_phase`, `Orchestrator` split, node steps, `TaskRecord`, resume by re-planning | engine closures | **new phase version (ADR 0003 D11)**; the old one kept while referenced |
| **S6** Structures and budget | Structure nodes, selection backdating, `ComputeBudget`, and order-stable tile aggregates first | accessibility closures | flag on persistence |
| **S7** Reading | `InputKind` modules, dialect queries, Arrow and binary WKB; `InputResolver` removed; no database handles in kernels | engine closures | — |
| **S8** Writing and storing | `ResultBatch` only; intermediates in the artifact cache (Parquet, GC roots); `ResultStoreCore`; Postgres `COPY` where allowed; product digests after measurement | affected closures | reuse requires the blob to be present; old rowless sets recompute once |
| **S9** Reduction | `reduction` rule; `v1` exact; legacy ordered by `source_record_ref`, then exact comparison | `v1`, and legacy region figures | **signed-off one-time last-bit move**; CHANGELOG |
| **S10** Checks | §4.8 contracts with severities; blocked nodes never reused | none in values | warn-only for one release, then block |
| **S11** Reproducibility package | RO-Crate per published generation, downloadable | none | — |
| **S12** Authoring | `FamilyRow`, shared inputs, `pt_any`, derived metadata, typed methodology, dead surfaces removed, generated docs | affected closures | — |
| **S13** Demand-driven preparation | Loaders scheduled on graph edges (closed PR #423 revisited); only requested loaders run; layer and report demands declared; no deletion on toggle | changed loaders | **flag, with a dry-run report first** |
| **S14** Shared prepared products | Tier-1 artifact cache for project-free keys: OSM clip and parse, NDVI and heat composites, GTFS stats | none in values | **flag**; cache budget measured |

---

## 8. Success measures

| Measure | Today | Target |
|---|---|---|
| Identity mechanisms per result | 3 + values digest | key + digest |
| Inputs that can move a value but are not in the key | spatial extension, PostGIS, Python, out-of-context reads | none (gate and static reads) |
| Indicators recomputed by a log edit outside the value path / by a loader-only library bump | 202 / 202 | 0 / 0 |
| Indicators recomputed by one methodology rule | 202 | only those whose closure reads it |
| Nearest-destination fields rebuilt when one POI category changes | all | the changed category only |
| Recomputes with a recorded reason | 0% | 100% |
| Indicators with committed reference values | ~70 of 202 | all, or excluded with a reason |
| Places that derive edges / switch on input kind | 5 / 5 | 1 / 1 |
| An indicator's full chain visible | no | API (S4), UI (S4b) |
| Data products checked against a contract | 0 | all (S10) |
| Shared structures visible and budgeted | 0 of 6 kinds | all |
| Intermediates recomputed for a consumer | every forced use | never |
| Rollup arithmetic paths | 3 | 1 per reduction rule |
| Ways to run a phase | 2 | 1 entry |
| Grid access results written row by row | 9 of 9 | 0 |
| Indicator log lines with run and task ids | 0% | 100% |
| Longest engine function | 402 lines | ≤ 150 (node steps ≤ 60) |
| Region figures identical across fresh projects | no | yes, all methodologies (S9) |
| Map tile values independent of thread count | no | yes |
| Files edited to add a routed destination | 5 + snapshots + counts | 2 + one regeneration |
| Projects re-preparing a shared OSM parse or composite for the same extract and area | all | none (S14) |
| Engine code in the files named in §1 | 4,818 / 3,504 lines | at least a third less (an indicator, not a goal) |

---

## 9. Risks

| Risk | Mitigation |
|---|---|
| A key misses an input (stale reuse) | Same-database soundness gate; mutation test of S3's dropped modules; static over-approximation of rules; engine, Python and transitive library terms; generation-bump contract test |
| A stage's recompute surprises users | Hours measured per project size (S0b); pre-warm command; a notice in the UI's update preview; lazy recompute |
| Rollback across a stage | Read-compatibility for one release; N against N−1 test; phase versions kept while referenced (ADR 0003 D11) |
| Demand-driven planning starves an output | `produces_*` verified both ways; layer and report reads inventoried; requested-but-infeasible incidents; S13 behind a flag with a dry run |
| Structure memory | Estimates; budget from the worker memory limit; consumer-aware eviction; S6 measured on London-scale networks |
| Cache growth and unsafe garbage collection | The existing artifact cache's leases and catalog; published generations as roots; pressure-based deletion |
| Postgres row-level security refuses `COPY` | `unnest` kept for the restricted role |
| Values that depend on the thread count | Order-stable tile aggregates before any thread change |
| Snapshot diffs approved unread | No protected branches here (ADR 0013), so the regeneration prints per-slug changes into the PR, and S9's move is signed off explicitly |
| CI cost | One shared reference run per methodology serves every check; Postgres nightly |

---

## 10. Decisions taken

**At approval (2026-11-06):**
1. **Legacy region sums** are ordered by `source_record_ref` in S9: a signed-off one-time
   last-bit move, with exact comparison after it.
2. **Persisting structure nodes** is decided on S6's measurements.
3. **The Postgres default executor workers** stay at 1 until `ComputeBudget` is measured.
4. **One computation graph from raw sources to the report** is added, at the owner's request.

**After the two reviews (2026-11-06):**

5. **Phases:** both workflow phases are kept. The graph decides demand and order, and
   freshness is a projection of the plan (ADR 0021).
6. **Provenance:** a reproducibility package (RO-Crate) per published generation replaces
   per-task lineage events.
7. **Coverage:** small bundled fixtures, and a coverage test over every indicator.

The implementation plan is `docs/INDICATOR_ENGINE_PLAN_2026-11-06.md`.

---

## 11. Review record

Version 2 was reviewed independently twice: once against the state of the art (with web
sources), and once adversarially against the code. Their verified findings, and what
changed:

| Finding | Verified | Change in version 3 |
|---|---|---|
| The soundness gate compared two fresh projects, whose keys always differ (random ids), so it could never fire | ✔ | Same-database gate (§5) |
| "Content id" for data products: the code has only project-local version stamps, and nothing for file products | ✔ | Key + digest per node; product digests built in S8 after measurement; stamps called "versions" until then |
| One graph across phases conflicts with production's two phases, ADR 0003 (D5, D11) and ADR 0016 | ✔ | Phases kept; ADR 0021; freshness from the plan; resume by re-planning; executor under a new phase version |
| Concurrent DuckDB reads (the old S6) misread the lock, which prevents native crashes | ✔ | Lock kept (§4.5) |
| The key missed the spatial extension, PostGIS, Python, transitive libraries and out-of-context reads; a dynamic proxy under-approximates the rules read | ✔ | §4.2 terms; static over-approximation; reads made inputs |
| The reference tolerance (4 ulps) was below the measured spread (about 15) | ✔ | 32 ulps until S9, then exact |
| The legacy stable ordering contradicted "legacy never moves" | ✔ | Owner decision: signed-off one-time move (S9) |
| The reference covered about 70 of 202 indicators, pinned the non-default path, and ran two methodologies only nightly | ✔ | Fixtures, coverage test, production config, every methodology on value-path PRs, Postgres nightly, export interface |
| Copying the whole context into threads would carry the Postgres connection (ADR 0018) | ✔ | Capture and rebind only the log context (§4.9; S1) |
| Postgres binary `COPY` is refused under row-level security | ✔ | `unnest` kept for the restricted role |
| Tile aggregates depend on DuckDB's thread count | ✔ | Order-stable before `ComputeBudget` |
| No migration, rollback or pre-warm story | ✔ | Compatibility section per stage; pre-warm; N against N−1 tests; flags |
| Missing: checks and contracts, a run manifest; also input versions too coarse, outputs and imagery outside the graph, a new file cache duplicating the artifact cache, products retired on toggle | ✔ | §4.8; §4.3 manifest; selection backdating; output and source nodes; artifact cache; GC by roots |
| Per-task OpenLineage that nothing reads; a second resume mechanism; "content id everywhere" as a slogan | ✔ | RO-Crate instead; resume by re-planning; key + digest |
| "Nothing produces scenarios" was too strong | ✔ | §1 F4 names the library code and layer routes; S2 decides both |
| Numbers without a named file list; `os.sched_getaffinity` absent on macOS; CODEOWNERS unenforceable here | ✔ | Files named in §1; macOS fallback; per-slug diff in the PR |

Both reviews agreed on the core: build in-house, use Dagster's and Bazel's vocabulary, and do
not adopt a framework runtime.

---

## Appendix: evidence

- **Mapping reviews:** five read-only reviews of `125e050`:
  - authoring and registration;
  - planning and execution;
  - identity, caching, persistence and lineage;
  - tests, quality gates and dependencies;
  - data products and the asset graph.
- **Design reviews:** two, one against the state of the art and one adversarial against the
  code.
- **Measurements:**
  - radon and pylint `symilar`;
  - `git log` churn over 60 days (91 engine commits);
  - the reference-project comparisons of 2026-10-27, which measured F9.
