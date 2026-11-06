# Indicator engine rationalization (2026-11-06, version 4)

**Status:** proposed, for approval. Nothing here is implemented yet.

**Version 4 is a simplicity pass.** Version 3 folded in two independent reviews (§11.1).
Version 4 put one question to every mechanism: is this the simplest thing that meets §2, built
on a tool the field recognizes in 2026? Seven mechanisms failed and are replaced by simpler
ones (§11.2), and every tool choice was re-checked against its current release (§4.12). The
owner's decisions (§0, §10) are unchanged.

**The design in one paragraph.** Every piece of work is a node that declares what it reads:
a download, a loader, a shared structure, an indicator, a map layer. From those declarations
alone the engine derives the graph, the order, what is feasible, each node's identity and
its explanation. A node's **key** hashes its code, libraries and engines, its declared
methodology rules and parameters, and the **digests** of what it reads. A stored node with
the same key is reused. An input rebuilt with identical content moves nothing downstream.
This is the build-system model (Bazel's action cache and content store; Mokhov, Mitchell and
Peyton Jones, *Build systems à la carte*) applied to data. It is built as a few small modules
on tools the project already uses.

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
- **The two workflow phases stay** (§0). Each runs its slice of the graph.

**Builds on** `docs/INDICATOR_MODULARITY_REVIEW_2026-11-02.md`, whose declaration work has
landed. Its "would not do" list holds: no plugin system, no YAML indicators, no class
hierarchy of indicator types, no renaming of legacy-locked slugs.

**Method.** Superpowers.
- **Mapped first.** Five read-only reviews mapped the current pipeline: authoring;
  execution; identity and tracking; tests and dependencies; data products and the asset
  graph. Measurements: radon complexity, pylint duplicate-code, git churn.
- **Reviewed twice, then simplified.** Two independent reviews (state of the art;
  adversarial against the code), then the simplicity pass. Claims re-checked by hand are
  marked ✔.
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
- **One rule: every node declares what it reads.**
  - The graph, the order, feasibility, identity and the explanation are all derived from
    those declarations, once.
  - Declarations are enforced, not inferred. A node cannot read a methodology rule it did
    not declare, just as Bazel's sandbox enforces declared inputs.
- **A key and a digest per node.**
  - The key covers code, libraries, engines, declared rules, parameters and the digests of
    what the node reads.
  - The digest covers what the node contains.
  - Data products are digested per declared partition when they are written. So a new
    pharmacy rebuilds only pharmacy access, and a rebuild that writes the same rows moves
    nothing downstream (early cutoff).
  - Every recompute records its reason, from the stored key terms.
- **A plan before running** marks every requested node `reuse` or `compute: <reason>`.
  Each workflow phase runs its slice of the plan.
- **Simple, recognized building blocks:**
  - the existing repository ports, returning Arrow;
  - Parquet in the existing artifact cache;
  - stdlib `graphlib` and `concurrent.futures`, and numba kernels;
  - checks as aggregate assertions, the way dbt tests and SQLMesh audits work;
  - RO-Crate for reproducibility.

  No orchestration framework, no new service, no new query layer.
- **Numbers.**
  - `v1` and new code move once, to exactly-rounded sums.
  - Legacy region sums get a stable order once, with sign-off. The move is in the last digits
    only, which already vary between projects today.
  - Every other legacy value stays bit-identical.
- **Proven** by committed reference values for every indicator in every methodology, and by
  a same-database soundness gate.
- **Delivery.** Seventeen staged PRs, safety net first, each with a compatibility section.
  After S12, adding an indicator takes at most three edits, checked when the registry loads.

---

## 0. Decisions taken

| Decision | Choice |
|---|---|
| Approach | **Rationalize** the current engine: start from what it must do; each part kept on merit, redesigned, merged or removed. No second engine, no orchestration framework, no new query layer (§4.12). |
| May results move? | **Legacy bit-identical, with one exception:** legacy region sums are ordered by a stable record id, once, with sign-off (S9). **`v1` and new code** move once, to exactly-rounded sums (S9). |
| Delivery | **Staged PRs**, each green, shippable and reversible on its own (§7). |
| Recompute cost | **Identity early (S3), in one step.** Recompute hours are measured, and a pre-warm command ships with every stage that recomputes. |
| Tracking | **Logs, metrics, reasons; no new services:** no OpenTelemetry collector, no lineage server. |
| Scenarios | **Removed from the engine.** The scenario data model and library stay. A future scenario feature uses overlay versions through the same keys and reads. |
| Intermediates | **Kept as Parquet in the existing artifact cache,** with leases and garbage collection, and reused across runs. |
| Computation graph | **One graph from raw sources to the report.** A key and a digest per node, and every indicator's chain visible. Everything is fetched, prepared, built and computed once. Preparation is demand-driven, and project-independent prepared products are shared across projects. |
| Phases | **Keep both workflow phases.** The graph decides demand and order, and each phase runs its slice in its own subprocess. A phase's freshness is read from the plan: one answer to "is this current?". ADR 0021 records this and amends ADRs 0003 and 0016. |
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
   stop as soon as values stop changing (early cutoff).
3. **Read inputs** as columns, with aggregation pushed into the database.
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
| Indicator specs, family tables, `register_from_table` | **Keep, trimmed** | Dead surfaces removed; each spec declares the rules it reads (family defaults); checked at load. |
| Reuse key + row fingerprint + audit fingerprint | **Merge into one key** | One input-addressed key per node, complete and narrowed (§4.2). The row and audit fingerprints are deleted once scenarios leave the engine. |
| Values digest | **Keep, generalized** | The digest of every node: results as today; data products per declared partition (S3); structures where persisted. |
| Generation stamps and md5s as product "identity" | **Replace** | Partition digests, computed when the data is written (§4.2). |
| Planner, task DAG, scheduler, loader DAG, asset graph | **Merge into one graph** | `ghsci.graph` derives every edge once from the nodes' `reads`, and the others become views of it. A test proves it reproduces today's edges exactly (S4). |
| Phase freshness beside node keys | **Merge the authority** | A phase is current exactly when every node it is asked for is marked `reuse`. Freshness, the impact preview and the executor read one plan (ADR 0021). |
| Shared artifacts cached by `id()` | **Redesign as structure nodes** | Declared, keyed, built once by the scheduler, released when their last consumer finishes (§4.4). |
| Ephemeral intermediates with thunks | **Redesign** | Parquet in the existing artifact cache. A node counts as reused only when its key is stored *and* its blob is present (§4.7). |
| Scenario paths in the engine | **Remove** | Gone from the planner, resolver, key, stores and the Python arithmetic. The scenario data model and library stay. Layer routes refuse a `scenario_id` until a scenario feature exists. |
| `InputResolver` and five `isinstance` switches | **Redesign** | One `InputKind` per input model with two methods, `reads` and `read`. Reads go through the existing repository ports, which return Arrow (§4.5). |
| Python aggregation copies; the persisted vs ephemeral rollup paths | **One path** | The ports return per-parent values or lists, and `reduce.py` reduces over Arrow, for both editions and both storage modes (§4.6). |
| `run_indicator`; row and batch write paths | **Redesign** | Node steps: read → compute → check → write → record. `ResultBatch` is the only output. |
| `Orchestrator` built twice; in-process path | **Split, one entry** | `run_phase(job)` is the only entry, in production and in tests. It ships under a new phase version, and the old one is kept while workflows reference it (ADR 0003 D11). |
| Three single-flight caches | **Merge** | One read cache per run, structure nodes, and the artifact cache. |
| Two result repositories | **Merge the core** | `ResultStoreCore` plus edition adapters. Completion is status-guarded. Postgres keeps one write path, `unnest`, because the runtime role is under row-level security and Postgres refuses `COPY FROM` there. |
| Methodology policy | **Keep, trimmed** | `legacy_v4_16 = replace(legacy_v0, …)`, typed access, a view that enforces each node's declared rules, and a new `reduction` rule. |
| Process-wide DuckDB lock | **Keep** | It prevents native crashes. Narrowing it needs a stress test on DuckDB 2.0 and a measurement that it matters; Turin says it does not today. |
| Run-level lineage; nothing per task | **Redesign** | A task record per node, a run manifest per run, and an RO-Crate per published generation, built on request (§4.9). |
| Syntax-tree code identity; numba kernels; atomic publish; subprocess worker; two editions; repository ports | **Keep, on merit** | Each meets §2. |

---

## 4. The target engine

**Five rules the design follows.**
1. **Declare, derive, enforce.** A node declares what it reads. The edges, order,
   feasibility, key and explanation are derived from that declaration, and a read outside it
   fails.
2. **Input-addressed work, content-addressed data.** A key says what produced a node; a
   digest says what it contains.
3. **One mechanism per concern.** One graph, one key, one digest rule, one write path, one
   reduction path, one record per node.
4. **Existing seams and recognized tools first.** Repository ports, the artifact cache, the
   standard library, Arrow, Parquet. A new tool enters only where §4.12 shows it pays.
5. **Measure before optimizing.** No speculative fast paths. Each performance change states
   its numbers before and after.

### 4.1 Shape

```
Node     declares reads(); run() produces its output
         kinds: source · loader · data product · structure · indicator · output
Graph    {node: reads} — derived once (ghsci.graph), ordered by graphlib
Key      hash(code, libraries, engines, declared rules, parameters, digests of reads)
Digest   content of the output (per declared partition for data products)
Plan     walk back from the requested outputs; mark each node  reuse | compute: <reason>
         phase "data_preparation" runs the loader slice; "indicator_computation" the rest
Execute  thread pool within one CPU budget; cancel; resume = plan again
         node:  read ──► compute ──► check ──► write ──► record
                 │                     │         │          │
           ports → Arrow        assertions  ResultBatch  TaskRecord → log, run manifest
Store    edition adapters behind the ports; artifact cache (Parquet) for intermediates;
         atomic generation publish
Export   RO-Crate per published generation, built on request
```

### 4.2 Identity: a key and a digest per node

**The key: what produced the node.** It hashes these terms:

- **Code.** The import closure reached from the node's entry: its kernel or builder, its
  input kinds and the value path.
  - Every module is included by default, minus an explicit list of modules that never
    affect values, each with a reason and a test: `observability`, `performance`, `api`,
    editorial copy, catalog projections, `settings/deployment`, `settings/reporting`, and
    storage bookkeeping (completion, retention, reconcile), which moves into modules of its
    own.
  - Log calls stay code in the modules that remain in the key. Value-path code leaves
    `worker.py`, and the success measure counts only log edits outside the value path.
- **Libraries and engines.**
  - Libraries are collected transitively from distribution metadata, not only from direct
    imports, and the Python version is included.
  - The edition's engine, read once per phase: DuckDB with its spatial extension (GEOS,
    PROJ, EPSG); or PostgreSQL with `postgis_full_version()`.
  - The GEOS of shapely and the PROJ of pyproj.
- **Methodology rules: declared and enforced.**
  - Each node declares the rules it reads; families set a default.
  - `ctx.methodology`, and every policy object a node receives, is a view of exactly those
    rules. Reading any other raises `UndeclaredRuleError`, naming the node and the rule.
  - The error is deliberately not an `AttributeError`, so `getattr(policy, name, default)`
    cannot swallow it. Rules are read that way today, sometimes with a computed name
    (`accessibility.py:521`), which is why static analysis cannot find every read.
  - Declared names are checked against the policy's rule list (`methodology.py`) at load.
  - Today's reads outside `ctx.methodology` become declared rules or inputs: the grid-cell
    post-filter, and routing preparation's rule.
  - The reference values for every indicator in every methodology exercise the
    declarations in CI.
  - An undeclared read can no longer cause a stale result. At worst it is a loud failure of
    one node.
- **Data files.** `scientific_resources` and bundled data (the taxonomy YAML, the 25-city
  benchmark) are source nodes, hashed by content.
- **What it reads.** The digest of every node in `reads()`:
  - a data product partition: its partition digest;
  - an upstream result: its values digest (today's early cutoff, kept);
  - a structure: its key (structures are deterministic functions of their own reads);
  - a source: its content checksum. GTFS is keyed by content. Imagery uses STAC item ids,
    plus `file:checksum` or the ETag, plus the processing baseline, rather than every byte.
- **Parameters**, and one **schema version**: an integer that replaces three scattered
  switches.

**The digest: what the node contains.**
- **Results** keep the values digest.
- **Data products** are digested per **declared partition**, in the same transaction as the
  write, by the store:
  - Partitions are declared on the product. `poi` is partitioned by `category`, and most
    products are a single partition.
  - The digest is the row count plus the sum of 64-bit row hashes: order-independent, and
    one aggregate query per product. Its cost is measured at London scale in S0b.
  - It covers what consumers can see. For features, that is the feature id (which results
    refer to), the geometry, the attributes and the source record. For observations, it is
    the feature id and the value. Run ids and timestamps are excluded.
  - The store already keeps a feature's id when its content is unchanged
    (`storage/duckdb/feature.py:250-275`), so an identical rebuild digests the same. A
    rebuild that mints new ids moves the digest, and the results that point at the old ids
    recompute, as they must.
  - This one rule does what version 3 needed three mechanisms for:
    - a new pharmacy changes only `poi[pharmacy]`, so only pharmacy access recomputes;
    - a loader rerun that writes identical rows changes no digest, so nothing downstream
      recomputes.
- **File products** use the member checksums the artifact catalog already records.

**Stored and explained.**
- Terms are stored before hashing. Diffing them against the previous set gives
  `recompute_reason`, for example:
  - `code: builtins/access_scores.py`
  - `library: numba 0.68.1→0.69.0`
  - `input: poi[pharmacy]`
  - `methodology: population_density_integer`
  - `engine: postgis 3.5→3.6`
- **Reuse** requires three things: the same key, the stored output present, and no blocking
  check failed (§4.8).
- **Proven sound** by the same-database gate (§5).

### 4.3 The computation graph and the plan

**One node model.** The graph is plain data, with no graph library: a project has a few
thousand nodes.

```python
@dataclass(frozen=True)
class NodeId:
    kind: Literal["source", "loader", "product", "structure", "indicator", "output"]
    name: str        # "poi", "nearest_destination", "pct_access_500m_pt_any_score"
    part: str = ""   # partition or mode: "pharmacy", "walk"
```

Every node exposes `reads() -> tuple[NodeId, ...]`, computed from declarations that exist
today: IDL inputs, `upstream_loaders`, `produces_*`, layer declarations and `REPORT_SLUGS`.
`graphlib.TopologicalSorter` orders the graph.

| Kind | Example | Reads, from | Digest |
|---|---|---|---|
| Source | OSM extract, population raster, GTFS feed, imagery item, bundled YAML | — (locator + pin) | content checksum |
| Loader | `osm`, `network`, `poi`, `sample_points`, `raster_grid`, `gtfs`, the benchmark (now a loader) | `upstream_loaders`, sources | — (its products carry digests) |
| Data product | `network`; `poi[pharmacy]`; `sample_point`; observation `grid_cell.population` | its loader (`produces_*`) | partition digest |
| Structure | routing preparation, nearest-destination field per category, density pass, intersections, grid origins | structure declarations (§4.4) | its key; content when persisted |
| Indicator | `sp_distance_pt_osm_any_m` … `pop_pct_access_500m_pt_any_score` | IDL inputs, via `InputKind.reads` | values digest |
| Output | map tiles, the PDF report | layer declarations, `REPORT_SLUGS` | file checksums |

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

**What the graph is used for:**

1. **Demand.** The plan walks back from the requested outputs: enabled indicators, map
   layers, the report.
   - Map-layer and report reads are declared, and an inventory test checks that every such
     read is declared.
2. **Feasibility.** A node is feasible when everything it reads is. A requested output that
   cannot be fed becomes an incident with its reason, not a silent drop.
3. **Order.** Within a phase, a node waits only for the nodes it reads.
4. **Freshness.** A phase is current exactly when every node it is asked for is `reuse`.
   One plan answers the freshness view, the impact preview and the executor.
5. **Resume.** Resuming re-plans, so every finished node is `reuse`. Stored task rows remain
   the record of what ran, not a second mechanism.
6. **Explanation.** `GET /api/v1/projects/{id}/graph?target=<slug>` returns the chain with
   kind, key, digest, status, checks and reason. The indicator page draws it (S4b).
7. **Run manifest.** Each run stores its plan (nodes, keys, marks, reasons) and its
   outcomes, so any past run can be explained and diffed, even after retention has pruned
   its result sets.

**Declarations are verified in both directions.** A loader's written partitions must equal
its `produces_*` set (an empty product is allowed). This catches undeclared writes, the
direction that starves consumers. `osm` declares its file products.

**ADR 0021, written in S4, records:**
- the two phases are kept, each running its slice of one graph;
- keys decide reuse, and the graph decides demand and order;
- phase freshness is a projection of the plan;
- resume re-plans;
- the import contract lets the scheduler use `ghsci.graph`, while `ghsci.assets` stays an
  API-layer view.

It amends ADR 0003 (D5's persisted edges remain the record; D11's phase versions govern the
executor change) and ADR 0016.

### 4.4 Structure nodes

- **Each structure is a declared node:** routing preparation, the nearest-destination field
  per destination category, intersections, the density pass and grid origins. Each declares
  its reads, has a key and a task record, and its time is its own.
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
    def reads(self, inp: I) -> tuple[NodeId, ...]: ...    # edges, feasibility, key terms
    def read(self, inp: I, ports: Ports) -> pa.Table: ...  # through the repository ports
```

- **Two methods.** Edges, feasibility and key terms all come from `reads`, so they cannot
  disagree.
- **Reads go through the existing repository ports** (`storage/interfaces/`). S7 changes
  the read methods the engine uses to return Arrow tables, with geometry as binary WKB,
  decoded once per run. Today they return row objects and small typed containers.
  - Each edition's adapter owns its SQL, as today, and import-linter already keeps `duckdb`
    out of domain code.
  - Aggregation stays pushed into the database.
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
- **One reduction path,** `indicators/reduce.py`, with the methodology rule `reduction`:
  - **`ordered`** (legacy): products in today's order. From S9, sums are ordered by
    `source_record_ref` (the signed-off one-time move), and comparisons are exact after it.
  - **`exact`** (`v1` and new indicators): products as `(value × weight) × multiplier`, and
    sums by `math.fsum`. It is measured at London scale (1.6M points) before it is adopted.
  - One path serves both editions and both storage modes, so the persisted and ephemeral
    rollups stop diverging.
- **One CPU budget.**
  - A single setting, `executor.cpus`, defaults to the CPUs this process may use:
    `os.sched_getaffinity` on Linux, `os.cpu_count()` elsewhere.
  - Deployments with a container CPU quota set it explicitly.
  - It is divided among indicator workers, numba threads and DuckDB threads, so they never
    oversubscribe.
  - Tile aggregates become order-stable (`SUM(… ORDER BY …)`) *before* any thread count
    changes, so map values never depend on threads.

### 4.7 Storing

- **One store core.** `ResultStoreCore` plus the DuckDB and Postgres adapters.
- **Guarded transitions.** Completion requires `status = 'running'`, and the orphan
  reconcile merges lineage instead of replacing it.
- **Postgres writes: one path.**
  - `INSERT … SELECT FROM unnest(…)` with Arrow columns bound as arrays.
  - The runtime role is under row-level security (ADR 0018), and Postgres refuses
    `COPY FROM` on such tables.
  - If a measurement shows writes dominate, the standard alternative is `COPY` into a
    session temporary table, then `INSERT … SELECT`. Not before.
  - `ANALYZE` runs once per phase, through the privileged function ADR 0018 provides.
- **Intermediates and persistent structures** go into the existing artifact cache
  (`loaders/_artifact_cache.py:222`, `get_or_build_cached`; `docs/architecture/CACHING.md`),
  which already has a catalog, staging, leases, checksums and garbage collection.
  - They are stored as Parquet with zstd, geometry as WKB with GeoParquet metadata. DuckDB
    queries them in place.
  - The garbage-collection roots are the published generations of every project, as in Nix.
  - Deletion is by pressure and reference, never because a product stopped being requested.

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
  view. A node that failed a blocking check is never reused.
- **Why.** In city comparisons, bad inputs are the most common real failure. This makes them
  visible where they enter.

### 4.9 Tracking and provenance

- **Log context per thread, without connection state.** The submitting thread captures only
  the log-context dictionary, and the pool thread rebinds it. No other context variable
  crosses the thread boundary, as ADR 0018 requires. `task_id` and the node are bound. The
  log format already has a W3C `trace_id` field, so a collector could be added later without
  changing the records.
- **One `TaskRecord` per node,** holding:
  - kind, outcome, duration and step phases;
  - rows written;
  - plan mark and `recompute_reason`;
  - check results;
  - execution class;
  - peak memory, for structures.

  It goes to the JSON log, to `task_run_performance` and to the run manifest.
- **One run manifest per run:** the plan and its task records.
- **Reproducibility package (S11).** For each published generation, built on request from
  its run manifest, not stored. It is an RO-Crate 1.2 following the Workflow Run Crate
  profiles (Provenance Run Crate for per-node detail), containing:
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
  - no indicator depends on itself;
  - every declared methodology rule exists.
- **Less boilerplate.** One `FamilyRow` with spec defaults (the rules read among them), and
  shared input constants.
- **Fewer special cases.** `pt_any` becomes a `Combined` destination, and rollup metadata is
  derived from the base spec.
- **Copy outside identity,** validated both ways at load.
- **Adding an indicator** is a row or an `@indicator`, its copy, and optionally a
  translation. Snapshots regenerate with one command.

### 4.11 Delivered behaviour, by level

| Level | Unit | Identity | Kept in | Shared across | Today |
|---|---|---|---|---|---|
| Download | source | content checksum (GTFS by content; imagery by STAC item) | shared fetch cache | projects, runs | mostly; GTFS by URL |
| Preparation | data product partition | partition digest | project DB; shared tier of the artifact cache when project-free (S14) | runs; projects when project-free | network and population only |
| Structure | structure node | key; content when persisted | memory; artifact cache when persistent | indicators, grains; runs when persistent | one run, invisible |
| Result | indicator | key; values digest | result store; intermediates in the artifact cache | runs | over-invalidated, unexplained |
| Output | tiles, report | key over values digests and tool versions | as today | runs | no key |
| Check | assertion | the node it checks | task record, run manifest | — | none |

### 4.12 Tools, as of November 2026

**Built on** (all already dependencies, unless marked):

| Concern | Tool | Note |
|---|---|---|
| Local engine | **DuckDB 2.0** (LTS, October 2026), spatial extension | Pinned `duckdb==2.0.0`. GEOMETRY has been a core type since 1.5. |
| Server engine | **PostgreSQL + PostGIS**, through **psycopg 3** | Row-level security per ADR 0018. |
| Data in memory | **Apache Arrow** (pyarrow) | The only interchange between ports, kernels and stores. |
| Kernels | **numba** | All five kernels are compiled with `nogil=True`. |
| Intermediates | **Parquet** in the artifact cache | Geometry as WKB with GeoParquet metadata. Parquet's native geometry types (format 2.11, 2025) are adopted once both editions' writers emit them. |
| Graph and execution | stdlib **`graphlib`** and **`concurrent.futures`** | A few thousand nodes need no graph library or cluster. |
| Declarations | **Pydantic 2** | IDL, parameters, settings. |
| Architecture rules | **import-linter** | Extended: kernels cannot import storage. |
| Provenance | **RO-Crate 1.2**, Workflow Run Crate profiles | New in S11; a JSON-LD file, no dependency required. |
| Imagery identity | **STAC** item ids, `file:checksum` | New in S4. |
| Run lineage | **OpenLineage**, run-level | Kept as is. |
| Tests | **Hypothesis**, **syrupy** (new, test-only) | Oracles, snapshots. |

**The model, borrowed rather than adopted:**
- Bazel and Buck2: action cache and content store, which give a key and a digest per node,
  and declared inputs enforced.
- *Build systems à la carte*: the vocabulary, a topological scheduler with constructive
  traces and early cutoff.
- Salsa and Shake: early cutoff.
- Nix: garbage-collection roots.
- Dagster: the terms asset, materialization, data version, stale cause and check.

**Considered and rejected:**

| Option | Why not |
|---|---|
| Dagster (1.13) as the runtime | Graphs differ per project and would become dynamic partitions; its data versions would be a second source of truth beside the result store; the step-per-subprocess model clashes with one DuckDB writer and the native-state lock; it adds a daemon, instance storage and a second UI (ADR 0007). |
| Apache Hamilton, Kedro | They wire functions by name, which would fight 183 table-generated slugs, and own none of: pushdown reads, two editions, atomic publish, bit-identical numerics. |
| Snakemake, Nextflow | File-oriented workflows; results here are database rows. |
| Ray, Dask | One project runs on one machine, and a thread pool already saturates it. |
| Ibis or SQLGlot as a query layer | The repository ports already isolate each edition's SQL; a portable layer would be a second query path beside them, and the spatial SQL differs by edition anyway. |
| ADBC for reads | A second connection path would have to re-establish the row-level-security session ADR 0018 binds to the psycopg connection. Adopt only if reads measure as the bottleneck. |
| DuckLake, Iceberg, lakeFS, DVC | Atomic generations already give snapshots, and the Postgres edition needs row-level security. |
| Free-threaded Python 3.14 | numba's support is still experimental (0.65, March 2026), and the numba kernels and DuckDB already run outside the GIL. |
| OpenTelemetry collector | Owner decision (§0). The log format already has a W3C `trace_id` field. |
| Pandera, Great Expectations | Product checks are aggregates best run in the database; a dataframe validator would pull whole products into memory. |
| H3 | g1 and the block pyramid already partition space. |
| Polars in numerics | Parallel sums break exactness. |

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
  - Values are read through a stable storage-interface method, not internal tables, so S8's
    storage change does not break the oracle.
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
  - "Value-path PR" is decided by path rules, independent of the closure under test.
- **Generated catalog snapshots** replace hand-pinned counts.
- **Catalog-wide invariants on synthetic data:**
  - running twice gives the same bits;
  - 1 worker equals N workers;
  - values stay within their range and type;
  - plan marks equal what ran.
- **Deterministic budgets** per execution class: statements, rows materialised, structures
  built.
- **Costs measured once, used by every stage:**
  - recompute hours per project size (Las Palmas, Turin, London-scale);
  - the partition digest's cost at London scale.
- **A test kit,** and local registries instead of the global one.

---

## 6. Invariants kept, and their proof

| Invariant | Proof |
|---|---|
| Legacy values bit-identical, except legacy region sums once in S9 | Reference values for both legacy methodologies on every value-path PR; the rule-by-rule legacy oracles |
| `v1` moves only in S9, last bits | Reference values exact before and after; S9's regeneration reviewed |
| No stale reuse | Same-database soundness gate; declared rules enforced; generation-bump contract test |
| Routing renumbering moves nothing | `tests/e2e/test_reference_project_layout_parity.py` |
| Atomic publish, upstream binding, resume, cancel | `tests/integration/test_orchestrator.py`; e2e suites, run against `run_phase` |
| Editions agree | `tests/contract/`; the nightly Postgres reference run |
| Kernels bit-exact against scipy | Hypothesis oracles (`test_leg_cap_kernel.py`, `test_reached_cell_means.py`) |
| Map values independent of thread count | Order-stable tile aggregates, tested at 1 and 8 DuckDB threads |

---

## 7. Delivery: seventeen staged PRs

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
| **S0a** Reference values, validated registry | §5 reference values (Las Palmas, all methodologies, production config); coverage test; `Registry.validate()`; `build_builtin_registry()` | none | — |
| **S0b** Coverage and gates | Bundled fixtures, storage-interface read of values, same-database gate harness, one shared reference run, Postgres nightly, persisted-mode check, cost measurements, snapshots, invariants, budgets, test kit | none | — |
| **S1** Defects | Completion guard; lineage merge on reconcile; log context without connection state | all, under today's identity | pre-warm |
| **S2** Scenarios out of the engine | Engine paths removed; layer routes refuse `scenario_id`; library and data model kept | all | old result sets stay readable |
| **S3** Identity | §4.2 in one step: key terms complete and narrowed; declared rules enforced; undeclared reads made inputs; partition digests for data products; stored terms and `recompute_reason`; row and audit fingerprints deleted; schema version; pre-warm command; soundness gate on | **all, once**; then only what changes touch | one release of reading the old key form |
| **S4** Graph as a projection | `ghsci.graph` (`NodeId`, `reads`), tested to reproduce today's planner, task DAG and loader edges exactly; source ids (GTFS by content, imagery by STAC item); `produces_*` verified both ways; requested-but-infeasible incidents; explain endpoint; run manifest; ADR 0021 | none in values | — |
| **S4b** Graph view | The indicator page draws its chain | none | — |
| **S5** Executor | `run_phase`, `Orchestrator` split into node steps, `TaskRecord`, resume by re-planning | engine closures | **new phase version (ADR 0003 D11)**; the old one kept while referenced |
| **S6** Structures and CPU budget | Order-stable tile aggregates first; structure nodes, reference-counted; `executor.cpus` | accessibility closures | flag on persistence |
| **S7** Reading | `InputKind` (`reads`, `read`); ports return Arrow; `InputResolver` removed; no database handles in kernels | engine closures | — |
| **S8** Writing and storing | `ResultBatch` only; intermediates in the artifact cache (Parquet, garbage-collection roots); `ResultStoreCore`; one Postgres write path | affected closures | reuse requires the blob to be present; old rowless sets recompute once |
| **S9** Reduction | `reduction` rule; `v1` exact; legacy ordered by `source_record_ref`, then exact comparison | `v1`, and legacy region figures | **signed-off one-time last-bit move**; CHANGELOG |
| **S10** Checks | §4.8 assertions with severities; blocked nodes never reused | none in values | warn-only for one release, then block |
| **S11** Reproducibility package | RO-Crate per published generation, built on request, downloadable | none | — |
| **S12** Authoring | `FamilyRow`, shared inputs, `pt_any`, derived metadata, typed methodology, dead surfaces removed, generated docs | affected closures | — |
| **S13** Demand-driven preparation | Loaders scheduled on graph edges (closed PR #423 revisited); only requested loaders run; layer and report demands declared; no deletion on toggle | changed loaders | **flag, with a dry-run report first** |
| **S14** Shared prepared products | A shared tier of the artifact cache for project-free keys: OSM clip and parse, NDVI and heat composites, GTFS stats | none in values | **flag**; cache budget measured |

---

## 8. Success measures

| Measure | Today | Target |
|---|---|---|
| Identity mechanisms per result | 3 + values digest | key + digest |
| Ways a data product is identified | 3 (generation UUID, md5 of ids, none) | 1 (partition digest) |
| Inputs that can move a value but are not in the key | spatial extension, PostGIS, Python, out-of-context reads | none (gate and enforced declarations) |
| Indicators recomputed by a log edit outside the value path / by a loader-only library bump | 202 / 202 | 0 / 0 |
| Indicators recomputed by one methodology rule | 202 | only those that declare it |
| Nearest-destination fields rebuilt when one POI category changes | all | the changed category only |
| Recomputes with a recorded reason | 0% | 100% |
| Indicators with committed reference values | ~70 of 202 | all, or excluded with a reason |
| Places that derive edges / switch on input kind | 5 / 5 | 1 / 1 |
| An indicator's full chain visible | no | API (S4), UI (S4b) |
| Data products checked against a contract | 0 | all (S10) |
| Shared structures visible and accounted | 0 of 6 kinds | all |
| Intermediates recomputed for a consumer | every forced use | never |
| Rollup arithmetic paths | 3 | 1 per reduction rule |
| Ways to run a phase | 2 | 1 entry |
| Postgres result write paths | 2 (row, batch) | 1 |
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
| A key misses an input (stale reuse) | Same-database soundness gate; declared rules enforced at run time; engine, Python and transitive library terms; generation-bump contract test |
| An undeclared rule read fails a node in production | Reference values for every indicator in every methodology exercise the declarations in CI; the error names the node and the rule; one node fails, not the run |
| The partition digest costs too much on large products | Measured at London scale in S0b; one aggregate in the write transaction; a product can be a single partition |
| A stage's recompute surprises users | Hours measured per project size (S0b); pre-warm command; a notice in the UI's update preview; lazy recompute |
| Rollback across a stage | Read-compatibility for one release; N against N−1 test; phase versions kept while referenced (ADR 0003 D11) |
| Demand-driven planning starves an output | `produces_*` verified both ways; layer and report reads inventoried; requested-but-infeasible incidents; S13 behind a flag with a dry run |
| Structure memory | Reference-counted release; the scheduler finishes a structure's consumers first; the worker memory limit; S6 measured on London-scale networks |
| Cache growth and unsafe garbage collection | The existing artifact cache's leases and catalog; published generations as roots; pressure-based deletion |
| Postgres writes too slow under `unnest` | Measured in S8; `COPY` into a session temporary table, then `INSERT … SELECT`, only if needed |
| Values that depend on the thread count | Order-stable tile aggregates before any thread change |
| Snapshot diffs approved unread | No protected branches here (ADR 0013), so the regeneration prints per-slug changes into the PR, and S9's move is signed off explicitly |
| CI cost | One shared reference run per methodology serves every check; Postgres nightly |

---

## 10. Decisions taken

**At approval (2026-11-06):**
1. **Legacy region sums** are ordered by `source_record_ref` in S9: a signed-off one-time
   last-bit move, with exact comparison after it.
2. **Persisting structure nodes** is decided on S6's measurements.
3. **The Postgres default executor workers** stay at 1 until the CPU budget is measured.
4. **One computation graph from raw sources to the report** is added, at the owner's request.

**After the two reviews (2026-11-06):**

5. **Phases:** both workflow phases are kept. The graph decides demand and order, and
   freshness is a projection of the plan (ADR 0021).
6. **Provenance:** a reproducibility package (RO-Crate) per published generation replaces
   per-task lineage events.
7. **Coverage:** small bundled fixtures, and a coverage test over every indicator.

**Version 4 (2026-11-06), for approval:** the simplicity pass (§11.2) changes mechanisms,
not decisions.

The implementation plan is `docs/INDICATOR_ENGINE_PLAN_2026-11-06.md`.

---

## 11. Review record

### 11.1 The two independent reviews (version 2 → 3)

Version 2 was reviewed independently twice: once against the state of the art (with web
sources), and once adversarially against the code. Their verified findings, and what
changed:

| Finding | Verified | Change in version 3 |
|---|---|---|
| The soundness gate compared two fresh projects, whose keys always differ (random ids), so it could never fire | ✔ | Same-database gate (§5) |
| "Content id" for data products: the code has only project-local version stamps, and nothing for file products | ✔ | Key + digest per node (in version 4: partition digests, §4.2) |
| One graph across phases conflicts with production's two phases, ADR 0003 (D5, D11) and ADR 0016 | ✔ | Phases kept; ADR 0021; freshness from the plan; resume by re-planning; executor under a new phase version |
| Concurrent DuckDB reads (the old S6) misread the lock, which prevents native crashes | ✔ | Lock kept (§4.5) |
| The key missed the spatial extension, PostGIS, Python, transitive libraries and out-of-context reads; a dynamic proxy under-approximates the rules read | ✔ | §4.2 terms (in version 4: declared rules, enforced) |
| The reference tolerance (4 ulps) was below the measured spread (about 15) | ✔ | 32 ulps until S9, then exact |
| The legacy stable ordering contradicted "legacy never moves" | ✔ | Owner decision: signed-off one-time move (S9) |
| The reference covered about 70 of 202 indicators, pinned the non-default path, and ran two methodologies only nightly | ✔ | Fixtures, coverage test, production config, every methodology on value-path PRs, Postgres nightly, a stable read interface |
| Copying the whole context into threads would carry the Postgres connection (ADR 0018) | ✔ | Capture and rebind only the log context (§4.9; S1) |
| Postgres binary `COPY` is refused under row-level security | ✔ | `unnest` (in version 4: the only path) |
| Tile aggregates depend on DuckDB's thread count | ✔ | Order-stable before the CPU budget |
| No migration, rollback or pre-warm story | ✔ | Compatibility section per stage; pre-warm; N against N−1 tests; flags |
| Missing: checks and contracts, a run manifest; also input versions too coarse, outputs and imagery outside the graph, a new file cache duplicating the artifact cache, products retired on toggle | ✔ | §4.8; §4.3 manifest; partitioned inputs; output and source nodes; artifact cache; GC by roots |
| Per-task OpenLineage that nothing reads; a second resume mechanism; "content id everywhere" as a slogan | ✔ | RO-Crate instead; resume by re-planning; key + digest |
| "Nothing produces scenarios" was too strong | ✔ | §1 F4 names the library code and layer routes; S2 decides both |
| Numbers without a named file list; `os.sched_getaffinity` absent on macOS; CODEOWNERS unenforceable here | ✔ | Files named in §1; a CPU setting with a portable default; per-slug diff in the PR |

Both reviews agreed on the core: build in-house, use Dagster's and Bazel's vocabulary, and do
not adopt a framework runtime.

### 11.2 The simplicity pass (version 3 → 4)

Each mechanism was asked whether it is the simplest one that meets §2. Seven were not:

| Version 3 | Version 4 | Why |
|---|---|---|
| Three ways to identify a data input: a version stamp now, a content digest in S8, and "selection backdating" through a per-input-kind SQL digest | **One partition digest**, written with the data in S3 | One rule gives fine-grained invalidation and early cutoff; the backdating machinery and the second identity step go away |
| Methodology reads found by static analysis, recorded at run time, and compared in CI | **Declared rules, enforced by a view** | Explicit declarations enforced at run time are how Bazel stays correct; inference was a second source of truth that still missed indirect reads |
| `ReadQuery` objects rendered to SQL by per-edition dialects | **The existing repository ports return Arrow** | The ports already isolate each edition's SQL; a query AST would have been a new query language beside them |
| `InputKind` with four methods (`feasible`, `version`, `selection_digest`, `query`) | **Two** (`reads`, `read`) | Feasibility, version and edges all derive from `reads`, so they cannot disagree |
| Structure memory estimates, a budget-driven store, consumer-draining eviction | **Reference-counted release**, consumers of built structures first | The standard scheduler technique; estimates would have been guesses to maintain |
| Postgres binary `COPY` where allowed, `unnest` elsewhere | **`unnest` only** | Production's runtime role is under row-level security, where `COPY FROM` is refused, so the fast path would never run there |
| A mutation test of S3's exclusion list; the crate's storage left open | **Mutation test dropped; the crate is built on request from the run manifest** | The same-database gate and the reference values already catch a wrong exclusion; the manifest holds everything the crate needs, so nothing is stored twice |

Also corrected: version 3 counted "sixteen stages" over seventeen PRs; checks are attributes
of the node they check, not separate graph nodes; and the CPU count is one explicit setting
with a portable default, instead of affinity detection that misreads container quotas.

---

## Appendix: evidence

- **Mapping reviews:** five read-only reviews of `125e050`:
  - authoring and registration;
  - planning and execution;
  - identity, caching, persistence and lineage;
  - tests, quality gates and dependencies;
  - data products and the asset graph.
- **Design reviews:** two, one against the state of the art and one adversarial against the
  code; then the simplicity pass (§11.2).
- **Measurements:**
  - radon and pylint `symilar`;
  - `git log` churn over 60 days (91 engine commits);
  - the reference-project comparisons of 2026-10-27, which measured F9.
- **Tool facts checked for version 4 (November 2026):**
  - DuckDB 2.0.0, released 21 October 2026 as a long-term support release, with GEOMETRY a
    core type since 1.5 (Plotly's DuckDB 2.0 write-up; DuckDB Labs; the repository pins
    `duckdb==2.0.0` since #877). The official release notes were not retrieved.
  - Postgres documents that `COPY FROM` is not supported for tables with row-level security
    (`COPY` reference page); patches to lift it were proposed on the mailing list but are not
    relied on here.
  - numba 0.65 (31 March 2026) supports the free-threaded 3.14t build as experimental.
  - Parquet format 2.11 (March 2025) added GEOMETRY and GEOGRAPHY logical types (Apache
    Parquet blog, February 2026).
  - RO-Crate 1.2 (June 2025); Workflow Run Crate profiles, Provenance Run Crate 0.4
    (researchobject.org).
  - Dagster 1.13 (June 2026 patch line): partitioned asset checks; the runtime verdict is
    unchanged.
  - Mokhov, Mitchell, Peyton Jones, "Build systems à la carte: Theory and practice",
    *Journal of Functional Programming* 30 (2020).
