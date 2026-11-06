# Indicator pipeline redesign (2026-11-06)

**Status:** proposed, for approval. Nothing here is implemented yet.

**Question.** Make the indicator pipeline efficient, modular, easy to extend with new
indicators, easy to maintain and to trace, with one owner for every rule and no
duplication, using current engineering practice and libraries where they earn their place.

**Scope.** Everything between "the indicator phase starts" and "its results are published
and explained":
- planning and scheduling (`src/ghsci/indicators/planner.py`, `src/ghsci/orchestration/`,
  `src/ghsci/workflow/`);
- input resolution and caching (`src/ghsci/indicators/_input_*.py`, `_ephemeral.py`,
  `_artifact_cache.py`);
- kernels' shared machinery (`builtins/_kernels.py`, `_accessibility_core.py`, the numba
  kernels);
- result identity and reuse (`_reuse_key.py`, `_input_fingerprint.py`, `_values_digest.py`,
  `src/ghsci/_code_identity.py`);
- persistence on both editions (`src/ghsci/storage/duckdb/indicator_result.py`,
  `src/ghsci_server/storage_postgres/indicator_result.py`);
- tracking: logs, metrics, lineage;
- the authoring surface where it touches the engine.

**Builds on.** `docs/INDICATOR_MODULARITY_REVIEW_2026-11-02.md` made the *declarations*
modular (one destination registry, one theme vocabulary, generator tables), and that work has
landed. This design does not revisit it, and keeps its "what I would not do" list: no plugin
system, no YAML-defined indicators, no class hierarchy of indicator types, no renaming of
legacy-locked slugs.

**Method.** Superpowers (brainstorm, design, plan, test-first execution):
- The current pipeline was mapped by four read-only reviews (authoring, execution, identity
  and tracking, tests and dependencies), plus measurements (radon complexity, pylint
  duplicate-code, git churn).
- The claims this design rests on were re-checked by hand; they are marked ✔ below.
- The decisions in §0 were taken with the owner before any design work.
- After approval, an implementation plan of small test-first tasks follows, one PR per stage.

---

## TL;DR

- **The arithmetic is in good shape; the machinery around it is not.**
  - Routing, scoring and rollups are shared, kernels are bit-exact against scipy, and a
    whole run's results publish atomically.
  - What hurts is around them: what a result's identity covers, where each rule lives, how
    values travel, and how a run explains itself.
- **The most expensive problem is identity.**
  - Every indicator's cache key hashes 192 shared files, 18 library versions and the whole
    methodology policy.
  - So a log line in `worker.py`, a bump of `osmium` (a loader library) or one changed
    methodology rule recomputes all 202 indicators in every project.
  - Nobody can then say *why* anything was recomputed.
- **The design gives every concern one owner, inside the current engine:**
  - **identity:** each indicator's key covers what that indicator imports, the libraries it
    imports and the methodology rules it reads;
  - **input kinds:** one handler per kind instead of five type switches;
  - **one dependency graph** instead of four, and **one run cache** instead of three;
  - **summation:** one reduction policy, as a methodology rule;
  - **one write path:** Arrow batches;
  - **one result-store core** for both editions;
  - **tracking:** one task record, with the reason for every recompute.
- **Numbers.**
  - `legacy_v0` and `legacy_v4_16` stay bit-identical.
  - `v1` and new code move to exactly-rounded sums, once, in a reviewed step.
- **Delivery.**
  - Nine staged PRs, each green and shippable on its own.
  - Stage 0 adds the safety net the redesign needs: committed values pinned across commits,
    and a gate that proves an identity is never too narrow.
  - Stage 1 narrows identity, so every later stage recomputes only what it touches.
- **Adding an indicator** goes from 6–15 touchpoints (several silent) to **at most three**:
  - a row or `@indicator` in its family module;
  - its copy, if it is published;
  - optionally, a translation.

  Everything else is derived, or checked when the registry loads.

---

## 0. Decisions taken

| Decision | Choice | Consequence |
|---|---|---|
| May results move? | **Legacy bit-identical; `v1` and new code move once** | Reduction becomes a methodology rule (§3, C6). Legacy policies keep today's arithmetic; `v1` adopts exactly-rounded sums in one reviewed step. |
| How does it land? | **Staged PRs** | §5: nine stages, each independently shippable and proven. |
| Recompute cost | **Narrow identity first** | Stage 1 is identity, so later stages and library bumps recompute only what they touch. |
| Tracking ambition | **Logs, metrics and reasons; no new services** | §3, C10: stdlib JSON logs, per-task records, recompute reasons, lineage to files. No OpenTelemetry collector, no lineage server. |
| Approach | **Seams in the current engine** | No new engine beside the old one, no external orchestration framework (§3.4). |

---

## 1. The pipeline today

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

Size and shape:
- 17,555 lines in `src/ghsci/indicators/`; 40,900 lines across indicators, orchestration and
  workflow.
- 202 indicators, 183 of them generated from tables.
- Literal copy-paste is low (0.18% of lines, pylint `symilar`). The duplication that matters
  is structural: parallel switches, parallel tables, two editions, two arithmetic paths.

### 1.1 What works and must stay

| Strength | Where |
|---|---|
| One routing engine, one scoring function, one rollup generator, table-driven families | `builtins/_accessibility_core.py`, `access_scores.score_array`, `_rollups.py`, `_factory.register_from_table` |
| Bit-exact numba searches, with scipy kept as the test oracle; a bit-exact numba `fsum` | `_reach_kernel.py:13-88`, `_leg_cap_kernel.py`; `tests/unit/test_leg_cap_kernel.py`, `test_reached_cell_means.py` |
| Deterministic sums: `math.fsum` grid means, `SUM … ORDER BY child_id` weighted means | `storage/duckdb/indicator_result.py:991-1131` |
| Code identity from the syntax tree, insensitive to docstrings and comments | `_code_identity.py:179-243` |
| Early cutoff on stored values (`values_sha256`); constant-time reuse key that bails safely with a named reason | `_values_digest.py`, `_reuse_key.py:73-104` |
| Scheduling from the *planned* graph; consumers bind only to this run's upstreams; atomic generation publish | `orchestrator.py:1081-1151`, `_input_resolver.py:258-286`, `:838-849` |
| Failure handling: best-effort failure marking that never masks the kernel's error; cooperative cancellation; parent-liveness pipe | `worker.py:515-563`, `orchestration/worker.py:318-330` |
| The methodology policy object: frozen switches, kernels never branch on the version string | `methodology.py:62-498` |
| Allow-listed, redacted JSON logging; exclusive-phase task timings and counters | `observability.py`, `performance.py:24-41` |

### 1.2 Findings

**F1. Identity is far too broad, and it cannot explain itself.**
- Every indicator's key includes a shared core of 192 files:
  - 75 `storage` and 30 `storage_postgres` files;
  - `settings/deployment.py` and `settings/reporting.py`;
  - `performance.py`;
  - the editorial `_metric_labels.py`;
  - every `indicators/*.py` file except `methodology.py`.
- The key also includes 18 library versions, loader-only ones among them (`osmium`,
  `quackosm`, `osmnx`, `gtfs-kit`), and the SHA-256 of the *whole* methodology policy:
  `_input_fingerprint.py:36-107`, `_code_identity.py:37-56,246-260`, `indicators/config.py:44`.
- **Consequence:** editing a log line, bumping a loader library or changing one methodology
  rule recomputes all 202 indicators in every project. The routing producers alone take about
  13 minutes (`_input_fingerprint.py` docstring).
- **No explanation.** Only the key's hash is stored, and retention prunes the previous result
  set after the next publish (`storage/duckdb/indicator_result.py:735-752`). So "why was this
  recomputed?" has no answer.
- **Scattered switches.** Three independent "recompute everything" switches exist
  (`reuse_key_schema: 2`, values-digest `_FORM = 1`, the canonical-source form), with no single
  schema version.

**F2. The engine's extension points are scattered.**
- **Five type switches per input kind.** Every input kind is handled by its own `isinstance`
  switch in the planner (`planner.py:244-267`), resolver (`_input_resolver.py:375-405`), reuse
  key (`_reuse_key.py:179-270`), fingerprint (`_input_fingerprint.py:244-347`) and execution
  class (`execution_class.py:114-186`).
- **Cache-key strings shared by convention.** The resolver and the reuse key share key
  strings that nothing defines centrally (`"digest_features"` at `_input_resolver.py:625` and
  `_reuse_key.py:148`).
- **Dependency edges are derived three ways:** `planner.py:71-79`, `dag.py:41-55`,
  `orchestrator.py:1081-1113`. Four modules each build a DAG on `graphlib`.
- **Three copies of the same cache pattern** (guard plus per-key lock), with three eviction
  behaviours: `_input_cache.py`, `_artifact_cache.py`, `_ephemeral.py`.
- **Two factories for one object.** The `Orchestrator` is built twice
  (`phase_thunks.py:174-213`, `orchestration/worker.py:400-448`), and the catalog is synced
  twice.

**F3. One aggregate, several arithmetics.** ✔
- The weighted mean multiplies in two orders: SQL computes `(value × weight) × multiplier`
  (`storage/duckdb/indicator_result.py:1124`, and the Postgres twin), while the Python
  scenario path computes `value × (weight × multiplier)` (`builtins/_kernels.py:709-717`).
- The test named `test_baseline_sql_and_scenario_python_agree_exactly` asserts `rel=1e-12`
  (`tests/contract/test_aggregate_by_parent_contract.py:701`).
- Sums are done four ways: `math.fsum`, ordered SQL `SUM`, builtin `sum`, and a naive `+=`
  (`grid_accessibility.py:629`, `_kernels.py:453`).
- **Consequence:** region values differ in the last bit between two fresh projects with
  identical inputs, because the summation order follows per-project feature ids
  (`ORDER BY child_id`). This was measured on the reference project: 11–16 region values per
  methodology, at up to 3e-15 relative.

**F4. Hot paths do per-row Python work.**
- **Row-by-row writes for the grid access tail.** All nine grid access indicators build one
  Pydantic row per cell, each with its own lineage dict, so the columnar writer refuses them
  (`grid_accessibility.py:539-672`, `_result_writer.py:57-64`).
- **The null cliff.** One null anywhere sends a whole batch to the row path (`worker.py:495-514`).
- **Repeated geometry decoding.** Geometry travels as hex WKB and is decoded again in each
  kernel call (`grid_accessibility.py:149,252,396`, `_spatial_ops.py:63-114`).
- **A fingerprint nobody reads.** An O(rows) audit fingerprint is computed on every compute
  and read by one test (`worker.py:471-481`).
- **Uncoordinated threads.** Indicator workers × up to 6 numba search threads × DuckDB's own
  threads, sized from `os.cpu_count()` rather than CPU affinity.
- **The statement lock caps parallelism.** DuckDB's process-wide lock bounds the indicator
  pool: Turin goes from 85.7 s at 1 worker to 83.9 s at 8
  (`reports/benchmarks/indicator_workers_20260808.md`).
- **Postgres writes and exports are slow paths.** It writes through `unnest` and an unchunked
  `ANY(...)` foreign-key check, and exports by building Python lists per row
  (`storage_postgres/indicator_result.py:905-987`, `_parquet_stream.py:57-66`).

**F5. Tracking gaps, two of them defects.** ✔
- **Indicator logs lose their context.** The indicator thread pool copies only the request
  principal into its threads (`orchestrator.py:1267-1272`), so indicator log lines carry no
  run, project or trace id, and no task id is bound anywhere.
- **Completion is not status-guarded.** Completing a result set is `UPDATE … WHERE id = ?` in
  both editions (`storage/duckdb/indicator_result.py:408-441`, Postgres `:237-270`), so a late
  failure or cancellation can overwrite a succeeded set.
- **Lineage is run-level only.** It uses the deprecated `openlineage.client.run` module and
  emits no terminal event when a worker crashes (`worker_runner.py:550-582`). The orphan
  reconcile replaces a result's lineage with `{"reason": "orphaned"}`.
- **No per-indicator record.** There is no start/finish log line with a duration. When a
  consumer forces a producer, the producer's time is booked to the consumer
  (`worker.py:604-658`).

**F6. Long functions and twin code.**
- **Large classes and functions:**

  | Class or function | Lines | Complexity |
  |---|---|---|
  | `Orchestrator` (33 constructor arguments) | 1,527 | |
  | `InputResolver` | 1,258 | |
  | `_dispatch` | 402 | 44 |
  | `run_indicator` | 315 | 24 |
  | `_dispatch_indicators` | 296 | 28 |

- **Churn hotspot:** `methodology.py` changed in 26 commits in 60 days.
- **Twin result stores.** The DuckDB and Postgres repositories duplicate their column lists,
  duplicate detection, generation validation and retention SQL.
- **Dead surfaces:** `materializations`, `applies_to`, `computation_kind="derived"` and
  `IndicatorResultInput.weight`. `AssetInput` and `ParameterInput` are accepted by the
  decorator but refused by the planner and the resolver.
- **Doc drift.** Docs 07–11 have drifted from the code: the sequence diagram, the context
  fields and the input shapes.

**F7. The safety net checks routing, not values across commits.**
- The reference parity test compares two runs of the *same* commit
  (`tests/e2e/test_reference_project_layout_parity.py`). A formula change that moves both arms
  passes.
- `legacy_v0` values are effectively unprotected in the repo.
- Nothing is timed in CI.
- Adding one indicator edits 6–15 places. Several are silent:
  - an unimported module never registers;
  - a misspelled dependency makes the indicator silently unschedulable (`planner.py:72-78`);
  - six tests pin catalog counts by hand.

---

## 2. Principles

1. **One owner per rule.** Each decision lives in exactly one module, and the other modules
   ask it. A second copy is a bug.
2. **An identity covers exactly what the result reads.** That means code it imports,
   libraries it imports, methodology rules it reads, its inputs and its parameters. Nothing
   less, which would be stale; nothing more, which would be wasted work.
3. **Values are proven, not trusted.** Every stage is checked against committed values.
   Every narrowing of identity is checked by a gate that fails if values move while keys do
   not.
4. **Columns, not rows, at every boundary.** Arrow in, NumPy in kernels, Arrow out. Rows
   remain a convenience API, not a second pipeline.
5. **Every task explains itself.** It records what it did, how long it took, whether it was
   reused, and why it was recomputed, in the log and in the run record.
6. **No new services, few new libraries.** Each addition must remove more code than it
   brings.
7. **Legacy methodologies are bit-identical.** `v1` and new code move only in the one reviewed
   step decided in §0.

---

## 3. Target design

### 3.1 Shape

```
Authoring   specs + family tables (kept)
            build_builtin_registry() -> Registry.validate()        C12
   |
Plan        DependencyGraph: planner, task DAG, scheduler           C4
   |
Resolve     InputKind handlers, one per kind                        C3
              feasible / resolve / reuse_terms / fingerprint_terms / strategy
            RunCache: one single-flight cache                       C5
   |
Compute     kernel(ctx, inputs) -> ResultBatch (Arrow, nulls ok)    C7
            ctx.reduce: legacy = today's order, v1 = exact          C6
            ComputeBudget: indicator x numba x DuckDB threads       C8
   |
Write       ResultStore core + DuckDB / Postgres dialects           C9
   |
Track       TaskRecord, recompute reasons, lineage v2               C10

Identity = imported code + imported libraries + methodology rules read
         + inputs + params + IDENTITY_SCHEMA                        C2
Orchestration: one factory; IndicatorPhase split out; run_indicator as steps  C11
Safety net: committed reference values, identity soundness gate,
            generated catalog snapshots                             C1
```

### 3.2 Components

#### C1. Safety net (comes first; tests only)

- **Committed reference values per methodology.**
  - Run the bundled Las Palmas reference project, whose inputs are already SHA-pinned.
  - Store, per (methodology, slug): a SHA-256 over the sorted
    `(source_record_ref, value bits, flag, unit)` rows, the row count, and a handful of sample
    values for diagnosis.
  - Keyed by `source_record_ref`, never by feature UUID; the UUID is why the sweep baseline
    died.
  - Files: `tests/fixtures/reference_values/{legacy_v0,legacy_v4_16,v1}.json`.
  - Regenerated by one command, `make reference-values`; diffs are reviewed under CODEOWNERS.
  - `legacy_v4_16` runs on every pipeline PR, as layout parity does today; the other two run
    nightly.
  - **What it closes.** This is the cross-commit check that does not exist today, and it makes
    the `legacy_v0` "byte for byte" claim checkable.
- **Identity soundness gate.**
  - On PRs that touch the value path, run the reference project at the merge base and at the
    head.
  - **Under-invalidation fails the gate:** a slug whose values changed while its key did not.
  - **Over-invalidation is reported, not failed:** a slug whose key changed while its values
    did not.
  - This is what makes narrowing identity (C2) safe.
- **Generated catalog snapshots instead of hand-pinned counts.**
  - One per-slug roster: grain, kind, execution class, resolution strategy, dependencies,
    published family.
  - Regenerated with `syrupy`'s update flag. The 14,227-line baseline is split into one file
    per family.
  - The six hand-pinned count tests are deleted.
- **Determinism and conformance across the whole catalog**, on synthetic data:
  - run twice, same bits;
  - row path equals batch path;
  - 1 worker equals N workers;
  - every value inside its spec's valid range and type.

  This makes the existing claim in `15_TESTING.md:174` true, and covers new indicators
  automatically.
- **Deterministic performance budgets.**
  - Per execution class: database statements, rows materialised, input strategies. These
    counters already exist.
  - They catch O(n) regressions without timing noise on shared runners.
- **A test kit.**
  - One home for seeding helpers, `DeploymentConfig` builders and graph builders.
  - Today 76 test files define their own `_seed*` helpers, and 79 imports reach into other
    test modules.
  - Local registries instead of mutating the global one (87 sites today).

#### C2. Result identity (narrow, explainable, sound)

- **Code: the import closure of what produces the value.** An indicator's code term is the
  import closure (already computed by `import_closure`) of three roots:
  1. its kernel module;
  2. the input-kind handlers it uses (C3);
  3. the value path it runs through (validation, reduction, the storage *read* functions of
     its inputs).

  It is no longer the fixed 192-file shared core.
- **A short, explicit list of modules that never affect values**, each with a reason:
  `observability`, `performance`, `api`, editorial copy, catalog projections,
  `settings/deployment`, `settings/reporting`. A test asserts it.
- **Storage modules split by role,** so that editing bookkeeping SQL (completion, retention,
  reconcile) does not recompute anything:
  - value reads, for example the weighted-mean pushdown;
  - writes;
  - bookkeeping.
- **Libraries: the ones the closure imports.**
  - Third-party top-level imports found in the closure's syntax trees, intersected with the
    tracked list. GEOS and PROJ are added when `shapely` or `pyproj` are among them.
  - A bump of `osmium` no longer recomputes a z-score.
- **Methodology: the rules the indicator reads.**
  - Specs and input handlers declare `reads_methodology=(...)`, and only those rules are hashed.
  - A test runs every kernel under every methodology on synthetic data through a recording
    proxy on `ctx.methodology`, and fails if a kernel reads an undeclared rule. A missing
    declaration therefore cannot produce a stale result.
  - Kernels stop using `getattr(policy, "name", default)` and string defaults; tests get a
    real policy from `resolve_methodology`.
- **Copy is not code.**
  - Publication copy and labels move to `ghsci.indicators.copy` (typed Python records, as
    today).
  - That package is excluded from identity by rule. Load-time validation keeps it
    single-sourced (every published family has copy, no copy without a family).
  - Editing a label no longer recomputes the routing producers.
- **Data tables leave the shared core.** `_rollups.py`, `_params.py` and
  `_accessibility_config.py` become public data modules. They enter only the closures that
  import them.
- **One `IDENTITY_SCHEMA` integer** replaces the three scattered switches.
- **Terms are stored, then diffed.**
  - The worker stores the key's per-term inputs (code digest per module, library versions,
    methodology rules and values, input digests, params digest) in `lineage_json` before
    hashing.
  - Before retention prunes the previous set, the worker diffs the new terms against it and
    records a `recompute_reason`, for example `code: builtins/access_scores.py`,
    `library: numba 0.68.1→0.69.0`, `input: network generation`,
    `methodology: population_density_integer`.
  - The impact preview (`assets/impact.py`) uses the same diff, so "what will update and why"
    becomes exact, not advisory.

#### C3. One handler per input kind

```python
class InputKind(Protocol[I]):
    model: type[I]                        # FeatureInput, ObservationInput, ...
    reads_methodology: tuple[str, ...]
    def feasible(self, spec, alias, inp: I, state) -> Feasibility: ...
    def resolve(self, ctx, alias, inp: I) -> object: ...
    def reuse_terms(self, ctx, alias, inp: I) -> ReuseTerms | Bail: ...
    def fingerprint_terms(self, ctx, alias, inp: I, value) -> bytes: ...
    def strategy(self, inp: I) -> InputStrategy: ...
```

- **Replaces the five switches.** One module per kind under `indicators/inputs/`, each with
  its cache-key constructor. A dispatch table keyed by the input model replaces the five
  switches.
- **A new input kind touches one module.** An unimplemented kind (today `AssetInput` and
  `ParameterInput`) is refused when the registry is validated, not when a run is planned.
- **Payloads stay byte-identical.** The reuse-key and fingerprint payloads must be
  byte-identical to today's. `tests/unit/test_fingerprint_conformance.py` and C1's soundness
  gate prove it.
- **`InputResolver` becomes a thin dispatcher** over the handlers. Its 1,258 lines move into
  them, kind by kind.

#### C4. One dependency graph

- **`ghsci.graph`** wraps `graphlib` once: edges from specs, cycle reporting with the cycle
  path, topological order, ready-set iteration.
- **Its users:** the planner, the task DAG, the scheduler, the loader DAG and the asset graph.
- **Edges are derived once,** from `IndicatorResultInput` declarations, in the registry.

#### C5. One run cache

- **`RunCache[K, V]`:** single-flight per key, values frozen on load, with an eviction policy
  per namespace:
  - none, for inputs;
  - size-aware LRU, for artifacts;
  - lazy thunks, for ephemeral results.
- **Telemetry:** hit, miss, wait, compute time, evictions.
- **No more `id(...)` keys.** Artifact keys are built from input-cache keys and generations,
  which closes today's latent false-hit risk when an artifact cache outlives its input cache.
- **Two re-reads become cached:** `analysed_cell_ids` and the derived street origins.

#### C6. One reduction policy, as a methodology rule

- **The policy.** A new rule `MethodologyPolicy.reduction: Literal["ordered", "exact"]`,
  owned by `indicators/reduce.py`:
  - **`ordered`** (`legacy_v0`, `legacy_v4_16`): today's arithmetic, kept bit-identical and
    moved behind one interface. The SQL ordered `SUM` stays, and the scenario path's existing
    order stays.
  - **`exact`** (`v1` and every new indicator):
    - products always as `(value × weight) × multiplier`;
    - sums always `math.fsum`, exactly rounded and therefore order-independent;
    - pushdown queries return the products per parent, as grid means already do, and the sum
      happens in `reduce.py`.
- **What it fixes.** Under `v1`, region values become identical across fresh projects, and the
  scenario and baseline paths agree bit for bit. The contract test can then assert equality
  instead of `rel=1e-12`.
- **What it changes.** `v1` values move in the last bits, once, with regenerated reference
  values (C1).

#### C7. Arrow end to end: one write path

- **`ResultBatch` is the only thing written.**
  - An Arrow record batch: feature id, numeric/text/JSON value, quality flag, confidence,
    lineage, with nulls as validity bits.
  - `IndicatorResultRow` stays as a builder for hand-written kernels and converts to a batch,
    so validation and writing exist once.
- **Lineage stays the same.** Per-row lineage that varies, such as `connector_distance_m` in
  the grid access tail, becomes a column. The stored `lineage_json` text is produced exactly as
  today, so values digests do not move.
- **The grid access tail is vectorized.** Origins are kept as arrays and the batch is emitted
  directly, removing per-cell Pydantic rows from all nine access grids.
- **Geometry is read once.** It is read as Arrow binary WKB (DuckDB `ST_AsWKB`, Postgres
  `ST_AsBinary`), decoded once per run per feature type, and cached in `RunCache`. That ends
  the hex encode and decode, and the per-row NamedTuples and JSON parsing.
- **The audit row fingerprint is dropped,** or kept behind a debug flag.
- **Vectorized hot loops.** Snapping and network locations become arrays, and the CSR is built
  from the edge table instead of a per-edge loop. The current loops stay as test oracles.

#### C8. One compute budget

- **`ComputeBudget`** owns CPU use. It counts CPUs from `os.sched_getaffinity(0)`, since the
  project pins Python 3.12, and splits them across indicator workers, numba search threads and
  DuckDB `threads`, so their product never exceeds the cores available.
- **Defaults stay as measured:**
  - DuckDB: 1 indicator worker, because the statement lock bounds it.
  - Postgres: a candidate default of 4 workers. 1.24× was measured on London, but peak memory
    rises about 7%, so this ships only after the budget lands.

#### C9. One result store core

- **`ResultStoreCore`** holds what both editions share: column lists, duplicate detection,
  generation validation and retention planning. `DuckDBDialect` and `PostgresDialect` provide
  only SQL fragments. The existing parametrised contract suite runs both.
- **Completion is status-guarded:** `… WHERE id = ? AND status = 'running'`, and zero rows
  updated is an error.
- **The orphan reconcile merges lineage** instead of replacing it.
- **Postgres writes use `COPY … FROM STDIN (FORMAT BINARY)`** (psycopg 3.3.6 is already
  locked), with a chunked foreign-key check, and `ANALYZE` once per phase.
- **The export path is measured first,** then moved to `COPY … TO STDOUT`; ADBC is considered
  only if that is not enough.

#### C10. Tracking: every task explains itself

- **Context in every thread.** Tasks are submitted through `contextvars.copy_context().run`,
  and `task_id` and `indicator_slug` are bound. Every indicator log line then carries run,
  project, trace and task ids.
- **One `indicator_task` record per task, on completion.** It holds:
  - the slug, task id and outcome (computed, reused, skipped or failed);
  - `duration_ms` and the exclusive phases;
  - rows written;
  - the reuse or bail reason, and the `recompute_reason` (C2);
  - the observed execution class;
  - the producers it forced.

  The record goes to the JSON log (fields added to the allow-list) and to
  `task_run_performance`. A forced producer is booked to itself, not to its consumer.
- **Lineage on the current API and complete.**
  - It moves to OpenLineage `event_v2` with the client's own file transport, and a proper
    `ParentRunFacet` (workflow → phase).
  - The terminal event is emitted after the durable write, and also from the parent when a
    worker crashes.
  - Outputs are marked reused or computed.
  - Still files only, with no new service.

#### C11. Orchestration: small parts, one factory

- **One factory:** `build_orchestrator(services: RunServices)`, used by both the in-process
  and the subprocess paths. The catalog is synced once. `RunServices` replaces the
  33-argument constructor.
- **`Orchestrator` splits into four parts:** `RunCoordinator` (prepare, finalize),
  `LoaderPhase`, `IndicatorPhase` (scheduling on `DependencyGraph`) and `Publication`.
- **`run_indicator` becomes a pipeline of steps:** check reuse → resolve → compute →
  validate → persist → record. Each step is a function of about 60 lines or fewer, timed by
  the task record.
- **Resume and cancel behave as today.** The existing tests in
  `tests/integration/test_orchestrator.py` are the proof.

#### C12. Authoring: three touchpoints, checked at load

- **The registry is built explicitly.** `build_builtin_registry()` returns a fresh registry
  from one module list. The global registry stays as a facade. Tests use local registries.
- **`Registry.validate()` runs when the registry loads.** It checks that:
  - dependency, `output_of` and `metric_family` targets exist;
  - grains come from one `Grain` enum;
  - a grouped input is finer than its result grain;
  - parameter models forbid extra fields;
  - no input kind is unimplemented.

  A misspelled dependency becomes a load error instead of a silently unschedulable indicator.
- **One `FamilyRow` base with spec defaults,** plus shared input constants (`NETWORK`,
  `GRID_CELLS`, `SAMPLE_POINTS`, `POPULATION(...)`). This replaces four row types and a raw
  tuple, and repeated keyword blocks.
- **`pt_any` becomes a `Combined` destination,** removing its special cases in four modules.
- **Rollup category and unit are derived** from the base spec, with no name-string surgery.
- **The methodology version list is single-sourced.** `legacy_v4_16` is declared as
  `replace(legacy_v0, …)`, and the Svelte types are generated from `MethodologyVersion`.
- **Dead surfaces are removed:** `materializations`, `applies_to`, `derived`, `weight`, and
  `AssetInput`/`ParameterInput` until there is a use.
- **Docs that restate code are generated or tested:** catalog counts, module map, context
  fields.
- **After C12, adding an indicator is:**
  1. a row or an `@indicator` in its family module;
  2. its copy in `indicators/copy`, if published;
  3. optionally, a translation.

  Snapshots regenerate with one command.

### 3.3 What a new indicator looks like after C12

```python
# builtins/access_scores.py: unchanged shape, nothing else to edit
ROUTED: tuple[Destination, ...] = (
    ...,
    Destination(key="pharmacy", select=Select("poi", "category", "pharmacy"),
                measures=frozenset({"access", "count"})),
)
```
```python
# indicators/copy/access.py: copy only; outside identity
COPY["access_pharmacy"] = Copy(noun="Pharmacies", access_label="Access to a pharmacy")
```

From these two rows the following are generated and validated at load: the distance
producer, sample-point score, grid score, regional share, custom-area twins, counts and
densities.

### 3.4 Frameworks and libraries

| Option | Verdict | Why |
|---|---|---|
| Dagster, Prefect | **Reject** | They duplicate the asset engine this code already has: code-version keys, early cutoff, lineage. They add a daemon and its own storage, and clash with the subprocess worker and DuckDB lock model. |
| Hamilton | **Reject** | It would replace the IDL and resolver, whose value is SQL pushdown. |
| pluggy / entry-point plugins, YAML indicators | **Reject** | Already rejected by the 2026-11-02 review. Out-of-tree kernels would get a weaker identity. |
| Polars in numeric paths | **Reject** | Parallel sums break exactly-rounded results. Arrow, DuckDB and NumPy already cover columnar work. |
| structlog | **Reject** | The stdlib JSON logging with context variables already does this. C10 fixes how context propagates, not the formatter. |
| OpenTelemetry | **Not now** | Decided in §0. The task record keeps the same phases, so adding spans later is a thin adapter. |
| OpenLineage `event_v2` and built-in transports | **Adopt** (already a dependency) | Replaces a deprecated module and the hand-rolled emitter. |
| pyarrow end to end, DuckDB `ST_AsWKB`, Postgres `COPY BINARY` (psycopg 3) | **Adopt** (already dependencies) | Removes per-row Python work at every boundary. |
| syrupy | **Adopt** (test-only, new) | Snapshot updates with one flag, replacing hand-pinned counts and `__main__` baseline regeneration. |
| Python `graphlib`, `contextvars`, `math.fsum` | **Keep** | Each is wrapped once (C4, C10, C6) instead of being used ad hoc. |

---

## 4. Invariants kept, and their proof

| Invariant | Proof |
|---|---|
| `legacy_v0`, `legacy_v4_16` values bit-identical at every stage | C1 reference values for both, compared exactly; the existing rule-by-rule legacy oracles (`tests/unit/test_gtfs_legacy_headway.py`, `test_all_cities_walkability.py`, `test_legacy_network_construction.py`, …) |
| `v1` values change only in stage S4, and only in the last bits | C1 reference values: exact before and after S4; S4's regeneration diff reviewed |
| No stale reuse: a changed value always comes with a changed key | C1 identity soundness gate on every value-path PR |
| Reuse-key and fingerprint payloads stable through refactors | `test_fingerprint_conformance.py`, `test_semantic_code_identity.py`, `test_reuse_key.py` |
| Routing renumbering moves nothing | the existing layout-parity test |
| Planned-graph scheduling, upstream binding, atomic publish, resume and cancel | `tests/integration/test_orchestrator.py`, `tests/e2e/test_*` (unchanged) |
| Both editions agree | the parametrised contract suite (`tests/contract/`), and indicator certification on both editions |
| Kernels bit-exact against scipy | the Hypothesis oracles in `test_leg_cap_kernel.py`, `test_reached_cell_means.py` |

---

## 5. Delivery: nine stages

**A note on recomputes.** Recomputing is lazy: a project recomputes on its next run, not on
deploy. Several stages deployed between two runs of a project cost that project one
recompute. The order below is chosen for risk, and so that S1 makes every later stage cheaper.

| Stage | Content | Recomputes | Numbers move? | Proof |
|---|---|---|---|---|
| **S0** Safety net | C1: reference values per methodology, soundness gate, generated snapshots, catalog-wide invariants, test kit, deterministic budgets; `build_builtin_registry()` and `Registry.validate()` (C12, first part) | none (tests and load-time checks) | no | the new checks pass on `main` |
| **S1** Identity | C2: closure-scoped code and libraries, declared methodology reads, copy out of identity, data tables out of the shared core, storage modules split by role, `IDENTITY_SCHEMA`, stored terms, `recompute_reason` | **one full recompute** (key form changes) | no | soundness gate; reference values exact; new identity conformance tests |
| **S2** Defects | C9 completion guard, lineage merge on reconcile; C10 context propagation | only modules in their closures | no | new failing-first tests for each defect |
| **S3** Engine seams | C3 input-kind handlers, C4 one graph, C5 one cache, C11 orchestration split and factory | indicators whose closure changed | no | payload conformance; soundness gate; orchestrator integration tests |
| **S4** Reduction | C6: `reduction` rule; `exact` for `v1` | `v1` projects | **`v1` last bits, once** | `legacy_*` reference values exact; `v1` regeneration reviewed; scenario equals baseline, asserted exactly |
| **S5** Columns | C7: `ResultBatch` only, nulls in the batch path, grid tail vectorized, binary WKB, audit fingerprint dropped, vectorized snapping and CSR; C8 compute budget | affected closures | no | reference values exact; budgets (statements, rows materialised); Turin and Las Palmas timings before and after |
| **S6** Result store | C9: `ResultStoreCore` and dialects; Postgres `COPY BINARY`, chunked FK check, `ANALYZE` once per phase | none (writes are outside identity after S1) | no | contract suite on both editions; Postgres certification |
| **S7** Tracking | C10: task record, forced-producer attribution, lineage `event_v2`, terminal-on-crash, reused/computed outputs | none | no | lineage tests extended to crash paths; log-record tests |
| **S8** Authoring | C12 rest: `FamilyRow`, shared inputs, `pt_any` as `Combined`, derived rollup metadata, typed methodology access, dead surfaces removed, docs | affected closures | no | catalog snapshots identical except intended fields; reference values exact |

Each stage is a PR (S3, S5 and S8 may each be two), written test-first. Each passes the full
CI, including the identity soundness gate from S1 on.

---

## 6. Success measures

| Measure | Today | Target |
|---|---|---|
| Indicators recomputed by a log-line edit in `worker.py` | 202 | 0 |
| Indicators recomputed by a bump of a loader-only library (`osmium`) | 202 | 0 |
| Indicators recomputed by changing one methodology rule | 202 | only those that read it |
| Recomputes with a recorded reason | 0% | 100% |
| Files to edit to add a routed destination with access and counts | 5 + snapshots + counts | 2 (row, copy) + one regeneration command |
| Silent failure modes when adding an indicator | unimported module, misspelled dependency, module lists | none: load-time validation |
| Places that switch on input kind | 5 | 1 dispatch table |
| DAG builders / single-flight caches / weighted-mean implementations | 4 / 3 / 3 | 1 / 1 / 1 per reduction rule |
| Grid access results written row by row | 9 of 9 | 0 |
| Indicator log lines carrying run and task ids | 0% | 100% |
| Longest function in the pipeline | 402 lines | ≤ 150 (≤ 60 in the indicator task) |
| `v1` region values identical across fresh projects | no | yes |
| Value regressions caught across commits | none | every methodology (`legacy_v4_16` per PR, all nightly) |

Performance targets are set from S0's measurements, not promised here. S5 reports wall time,
peak memory and statement counts on Las Palmas and Turin, before and after.

---

## 7. Risks

| Risk | Mitigation |
|---|---|
| Narrower identity reuses a stale result (under-invalidation) | The soundness gate (C1) fails any PR where values move without their key; the recording-proxy test for methodology reads; the "never affects values" list asserted by test |
| A refactor changes reuse-key or fingerprint payload bytes and recomputes everything | Payload conformance tests pin the bytes; S3 lands handler by handler |
| Snapshot diffs approved without reading | CODEOWNERS on `tests/fixtures/reference_values/`; the regeneration prints per-slug changes, not a blob |
| CI time: the reference project costs about 2.5 min and 2 GB per methodology | `legacy_v4_16` per PR (as today), the rest nightly; the soundness gate only on PRs that touch the value path |
| `v1` last-bit change confuses users comparing runs | S4 is announced in the CHANGELOG as a one-time last-digit change under `v1` only |
| Long tail of doc drift | Generated or tested docs (C12), instead of prose restating code |

---

## 8. Open decisions

1. **Legacy region sums across fresh projects.**
   - Today their last bits depend on per-project feature ids (F3), so the C1 reference values
     would have to compare legacy region slugs with a tolerance of a few ulps.
   - **Recommended:** order the `ordered` reduction by `source_record_ref` instead of
     `child_id`. That makes legacy deterministic across projects without moving any value
     beyond today's existing variation. The alternative is to accept tolerance for those slugs.
2. **Postgres default indicator workers:** 4 (1.24× on London, about 7% more peak memory)
   after C8 lands, or stay at 1.
3. **`AssetInput` and `ParameterInput`:** remove them (recommended, as nothing uses them), or
   implement them as input handlers in S3.

---

## Appendix: evidence

The four review reports behind §1 were produced on `125e050`:
- authoring and registration;
- planning and execution;
- identity, caching, persistence and lineage;
- tests, quality gates and dependencies.

The measurements:
- radon maintainability and cyclomatic complexity;
- pylint `symilar` (10-line minimum, comments, docstrings and imports ignored);
- `git log` churn over 60 days (91 pipeline commits: 47 features, 21 fixes);
- the reference-project comparison of 2026-10-27 (pyarrow 25 vs 26, and the same version
  twice), which measured F3.

Claims re-checked by hand are marked ✔ in §1.2.
