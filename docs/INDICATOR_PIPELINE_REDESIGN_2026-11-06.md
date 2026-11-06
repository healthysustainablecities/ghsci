# Indicator engine rationalization (2026-11-06)

**Status:** proposed, for approval. Nothing here is implemented yet.

**Question.** Make the indicator engine efficient, modular, easy to extend with new
indicators, easy to maintain and to trace, with one owner for every rule and no
duplication, using current engineering practice where it earns its place.

**Stance.** This is a rationalization, not a reuse of today's engine:
- The design starts from what the engine has to do (§2).
- Every current part then has to earn its place: it is kept on merit, redesigned, merged or
  removed (§3).
- Each verdict comes with its reason.

**Scope.**
- The indicator engine end to end:
  - planning and scheduling;
  - input reading;
  - the machinery kernels share;
  - result identity and reuse;
  - persistence on both editions;
  - tracking.
- The plan, the executor and the task record are built generically, so data preparation can
  move onto them later without changing them. Moving it is not part of this work.
- The workflow phases above the engine and the loaders below it keep their interfaces.

**Builds on.** `docs/INDICATOR_MODULARITY_REVIEW_2026-11-02.md` made the indicator
*declarations* modular, and that work has landed. Its "what I would not do" list still holds:
- no plugin system;
- no YAML-defined indicators;
- no class hierarchy of indicator types;
- no renaming of legacy-locked slugs.

**Method.** Superpowers (brainstorm, design, plan, test-first execution).
- **Mapped first.** The current pipeline was mapped by four read-only reviews (authoring,
  execution, identity and tracking, tests and dependencies), plus measurements (radon
  complexity, pylint duplicate-code, git churn). Claims this design rests on were re-checked
  by hand; they are marked ✔.
- **Decided with the owner.** The decisions in §0 were taken before design work.
- **Then planned.** After approval, an implementation plan of small test-first tasks follows,
  one PR per stage.

---

## TL;DR

- **The arithmetic is good. The engine around it carries accidental complexity.**
  - **Three identities per result:**
    - a cheap reuse key;
    - a row-by-row fingerprint whenever that key gives up;
    - an audit fingerprint nobody reads.
  - **Expensive structures (the routing graph, nearest-destination fields, the density pass)
    are invisible to the scheduler.** They are cached by object id inside kernels.
  - **23 intermediates are never stored.** Consumers recompute their producers instead.
  - **Scenario handling runs through the whole engine, unused.** It appears 307 times and
    includes a Python copy of the SQL arithmetic, yet no API route or UI creates a scenario. ✔
  - **The same edges are derived three ways, by four DAG builders.**
  - **Production has one way to run a phase, tests another.** ✔
- **The rationalized engine has five concepts:**
  1. **Spec**: what an indicator is (kept, trimmed).
  2. **Content key**: one per computation, always cheap, explained.
  3. **Plan**: one graph of all nodes, built before running, marking each node "reuse",
     "compute because…" or "check after upstream".
  4. **Executor**: runs the plan, schedules every expensive structure as a node of its own,
     and writes one task record per node.
  5. **Store**: Arrow in, Arrow out, one core for both editions, plus a content-addressed file
     cache for intermediates.
- **This is the build-system model** (Bazel, Shake, Salsa: content keys, early cutoff, a
  plan that explains itself) **plus the query-engine model for reads** (an input compiles to
  one query, the edition runs it, Arrow comes back). Both are implemented in this codebase,
  with no external framework.
- **Numbers.** `legacy_v0` and `legacy_v4_16` stay bit-identical. `v1` and new code move to
  exactly-rounded sums, once.
- **Delivery.** Eleven staged PRs. The safety net comes first: committed reference values,
  and a gate that fails any change where values move but keys do not. Then small defect
  fixes, then removing scenarios, then the content key.
- **Results.**
  - A library bump or a log edit recomputes nothing it does not affect.
  - Every recompute says why, before and after it runs.
  - Adding an indicator takes at most three edits, checked when the registry loads.
  - Target: at least a third less engine code (today 4,818 lines of identity, caching,
    resolution and task handling, plus 3,504 lines of orchestration).

---

## 0. Decisions taken

| Decision | Choice |
|---|---|
| Approach | **Rationalize**: start from what the engine must do; each current part is kept on merit, redesigned, merged or removed. No second engine beside the old one, no external orchestration framework. |
| May results move? | **Legacy bit-identical; `v1` and new code move once** (exactly-rounded sums). |
| Delivery | **Staged PRs**, each green and shippable on its own. |
| Recompute cost | **Identity early**: the content key lands as soon as the safety net and the scenario removal allow. |
| Tracking | **Logs, metrics, reasons; no new services**: no OpenTelemetry collector, no lineage server. |
| Scenarios | **Removed from the engine.** The scenario data model stays. A future scenario feature uses overlay generations through the same keys and queries. |
| Intermediates | **Stored in a content-addressed Arrow file cache**, reused across runs, never recomputed through thunks. |
| Reach | **Indicator engine end to end**, with the plan, executor and task record generic enough for data preparation to adopt later. |

---

## 1. Findings: the engine today

```
workflow phase "indicator_computation"            workflow/phase_thunks.py:96-218
  -> plan: feasible slugs, topological order      indicators/planner.py:91-272
  -> task DAG (uuid5 ids, stable across resume)   orchestration/dag.py:85-212
  -> Orchestrator._dispatch (402 lines)           orchestration/orchestrator.py:480-881
       run caches (input, artifact, ephemeral)    :797-816
       _dispatch_indicators: thread pool          :1115-1410
         IndicatorWorker.run_indicator (315 l.)   indicators/worker.py:249-563
           reuse key | resolve | fingerprint | guard | kernel | validate | write
       publish_generation (one transaction)       :838-849
  -> lineage: run-level OpenLineage START/COMPLETE  orchestration/lineage.py
```

**Sizes.**
- 17,555 lines in `src/ghsci/indicators/`, 7,829 of them engine (not builtins).
- 202 indicators, 183 generated from tables.
- Literal copy-paste is low (0.18%, pylint `symilar`). The duplication that matters is
  structural.

**F1. Identity is three mechanisms, too broad, and silent.**
- **Three mechanisms, one column.** Every task first derives a reuse key from stored-data
  generations (`_reuse_key.py`). When the key gives up, the task fingerprints its inputs row
  by row (`_input_fingerprint.py:204-347`). It then computes an audit row fingerprint that only
  one test reads (`worker.py:471-481`). The `input_fingerprint` column holds either the key or
  the fingerprint.
- **Why the key gives up:** a scenario run; an input kind it cannot digest; a derivation
  error; or a required upstream being absent, which is a planning fact, not an identity one
  (`_reuse_key.py:73-104, 307-321`).
- **Too broad.** Every key hashes:
  - a shared core of 192 files, including storage, `settings/deployment.py`,
    `performance.py` and the editorial labels;
  - 18 library versions, loader-only ones among them;
  - the SHA-256 of the whole methodology policy.

  So a log line, a bump of `osmium` or one changed rule recomputes all 202 indicators in every
  project (`_input_fingerprint.py:36-107`, `_code_identity.py:37-56`,
  `indicators/config.py:44`).
- **Silent.** Only the hash is stored, and retention prunes the previous set after the next
  publish, so no one can say why something was recomputed.

**F2. Expensive structures are invisible to the scheduler.**
- **Which structures.** The routing graph, routing preparation, the nearest-destination field
  per destination, intersection points, the density pass and grid origins are built *inside*
  kernels. They go through `shared_artifacts.get_or_compute` with keys made of `id(...)`
  (`accessibility.py:290, 358, 958, 1142, 1481`; `grid_accessibility.py:329`).
- **Consequences for the scheduler:**
  - it cannot order them or run them in parallel;
  - it cannot count their memory; the cache evicts first-in-first-out at 32 entries,
    likely the most expensive entry first;
  - their compute time is booked to whichever indicator happened to wait. On London at 8
    workers, the shared-structure wait reached 865 s.

**F3. Intermediates are never stored.**
- 23 sample-point computations are stored as zero rows. A consumer that needs one later
  forces its producer to recompute through a lazy thunk (`_ephemeral.py`, `worker.py:604-658`).
- The producer's time and counters then land in the consumer's task.
- An environment variable exists to persist them for research (`GHSCI_PERSIST_SAMPLE_GRAIN`).

**F4. Scenario handling spreads through the engine, and nothing uses it.** ✔
- **No producer.** No API route or UI creates a scenario or a scenario delta.
- **The engine carries it everywhere:**
  - 307 mentions across indicators, orchestration and both result stores;
  - a Python copy of the SQL aggregation arithmetic (`builtins/_kernels.py:683-724`,
    `_input_resolver.py:1425-1437`);
  - the reuse-key bail that forces row-by-row fingerprints;
  - scenario predicates in every result query.
- **The copy disagrees with SQL.** It multiplies in a different order (✔
  `_kernels.py:709-717` vs `storage/duckdb/indicator_result.py:1124`), and the test named
  "agree exactly" asserts `rel=1e-12` (✔ `test_aggregate_by_parent_contract.py:701`).

**F5. One graph, derived three ways and built four times.**
- Indicator dependency edges are derived in `planner.py:71-79`, `dag.py:41-55` and
  `orchestrator.py:1081-1113`.
- Four modules each build a DAG on `graphlib`: the planner, the loader DAG, the asset graph
  and the scheduler.
- Each input kind is handled by five separate `isinstance` switches: planner, resolver, reuse
  key, fingerprint and execution class. They share cache-key strings that nothing defines
  centrally.

**F6. Two ways to run a phase; one large coordinator.** ✔
- **Two paths.** Production runs the indicator phase in a subprocess
  (`launch/run_launcher.py:140-164`). The in-process path exists as "the TEST/DEV seam".
- **Built twice.** The `Orchestrator` is constructed twice (`phase_thunks.py:174-213`,
  `orchestration/worker.py:400-448`), with 33 constructor arguments, and the catalog is synced
  twice.
- **One class does everything.** `Orchestrator` (1,527 lines) runs loaders, indicators and
  publication.

  | Function | Lines | Complexity |
  |---|---|---|
  | `_dispatch` | 402 | 44 |
  | `run_indicator` | 315 | 24 |
  | `_dispatch_indicators` | 296 | 28 |

**F7. Rows where columns belong.**
- **Row-by-row writes.** All nine grid access indicators build one Pydantic row per cell, so
  they are written row by row (`grid_accessibility.py:539-672`).
- **The null cliff.** One null sends any batch to the row path (`worker.py:495-514`).
- **Geometry as hex.** It travels as hex WKB and is decoded again in each kernel call.
- **Uncoordinated threads.** Indicator workers × up to 6 numba threads × DuckDB threads,
  sized from `os.cpu_count()`.
- **The statement lock.** DuckDB's process-wide lock covers reads too: Turin goes from 85.7 s
  at 1 worker to 83.9 s at 8 (`reports/benchmarks/indicator_workers_20260808.md`).
- **Twin result stores.** The two editions' repositories duplicate their column lists,
  duplicate detection, generation validation and retention SQL. The Postgres edition writes
  through `unnest` and exports by building Python lists per row.

**F8. Summation is not one rule.** ✔
- Sums are done four ways: `math.fsum`, ordered SQL `SUM`, builtin `sum` and a naive `+=`.
- Region values differ in the last bit between two fresh projects with identical inputs,
  because the order follows per-project feature ids (`ORDER BY child_id`). This was measured
  on the reference project: 11–16 region values per methodology, up to 3e-15 relative.

**F9. Tracking gaps, two of them defects.** ✔
- **Context lost in threads.** The indicator thread pool copies only the request principal
  (`orchestrator.py:1267-1272`), so indicator log lines carry no run, project, trace or task
  id.
- **No completion guard.** Completion is `UPDATE … WHERE id = ?` in both editions, so a late
  failure can overwrite a succeeded result set.
- **Lineage is run-level only.** It is on a deprecated OpenLineage module, emits no terminal
  event when a worker crashes, and an orphan reconcile replaces a result's lineage.

**F10. The safety net does not pin values across commits.**
- **Same-commit comparison.** The reference parity test compares two runs of the same commit.
- **Unprotected methodology.** `legacy_v0` values are effectively unprotected.
- **Silent authoring failures.** Adding an indicator edits 6–15 places, some silent:
  - an unimported module never registers;
  - a misspelled dependency makes the indicator unschedulable without an error;
  - six tests pin counts by hand.

---

## 2. What the engine must do

These requirements, not today's code, define the target:

1. **Declare** an indicator once: inputs, grain, parameters, the methodology rules it reads,
   its kernel, its copy.
2. **Decide before running** what to compute and why. Recompute exactly the computations
   whose inputs, code, libraries, parameters or rules changed, and stop downstream when
   values come out unchanged (early cutoff).
3. **Read inputs** as columns, with aggregation pushed into the database.
4. **Compute** in dependency order, in parallel within one CPU and memory budget,
   cancellable and resumable.
5. **Share expensive structures** across indicators, and account for them like any other
   work.
6. **Write** results as columns, and publish a generation atomically.
7. **Explain** every task: what it did, how long it took, reused or computed, and why.
8. **Two editions** (DuckDB, Postgres) with one logic.
9. **Reproduce legacy methodologies bit for bit.**

---

## 3. Verdicts: every current part against §2

| Current part | Verdict | Target | Reason |
|---|---|---|---|
| Indicator specs, family tables, `register_from_table` | **Keep, trimmed** | Same model. Dead surfaces removed (`materializations`, `applies_to`, `derived`, `weight`, `AssetInput`, `ParameterInput`). Declares the methodology rules it reads. Checked at load. | Declarative specs are the right model (§2.1); the 2026-11-02 review confirmed the altitude. |
| Reuse key + row fingerprint + audit fingerprint + values digest | **Merge into one content key** | One key per computation, always cheap. Built from code closure, imported libraries, rules read, params and input *versions*: stored-data generations, and upstream values digests for early cutoff. Its terms are stored, so every recompute has a reason. | The row fingerprint exists only because the key gives up. Once scenarios leave the engine and every input kind provides a version, nothing makes it give up (§2.2). |
| Planner + task DAG + scheduler edges; four `graphlib` DAGs | **Merge into one plan** | One graph of every node (indicator, shared structure, later loaders), built *before* running. Each node is marked `reuse`, `compute: <reason>` or `check after upstream`. The impact preview shows the same plan. | One derivation of edges; reasons known up front (§2.2, §2.7). |
| Shared artifacts cached by `id()` inside kernels | **Redesign as nodes** | Routing graph, routing preparation, nearest-destination field per destination, intersections, density pass and grid origins become *structure nodes* in the plan. Each is keyed, computed once, scheduled before its consumers, counted in the memory budget, timed on its own, and optionally kept in the file cache across runs. | The scheduler can only budget and parallelize what it can see (§2.4, §2.5). |
| Ephemeral intermediates with lazy thunks | **Redesign** | Ordinary computations whose values go to a content-addressed Arrow file cache. Reused across runs; never recomputed for a consumer. | Recomputing producers is waste, and it books time to the wrong task (§2.2). |
| Scenario paths in the engine | **Remove** | Gone from planner, resolver, key, stores and the Python arithmetic. The scenario data model stays. A future scenario feature uses overlay generations through the same key and queries. | Nothing produces scenarios; carrying them costs a second arithmetic and the row fingerprint. |
| `InputResolver` (1,258 lines), five `isinstance` switches | **Redesign** | One `InputKind` per input model. It compiles its input to one read query, provides its version term and declares the rules it reads. The edition's dialect runs the query and returns Arrow, with geometry as binary WKB. | One owner per input kind; columns at the boundary (§2.3). |
| Python aggregation copies | **Remove** | Aggregation lives in the read query. Exact reductions return per-parent lists, summed once in `reduce.py`. | One arithmetic per rule (§2.9, F8). |
| `IndicatorWorker.run_indicator` (315 lines), row and batch write paths | **Redesign** | A node runs as steps: read → compute → validate → write → record. `ResultBatch` (Arrow, nulls allowed) is the only output. `IndicatorResultRow` remains as a builder that produces a batch. | One validation and one write path (§2.6). |
| `Orchestrator` (1,527 lines), built twice; in-process test path | **Split, one entry** | `plan()`, `Executor`, `publish()`. One entry, `run_phase(job)`: the subprocess worker calls it in production, tests call it directly. `RunServices` replaces 33 constructor arguments. | One code path in tests and production (§2.4). |
| Three single-flight caches | **Merge** | One input cache for the run. Structure nodes replace the artifact cache; the file cache replaces the ephemeral store. | |
| Two result repositories | **Merge the core** | `ResultStoreCore` plus `DuckDBDialect` and `PostgresDialect`. Completion is status-guarded. Postgres writes with `COPY … (FORMAT BINARY)`. | §2.8; F7, F9. |
| Methodology policy (38 rules, three full literal policies) | **Keep, trimmed** | `legacy_v4_16 = replace(legacy_v0, …)`. Typed access only. Rules read are declared and verified. Adds `reduction`. | Kernels already never branch on the version string; the shape is right. |
| Syntax-tree code identity; numba kernels; atomic generation publish; subprocess worker; two editions | **Keep, on merit** | Unchanged, apart from narrowing what identity covers. | Each meets §2 already. The editions are a product requirement (ADR 0007). |
| Logging, metrics, lineage | **Redesign the record** | One task record per node, with context in every thread. It goes to the JSON log and `task_run_performance`. Lineage events per task on OpenLineage `event_v2`. | §2.7, F9. |

---

## 4. The target engine

### 4.1 Shape

```
Spec ──► Registry.validate() at load          kernels, family tables, copy (outside identity)
            │
            ▼
Plan  = one graph: structure nodes + indicator nodes (+ loader nodes later)
        each node: content key = code closure + imported libraries + rules read
                                 + params + input versions + IDENTITY_SCHEMA
        each node marked: reuse | compute: <reason> | check after upstream
            │
            ▼
Executor  (one CPU and memory budget; cancel; resume from task rows)
   node = read ─► compute ─► validate ─► write ─► record
          │                                   │        │
          ▼                                   ▼        ▼
   InputKind.query ─► dialect ─► Arrow    ResultBatch   TaskRecord ─► JSON log,
   (aggregation pushed down)              (Arrow)                     task_run_performance,
                                              │                       lineage event (per task)
                                              ▼
Store = ResultStoreCore + DuckDB / Postgres dialect ──► publish generation (atomic)
        + content-addressed file cache (intermediates, structure nodes that persist)
```

### 4.2 The content key

- **Terms.** The code term is the import closure of three roots:
  1. the kernel module;
  2. the input kinds it uses;
  3. the value path it runs through (validation, reduction, the dialect's read queries).
- **Never-affects-values list.** A short, explicit list of modules is outside identity, each
  with a reason, asserted by a test: `observability`, `performance`, `api`, `indicators/copy`,
  catalog projections, `settings/deployment`, `settings/reporting`. Storage modules are split
  by role (value reads, writes, bookkeeping), so editing bookkeeping SQL recomputes nothing.
- **Libraries** are the third-party imports found in the closure, intersected with the tracked
  list. GEOS and PROJ are added when `shapely` or `pyproj` appear.
- **Methodology rules** are the ones the spec and its input kinds declare, verified by running
  every kernel under every methodology through a recording proxy on `ctx.methodology`.
- **Input versions:**
  - for stored data, the input generation, bumped only on a real change (already true:
    `storage/duckdb/columnar_apply.py:186-206`);
  - for an upstream result, its values digest (early cutoff, already true);
  - for a structure node, its own key.
- **Planning facts are not identity.** "A required upstream is absent" is decided by the plan,
  not by the key.
- **Stored terms and reasons.** Terms are stored before hashing in the result's lineage.
  Diffing against the previous set gives `recompute_reason`, for example
  `code: builtins/access_scores.py`, `library: numba 0.68.1→0.69.0`,
  `input: network generation`, `methodology: population_density_integer`.
- **One `IDENTITY_SCHEMA` integer** replaces today's three scattered switches.
- **Soundness is proven, not assumed** (§5):
  - the gate fails if values move while keys do not;
  - a contract test asserts that every storage write that changes an input table bumps its
    generation.

### 4.3 The plan

- **Built before execution** from the registry and stored state. Each node gets its key and
  one of three marks:
  - `reuse`: the key matches a stored result;
  - `compute: <reason>`: its own terms changed;
  - `check after upstream`: only upstream values can change it. Early cutoff decides at run
    time, as in Shake and Salsa.
- **The impact preview reads the same plan,** so "what will update and why" is exact instead
  of advisory.
- **Shared graph module.** `ghsci.graph` wraps `graphlib` once (edges, cycle path,
  topological order, ready sets), and the loader DAG and the asset graph use it too.

### 4.4 Structure nodes

- **What they are.** Expensive shared structures become nodes with a key, a memory estimate
  and a task record of their own:
  - the routing graph and routing preparation;
  - the nearest-destination field per destination;
  - intersection points;
  - the density pass;
  - grid origins.
- **How they are scheduled.** They run before their consumers, at most once per run.
- **Memory.** The executor holds them in a bounded store that knows their sizes, instead of a
  32-entry first-in-first-out.
- **Kept across runs where cheap.** A node can be marked persistent. A nearest-destination
  field depends only on the network, the destinations and the routing rules, so a run that
  changes only scoring reuses the routing from the file cache.

### 4.5 Reading inputs

```python
class InputKind(Protocol[I]):
    model: type[I]                          # FeatureInput, ObservationInput, ...
    reads_methodology: tuple[str, ...]
    def feasible(self, inp: I, state: PlanState) -> Feasibility: ...
    def version(self, inp: I, state: PlanState) -> str: ...          # key term
    def query(self, inp: I, ctx: ReadContext) -> ReadQuery: ...      # one query
    def strategy(self, inp: I) -> InputStrategy: ...                 # declared class
```

- **One module per kind** under `indicators/inputs/`.
- **Queries become Arrow.** `ReadQuery` is a small logical description, and each dialect
  renders it to SQL and returns Arrow. Geometry comes back as binary WKB (DuckDB `ST_AsWKB`,
  Postgres `ST_AsBinary`), decoded once per run and kept in the input cache.
- **Aggregation is pushed into the query.** Exact reductions return per-parent lists and are
  summed in `reduce.py`.
- **A new input kind is one module.** An unimplemented kind is refused by
  `Registry.validate()`.
- **Concurrent reads, measured first.** DuckDB allows concurrent reads through per-thread
  cursors, so reads stop queueing behind the process-wide statement lock; writes stay
  serialized. This is measured before it is adopted (S6).

### 4.6 Computing and writing

- **Node steps.** A node runs as read → compute → validate → write → record. Each step is a
  function of about 60 lines or fewer.
- **One output type.** Kernels return `ResultBatch`: an Arrow record batch with nulls as
  validity bits, and lineage as a batch constant plus optional per-row columns. The stored
  `lineage_json` text is produced exactly as today, so values digests do not move.
- **Vectorized hot paths:**
  - the grid access tail;
  - snapping and network locations;
  - building the CSR from the edge table.

  The current loops stay as test oracles.
- **One reduction policy.** `MethodologyPolicy.reduction` is a new rule, owned by
  `indicators/reduce.py`:
  - **`ordered`** for `legacy_v0` and `legacy_v4_16`: today's arithmetic, bit-identical, moved
    behind one interface. With scenarios gone, only the SQL ordered `SUM` remains.
  - **`exact`** for `v1` and new indicators: products as `(value × weight) × multiplier`, sums
    as `math.fsum`. That is exactly rounded and therefore order-independent, so region values
    become identical across fresh projects.
- **One CPU budget.** `ComputeBudget` counts CPUs with `os.sched_getaffinity(0)` (the project
  pins Python 3.12) and splits them across the executor's workers, numba threads and DuckDB
  `threads`.

### 4.7 Storing

- **One core.** `ResultStoreCore` holds column lists, duplicate detection, generation
  validation and retention planning. `DuckDBDialect` and `PostgresDialect` provide SQL
  fragments. The existing parametrised contract suite runs both.
- **Guarded transitions.**
  - Completion is `… WHERE id = ? AND status = 'running'`, and zero rows updated is an error.
  - The orphan reconcile merges lineage instead of replacing it.
- **Faster Postgres paths.**
  - Writes use `COPY … FROM STDIN (FORMAT BINARY)`; psycopg 3.3.6 is already locked.
  - The foreign-key check is chunked, and `ANALYZE` runs once per phase.
  - The export path is measured, then moved to `COPY … TO STDOUT`.
- **The file cache.**
  - Content-addressed Arrow IPC with zstd, under the data directory's cache, behind the
    storage interface so the server edition can move it to object storage later.
  - It holds intermediates and persistent structure nodes.
  - Retention removes files no kept result references.
  - The research override `GHSCI_PERSIST_SAMPLE_GRAIN` becomes unnecessary: intermediates are
    always kept, and exported on request.

### 4.8 Tracking

- **Context in every thread.** Every node runs inside `contextvars.copy_context().run`, with
  `task_id` and the node's slug bound. Every log line carries run, project, trace and task
  ids.
- **One `TaskRecord` per node, on completion.** It holds:
  - the node, its kind and its outcome (computed, reused, skipped or failed);
  - the duration and its step phases;
  - rows written;
  - the plan mark and `recompute_reason`;
  - the observed execution class;
  - for structure nodes, the memory used.

  It goes to the JSON log (fields added to the allow-list) and to `task_run_performance`.
  Structure nodes and intermediates are booked to themselves.
- **Lineage per task.** Events use OpenLineage `event_v2` through the client's own file
  transport, with a proper `ParentRunFacet` (workflow → phase → task). Outputs are marked
  reused or computed. The terminal event is emitted after the durable write, and from the
  parent when a worker crashes. Still files only.

### 4.9 Authoring after the rationalization

- **The registry.** `build_builtin_registry()` builds it explicitly, and
  `Registry.validate()` runs at load. It checks that:
  - dependency, `output_of` and `metric_family` targets exist;
  - grains come from one `Grain` enum;
  - a grouped input is finer than its result grain;
  - parameter models forbid extra fields;
  - every input kind is implemented.
- **One `FamilyRow` base with spec defaults,** plus shared input constants.
- **`pt_any` becomes a `Combined` destination.**
- **Rollup category and unit are derived** from the base spec.
- **Copy lives in `indicators/copy`,** outside identity, validated both ways at load.
- **Adding an indicator** is:
  1. a row or an `@indicator`;
  2. its copy, if published;
  3. optionally, a translation.

  Snapshots regenerate with one command.

```python
# builtins/destinations.py: the one row
Destination(key="pharmacy", select=Select("poi", "category", "pharmacy"),
            measures=frozenset({"access", "count"}))
# indicators/copy/access.py: copy only; outside identity
COPY["access_pharmacy"] = Copy(noun="Pharmacies", access_label="Access to a pharmacy")
```

### 4.10 Frameworks and libraries

| Option | Verdict | Why |
|---|---|---|
| Dagster, Prefect | **Reject** | They duplicate what §4.2–4.3 builds in a few hundred lines. They add a daemon and storage, and their identity is weaker: one function, not an import closure. |
| Hamilton | **Reject** | Function-graph only. It would not own pushdown reads, editions or legacy bit-identity. |
| Plugins, YAML indicators | **Reject** | Rejected by the 2026-11-02 review; weaker identity for out-of-tree code. |
| Polars in numeric paths | **Reject** | Parallel sums break exactly-rounded results. Arrow, DuckDB and NumPy cover columnar work. |
| structlog, OpenTelemetry | **Not now** | Stdlib JSON logging with context variables suffices, and §0 rules out a collector. `TaskRecord` phases map one-to-one onto spans if that changes. |
| OpenLineage `event_v2` + client transports | **Adopt** (already a dependency) | Replaces a deprecated module and a hand-rolled emitter. |
| pyarrow end to end; DuckDB `ST_AsWKB`, per-thread cursors; Postgres `COPY BINARY` (psycopg 3) | **Adopt** (already dependencies) | Columns at every boundary. |
| Arrow IPC + zstd for the file cache | **Adopt** (pyarrow) | Fast, typed and memory-mappable; no new dependency. |
| syrupy | **Adopt** (test-only, new) | One-flag snapshot updates instead of hand-pinned counts. |

---

## 5. Safety net (comes first)

- **Committed reference values per methodology.**
  - The bundled Las Palmas project (inputs SHA-pinned) runs per methodology.
  - Per slug: a SHA-256 over the sorted `(source_record_ref, value bits, flag, unit)` rows, the
    count, and sample values for diagnosis.
  - Stored in `tests/fixtures/reference_values/<methodology>.json`, regenerated by
    `make reference-values`, reviewed under CODEOWNERS.
  - `legacy_v4_16` runs on every engine PR; all three run nightly.
  - Keyed by `source_record_ref`, never by feature UUID.
- **Identity soundness gate.**
  - On every PR that touches the value path, the reference project runs at the merge base and
    at the head.
  - It **fails** if a slug's values changed while its key did not, and **reports** keys that
    changed with identical values.
- **Generated catalog snapshots** replace hand-pinned counts. syrupy, one file per family.
- **Catalog-wide invariants on synthetic data:**
  - run twice, same bits;
  - 1 worker equals N workers;
  - values inside range and type;
  - the plan's marks match what the executor did.
- **Deterministic budgets per execution class** (statements, rows materialised, structure
  nodes built), instead of wall time.
- **A test kit** for seeding, deployment and graph builders, plus local registries. Today 76
  files define their own `_seed*` helpers, and 87 sites mutate the global registry.

---

## 6. Invariants kept, and their proof

| Invariant | Proof |
|---|---|
| `legacy_v0`, `legacy_v4_16` values bit-identical at every stage | §5 reference values, compared exactly; the existing rule-by-rule legacy oracles (`tests/unit/test_gtfs_legacy_headway.py`, `test_all_cities_walkability.py`, `test_legacy_network_construction.py`, …) |
| `v1` values change only in S8, in the last bits | §5 reference values exact before and after; S8's regeneration diff reviewed |
| No stale reuse | §5 soundness gate on every value-path PR; generation-bump contract test |
| Routing renumbering moves nothing | `tests/e2e/test_reference_project_layout_parity.py` |
| Atomic publish, upstream binding, resume, cancel | `tests/integration/test_orchestrator.py`, e2e suites, run against `run_phase` |
| Editions agree | `tests/contract/` parametrised suite; indicator certification on both editions |
| Kernels bit-exact against scipy | Hypothesis oracles in `test_leg_cap_kernel.py`, `test_reached_cell_means.py` |

---

## 7. Delivery: eleven stages

**A note on recomputes.** Recomputing is lazy: a project recomputes on its next run, not on
deploy. Stages deployed between two runs of a project cost it one recompute.

| Stage | Content | Recomputes | Numbers move? |
|---|---|---|---|
| **S0** Safety net | §5, plus `build_builtin_registry()` and `Registry.validate()` | none | no |
| **S1** Defects | Completion guard, lineage merge on reconcile, context copied into indicator threads | indicators whose closure includes the edited storage module (all, under today's identity) | no |
| **S2** Scenarios out | Remove scenario paths from planner, resolver, key, stores and the Python arithmetic; data model untouched | all (today's identity) | no |
| **S3** Content key | §4.2: one key; row and audit fingerprints deleted; stored terms; `recompute_reason`; copy and data tables out of identity; storage split by role; `IDENTITY_SCHEMA` | **all, once (key form changes); after this, only what each change touches** | no |
| **S4** Plan and executor | §4.3 and the executor: one graph, plan marks, `run_phase` entry, `Orchestrator` split, `TaskRecord`, impact preview on the plan | engine closures | no |
| **S5** Structure nodes | §4.4: routing, destination fields, intersections, density, origins as nodes; size-aware store; `ComputeBudget` | accessibility closures | no |
| **S6** Reading | §4.5: `InputKind` modules and dialect queries, Arrow and binary WKB, `InputResolver` removed; concurrent reads measured, then adopted or dropped | engine closures | no |
| **S7** Writing and storing | §4.6–4.7: `ResultBatch` only, vectorized tails, file cache for intermediates and persistent structures, `ResultStoreCore`, Postgres `COPY BINARY` | affected closures | no |
| **S8** Reduction | `reduction` rule: `exact` for `v1` | `v1` projects | **`v1` last bits, once** |
| **S9** Lineage per task | §4.8 lineage: `event_v2`, task events, terminal-on-crash, reused/computed outputs | none | no |
| **S10** Authoring | §4.9: `FamilyRow`, shared inputs, `pt_any`, derived metadata, typed methodology, dead surfaces removed, generated docs | affected closures | no |

**Every stage:**
- is a PR, or two for S4, S6 and S7;
- is written test-first;
- passes the full CI, with the soundness gate from S3 on;
- reports before-and-after numbers on Las Palmas and Turin (wall time, peak memory,
  statements).

---

## 8. Success measures

| Measure | Today | Target |
|---|---|---|
| Identity mechanisms per result | 3 + values digest | 1 key (+ values digest as an input version) |
| Indicators recomputed by a log edit in the engine / a loader-only library bump | 202 / 202 | 0 / 0 |
| Indicators recomputed by one methodology rule | 202 | only those that read it |
| Recomputes with a reason, before and after running | 0% | 100% |
| Engine code: identity, caching, resolution, tasks / orchestration | 4,818 / 3,504 lines | at least a third less |
| Places that decide per input kind / derive dependency edges | 5 / 3 | 1 / 1 |
| Shared structures visible to the scheduler and budgeted | 0 of 6 kinds | all |
| Intermediates recomputed for a consumer | on every forced use | never (file cache) |
| Python copies of SQL aggregation | 2 | 0 |
| Ways to run a phase | 2 (subprocess, in-process) | 1 entry, `run_phase` |
| Grid access results written row by row | 9 of 9 | 0 |
| Indicator log lines with run and task ids | 0% | 100% |
| Longest function in the engine | 402 lines | ≤ 150 (node steps ≤ 60) |
| `v1` region values identical across fresh projects | no | yes |
| Files to edit to add a routed destination | 5 + snapshots + counts | 2 + one regeneration command |

Wall-time targets are set from S0's measurements, not promised here.

---

## 9. Risks

| Risk | Mitigation |
|---|---|
| A narrower or cheaper key reuses a stale result | Soundness gate (fails when values move without keys); generation-bump contract test; recording-proxy test for rules read; "never affects values" list asserted by test |
| Removing scenarios removes something a user relies on | Nothing produces a scenario (no API route, no UI) ✔. S2 also deletes the paths' tests, and the reference values must stay exact. |
| Structure nodes change memory peaks | Each node declares an estimate, and the store is bounded. S5 reports peak memory on Turin and London-scale networks before and after. |
| File cache growth | Content-addressed, so it deduplicates. Retention removes unreferenced files; size is reported in the storage-usage admin view. |
| Concurrent DuckDB reads behave differently | S6 measures first and adopts only with evidence. Writes stay serialized. |
| Snapshot diffs approved without reading | CODEOWNERS; regeneration prints per-slug changes. |
| CI time (about 2.5 min and 2 GB per methodology run) | `legacy_v4_16` per PR, the rest nightly; the soundness gate only on value-path PRs. |

---

## 10. Open decisions

1. **Legacy region sums across fresh projects.**
   - Their last bits follow per-project feature ids (F8).
   - **Recommended:** order the `ordered` reduction by `source_record_ref` instead of
     `child_id`. That makes legacy deterministic across projects without moving any value
     beyond today's variation.
   - The alternative is a few-ulp tolerance for those slugs in the reference values.
2. **Persisting structure nodes across runs.** Which ones are worth the disk? Recommended:
   nearest-destination fields and the density pass, decided on S5's measurements.
3. **Postgres default executor workers.** 4 (1.24× on London, about 7% more peak memory) once
   `ComputeBudget` lands, or stay at 1.

---

## Appendix: evidence

**Review reports.** Four read-only reviews of `125e050`:
- authoring and registration;
- planning and execution;
- identity, caching, persistence and lineage;
- tests, quality gates and dependencies.

**Measurements:**
- radon maintainability and cyclomatic complexity;
- pylint `symilar` (10-line minimum, comments, docstrings and imports ignored);
- `git log` churn over 60 days (91 engine commits: 47 features, 21 fixes);
- the reference-project comparison of 2026-10-27 (pyarrow 25 vs 26, and the same version
  twice), which measured F8.

**Checked by hand (✔):**
- the multiplication orders and the `rel=1e-12` assertion;
- the missing completion guard;
- the thread-context loss;
- that nothing produces scenarios;
- that the in-process path is the test seam.
