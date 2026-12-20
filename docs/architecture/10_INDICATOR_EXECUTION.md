# Indicator Execution

This document defines how an indicator runs end-to-end: how the planner builds work, how the worker resolves inputs and persists results, and what contract the compute kernel must honour. The split between **worker** (imperative shell) and **kernel** (functional core) is the load-bearing seam: it is what keeps indicator code testable, backend-neutral, and free of canonical I/O.

For authoring, see [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md). For catalog sync and validation surfaces, see [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md). For canonical tables, see [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md).

## End-to-end run

```mermaid
sequenceDiagram
    participant Client as Client / API
    participant Planner
    participant Worker
    participant Repos as Repository ports
    participant Kernel
    participant DB as Project spatial DB
    participant Mat as Materializer (lazy)

    Client->>Planner: request indicator (slug, params)
    Planner->>Repos: read indicator_definition + indicator_input
    Planner->>Repos: probe input availability (features, observations, upstream result_sets)
    Planner->>Planner: compute input_fingerprint
    Planner->>Repos: lookup existing result_set with same fingerprint
    alt fingerprint hit (succeeded)
        Planner-->>Client: reuse existing result_set
    else fingerprint miss or stale
        Planner->>Worker: schedule job (slug, params, fingerprint, plan)
        Worker->>Repos: open storage session
        Worker->>Repos: resolve typed inputs
        Worker->>DB: insert indicator_result_set (status=running)
        Worker->>Kernel: invoke (ctx, inputs, params)
        Kernel-->>Worker: Iterable[IndicatorResultRow]
        Worker->>DB: store the values: indicator_result rows, or a grid layer
        Worker->>DB: update result_set (status=succeeded)
        Worker-->>Client: result_set id
    end

    Client->>Mat: request materialization (e.g. MVT)
    Mat->>Repos: read the result's values
    Mat->>DB: register file_asset (role=materialization)
    Mat-->>Client: artifact pointer
```

## How indicator execution is triggered

An indicator computation is triggered as part of a project apply: the orchestrator (see `12_ORCHESTRATION.md`) creates one `indicator_compute` task per indicator request, and at task dispatch time invokes the planner described below. Direct API calls to compute a single indicator outside an apply are also supported but go through the same planner → worker → kernel path; the orchestrator just creates a single-task `indicator_computation` run for those cases.

The planner therefore does not own scheduling or concurrency — those belong to the orchestrator. The planner owns only the metadata work: DAG-of-canonical-inputs resolution and fingerprint computation for one indicator request.

## Planner contract

The planner is **pure metadata work**. It reads the catalog and the project state through repository ports; it never invokes a kernel and never writes canonical results.

Inputs: `(target_slug, parameter_overrides, project_state)`.

Outputs: an execution DAG. Each node carries:

- `indicator_slug`
- resolved `parameters` (decorator defaults + config-snapshot overrides + caller overrides, validated against the parameter JSON Schema)
- `input_fingerprint` (definition in [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md))
- the resolved typed input plan (per alias: kind, source identity, `valid_at`)
- a `staleness` decision: `reuse` | `recompute` | `block` - `reuse` — an existing `indicator_result_set` with `status='succeeded'` and matching `input_fingerprint` is current. - `recompute` — no matching successful result_set, or the values of upstream dependencies have moved. - `block` — a plan-time validation surface (see [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md)) failed.

DAG edges come from `indicator_dependency`. The planner schedules upstream nodes first; an upstream `recompute` forces a fingerprint recheck on its consumers, which recompute only when the values it stored differ from those they were computed from (early cutoff: a consumer is keyed on its upstream's `values_sha256`, or on its layer's digest on the grid, see [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md), "Idempotency at task dispatch").

The planner must:

- **Read only.** Use `IndicatorCatalogRepository`, `FeatureRepository`, `ObservationRepository`, `IndicatorResultRepository`, `FileAssetRepository` (read methods only).
- **Be deterministic.** Same registry state + same project state + same request → same DAG and same fingerprints.
- **Refuse cycles.** Cycles are rejected at sync-time, but the planner defends in depth and rejects them with a planner-error response.
- **Not invoke kernels.** Even for "trivial" derived metrics; the worker is the only invocation path.
- **Satisfy a required upstream result only from this run.** A required `IndicatorResultInput` is satisfiable only by a producer scheduled in the same run. A prior result set is not a satisfaction path: the worker binds every consumer to the sets its upstreams produced in its own run, so a producer that cannot run now leaves its consumers nothing to read.
- **Honor `indicators.display` `off` inside feasibility.** Every slug of a switched-off metric (and every unpublished step whose readers are all off) never schedules, and it is not a satisfaction path for dependents: an indicator that *requires* it cascades out of the run; one whose input on it is *optional* stays schedulable and resolves that input to the absent-fallback at compute time (never the disabled slug's frozen prior result_set).

## Worker contract (imperative shell)

The worker is the only layer that performs canonical I/O. It is the imperative shell around a pure kernel core.

Per node in the plan, the worker executes:

1. **Open a storage session** via the storage manager.
2. **Resolve typed inputs** through repository ports: - full `FeatureInput` → `FeatureRepository.list_current_features(...)`; `projection="ids"` → `list_current_feature_ids(...)`; `projection="spatial"` → `list_current_spatial_features(...)`; `aggregation="count"` → `FeatureRelationshipRepository.count_current_children_by_parent(...)` - `ObservationInput` → `ObservationRepository.list_current_observations(...)` - `IndicatorResultInput` → `IndicatorResultRepository.list_values_for_set(...)` / `aggregate_by_parent(...)` (or the current view) - `AssetInput` → `FileAssetRepository.get(...)` - `ParameterInput` → already resolved by the planner The result is a typed `Inputs` object indexed by `input_alias`.

**`grouped_by` resolution.** When an `IndicatorResultInput` or `ObservationInput` declares `grouped_by=<parent_feature_type_slug>`, the worker performs an additional step:
   1. Read the underlying child rows as above (with `scenario_id` flowing through).
   2. Determine whether the requested grouping is **direct** (the child's `feature_type.parent_type_slug` matches `grouped_by`) or **transitive** (an ancestor type beyond the immediate parent).
   3. For direct grouping: read current relationship rows from `FeatureRelationshipRepository.list_relationships_by_kind( relationship_kind="spatial_containment", child_type_slug=…, scenario_id=ctx.scenario_id)`. Transitive grouping is not supported: the resolver rejects a `grouped_by` that is not the child type's direct parent.
   4. Join to produce `dict[parent_feature_id, list[ChildRow]]`.
   5. Hand the kernel the grouped structure. The kernel iterates over groups and produces one result row per parent feature.

The `input_fingerprint` automatically captures relationship state because the relationship rows flow through repository reads, whose lineage IDs are part of the fingerprint composition (see `06_CANONICAL_DATA_MODEL.md`, "`input_fingerprint` definition"). Changing relationships (e.g. a new sample-point loader run that rewrites containment, or a scenario that adds points under `scenario_id`) invalidates downstream cross-grain aggregation indicators automatically.
3. **Build the `IndicatorContext`** (see "Context shape" below).
4. **Open the result set**: insert one row in `indicator_result_set` with `status='running'`, the planned `input_fingerprint`, the resolved `parameters_json`, the `config_snapshot_id`, the `code_version`, and a `lineage_json` blob recording the resolved inputs. Every result set, `legacy_v0`'s included and whatever state it ends in, also records in `lineage_json` the rules and the software it was computed with: `methodology` (the version, a `label`, the SHA-256 of the whole policy as `policy_sha256`, and for `legacy_v4_16` its `sub_version`, the count of rules aligned with legacy, shown as "25 of 38 aligned") and `software` (`_code_identity.software_versions`: each library the code identity hashes, then the EPSG registry, typst, tippecanoe and DuckDB's spatial extension with its PROJ, GDAL and GEOS, `"unknown"` for any it cannot read). Neither is in `parameters_json` or any fingerprint, so neither moves a cache key. A methodology's version name alone does not identify its rules, which change under it at each parity step; the digest does.
5. **Invoke the kernel**: `kernel(ctx, inputs, params) → Iterable[IndicatorResultRow]`.
6. **Write results** through the repository's row or columnar path. Small, sparse,
   nullable, or heterogeneous outputs use `IndicatorResultRow`; large homogeneous
   numeric/integer outputs use `IndicatorResultBatch` and Arrow-backed
   `INSERT ... SELECT`. The worker automatically adapts large uniform row output
   where possible. Both paths enforce the value-column-union invariant in
   `06_CANONICAL_DATA_MODEL.md`, validate every `feature_id` against
   `curated.feature` (app-layer FK), and commit atomically. The normative
   selection and performance rules are in
   [`24_INDICATOR_PERFORMANCE.md`](24_INDICATOR_PERFORMANCE.md).
7. **Close the result set** via
   `IndicatorResultRepository.complete_result_set(...)`: update to
   `status='succeeded'` and record `completed_at`. The set remains a private,
   immutable build record. A result on the grid is written to its raster file first,
   and this update records the file's digest (ADR 0028), which every consumer is
   keyed on. For any other, `lineage_json` records `values_sha256`, the
   digest of the rows just stored (`_values_digest.result_values_digest`), which
   every consumer of the set is keyed on; a compute intermediate, which stores
   no rows, records the digest of the rows it would have stored.
8. **Optionally trigger materializers** declared in `materializations_json`. V1 is lazy-on-request only — see "Materialization" below.

After every scheduled indicator task succeeds, the orchestrator collects the
exact result-set IDs (including valid reused/resumed sets) and calls
`publish_generation(...)`. That transaction publishes the complete manifest at
once. Value-carrying tiles and snapshots are built only after this commit. Any
task failure, cancellation, or publication validation error leaves the previous
generation serving unchanged, with one exception: after a task failure, what
succeeded is published when no result of the current grid is served (ADR 0028,
decision 6).

**Crash recovery.** Durable workflow task rows retain their typed output
references when projected into executor progress and serialized to a replacement
worker. Replanning preserves those completed rows, including their attempts and
result-set identities. The orchestrator validates and adopts each completed
indicator result instead of dispatching its task again. For a rowless compute
intermediate, adoption installs the same lazy reconstruction hook used by the
duplicate-run guard: values are rebuilt only if an unfinished consumer needs
them, without task transitions or result-set writes. Reconstruction uses that
producer's frozen parameters, methodology, and in-run upstream result bindings;
it does not select a newer upstream result set.

If any step after the result-set insert fails, the worker:

- catches the exception,
- records the error on the result set,
- transitions to `status='failed'`,
- ensures **no partial result rows are persisted** (the bulk write must be atomic, or be rolled back on failure).

The worker is also responsible for cancellation: a cancellation signal transitions a `running` result set to `status='cancelled'` and rolls back in-flight bulk writes.

### Context shape

The kernel receives an `IndicatorContext` (`src/ghsci/indicators/idl.py`) with exactly these fields:

- `project_id`, `task_id`, `result_set_id`, `indicator_slug`.
- `code_version`, `config_snapshot_id`, `scenario_id` (`None` for baseline runs).
- `network_mode` (`walking`/`cycling`/`driving`; `None` for pre-mode runs) — the travel-mode run dimension, a sibling of `scenario_id`. Exposed for lineage/labelling only; like `scenario_id`, kernels must **not** branch on it.
- `work_dir`, `artifacts_dir` (per-task scratch paths).

The context **does not** expose repository ports, a logger, a cancellation token, or the resolved `params` — those are not on the v1 model. The kernel is not allowed to call repositories directly; that is the worker's job. If a kernel needs data, it must come through the typed `inputs` object (and the resolved params), which the worker passes when invoking the kernel — `kernel(ctx, inputs, params)`. Cancellation is handled by the worker (it transitions a `running` result set to `cancelled`), not via a token on the context.

## Compute kernel contract (functional core)

Signature:

```text
kernel(ctx: IndicatorContext, inputs: Inputs, params: Params) -> Iterable[IndicatorResultRow]
```

Where:

- `inputs` is a typed object with one attribute per `input_alias` declared by the decorator. Each attribute has a stable shape per `input_kind`: - `feature` → an iterable / DataFrame / GeoDataFrame of feature rows with `feature_id`, `geometry`, and metadata. - `observation` → an iterable / DataFrame of observation rows with `feature_id`, value, unit, `valid_at`, lineage. - `indicator_result` → an iterable / DataFrame of upstream result rows keyed by `feature_id`. - `asset` → a `FileAssetHandle` (path, format, CRS metadata) — read-only. - `parameter` → the resolved parameter value.
- `params` carries the resolved, validated parameters (decorator defaults merged with config and caller overrides).
- `IndicatorResultRow` is the typed sparse/heterogeneous shape:
  `(feature_id, value, quality_flag, confidence, lineage)`.
- `IndicatorResultBatch` is the typed dense numeric/integer shape: aligned
  feature-ID and value arrays plus shared quality, confidence, and lineage.
  The worker assigns either shape to the same durable `indicator_result` value
  columns, or to a grid layer, which keeps the value and its quality flag, and no
  confidence or lineage of its own.

Kernel rules:

- **No canonical I/O.** The kernel must not import `duckdb` for project DB reads or writes, must not call repository ports, must not read or write `curated.*` or `serving.*`, and must not register file assets. Anything durable is the worker's job.
- **No file system writes outside `ctx.work_dir` / `ctx.artifacts_dir`.** Scratch files are allowed; anything else is a bug.
- **Pure-ish.** Determinism is expected (same inputs + same params → same result rows). Non-determinism (random sampling, tie-breaking) must be parameterized so the planner's fingerprint captures it.
- **Scale-appropriate.** Kernels return `Iterable[IndicatorResultRow]` for
  sparse or heterogeneous data and `IndicatorResultBatch` for large homogeneous
  numeric/integer data. See `24_INDICATOR_PERFORMANCE.md`.
- **No cross-indicator imports.** A derived/composite indicator declares its upstream via `IndicatorResultInput`, never via `import` of another indicator module's kernel.

This contract is what makes indicator code portable across DuckDB and a later PostgreSQL backend without rewriting kernels: the kernel never sees a backend.

## Materialization (v1 minimal)

Materializations declared in the decorator (`geojson`, `mvt`, `cog`, `geoparquet`, …) are *post-write projections* of canonical results. They are not the durable result and never replace it.

V1 posture:

- **Lazy-on-request only.** A materializer runs when a client asks for that output (e.g. an MVT tile request, a download endpoint hit). The worker does not eagerly materialize at result-set close.
- Materialized files are registered in `catalog.file_asset` with `role='materialization'` and lineage pointing to the originating `indicator_result_set.id`.
- A second request for the same materialization with the same upstream `result_set_id` returns the registered asset (cache hit).
- Eager triggering and per-materialization `trigger: eager|lazy` flags are deferred (see the v1/v2 line in `07_INDICATOR_ARCHITECTURE.md`).

Allowed materialization kinds in v1: `geojson`, `mvt`, `cog`, `geoparquet`, `csv`. Each kind has an implementation behind a small materializer interface; the implementation reads canonical rows through the `IndicatorResultRepository` and writes a file under the project's `data/materializations/` tree per [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), "Materialization formats". The `mvt` kind produces a **PMTiles** archive (single-file MVT pyramid) — the tile API endpoint range-reads from it by `(z, x, y)`. The materializer never reads `serving.*` views or backend-specific SQL.

### Materializer interface

Every materialization kind is implemented as a `Materializer`:

```text
class Materializer:
    kind: Literal["geojson", "mvt", "cog", "geoparquet", "csv"]

    def materialize(
        self,
        result_set_id: str,
        result_repo: IndicatorResultRepository,
        asset_repo: FileAssetRepository,
        ctx: MaterializationContext,
    ) -> FileAssetHandle: ...
```

Rules:

- One module per kind under `src/ghsci/indicators/materializers/` (target layout; the materializer machinery is not built in v1 — materialization is lazy-on-request).
- A registry maps `kind → Materializer` instance; `materializations` declared on `@indicator` must reference registered kinds (sync enforces).
- Materializers write under `ctx.work_dir` and register the final file via `asset_repo` with `role='materialization'`, `metadata_json` containing the source `indicator_result_set.id` and the materializer kind+version.
- Materializers never read `serving.*` directly and never invoke the kernel.
- Adding a new materialization kind is one PR: a new module + registry entry + a unit test. No catalog migration.

## Observability and lineage events

Every result_set state transition emits a structured log entry; per-task **OpenLineage events** are a reserved v1.x slice (not yet implemented) so that external tooling (lineage UIs, audit dashboards, alerting) can observe indicator runs at task granularity. The run-level OpenLineage event from [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md) is always emitted; structured logs are always emitted regardless of OpenLineage config.

When per-task OpenLineage emission is enabled, the events fire at three points:

| Event | Trigger | OpenLineage `eventType` |
|---|---|---|
| `START` | Worker has opened the result_set with `status='running'`. | `START` |
| `COMPLETE` | Worker has bulk-written rows and updated to `status='succeeded'`. | `COMPLETE` |
| `FAIL` | Worker transitioned to `status='failed'` or `cancelled`. | `FAIL` (`ABORT` for cancellations) |

Each event carries:

- `run.runId` = `indicator_result_set.id`.
- `job.namespace` = the project ID; `job.name` = the indicator slug.
- `inputs` = one dataset per resolved typed input, keyed by `input_alias`, with `namespace = "ghsci"` and `name` derived from feature_type / attribute_key / upstream result_set id.
- `outputs` = one dataset for `indicator_result_set.id` plus one per registered materialization (added at lazy-materialization time).
- Custom facets: - `ghsci.fingerprint` — the input fingerprint. - `ghsci.codeVersion` — the indicator's `version` label. - `ghsci.configSnapshotId`. - `ghsci.qualityCounts` (on COMPLETE) — counts of result rows by `quality_flag`.

Structured logs accompany every event with stable keys: `indicator_slug`, `result_set_id`, `input_fingerprint`, `code_version`, `project_id`, `run_id`, `status`. Log lines without these keys are a bug.

The transport (HTTP collector, file emitter, no-op) is a configuration concern of the storage manager, not the worker. V1 default is a file emitter under `<storage.data_dir>/logs/openlineage/`; production deployments can swap in an HTTP transport without changing indicator code.

## Failure semantics

| Failure | Result-set status | Result rows | Recovery |
|---|---|---|---|
| Decorator-time error | n/a (fails at server start) | n/a | fix code, restart |
| Sync-time error | n/a (no result_set yet) | n/a | fix indicator, re-sync |
| Plan-time error | none created | none | fix request or project state |
| Worker pre-kernel error (e.g. input resolution) | `failed` if the result_set was already opened; else not created | none | fix project state, re-request |
| Kernel exception | `failed` | none persisted (bulk write never ran or was rolled back) | retry or fix kernel |
| Repository write error during bulk insert | `failed`, with error recorded | none (atomic rollback) | retry; investigate backend |
| Cancellation | `cancelled` | none | re-request when ready |
| Upstream indicator failed/skipped in the same run | task `skipped`, no result_set opened | none | next successful run heals |

**In-run dependency skip cascade (run-scoped consistency).** A failed indicator blocks every indicator that reads it via `IndicatorResultInput` — required *and* optional — transitively within the run: the consumer's task is marked `skipped` instead of resolving `find_current_succeeded_result_set` to the *previous* run's result_set and landing a "succeeded" composite that mixes data epochs. (A *not-scheduled* optional dependency — e.g. the GTFS score in a no-GTFS project — still resolves to the absent-fallback container; only scheduled-and-failed blocks.) The same invariant is enforced at the resolver itself: `InputResolver.resolve` receives `unavailable_upstreams` (project-disabled slugs ∪ slugs failed so far in the run) and refuses to serve their result_sets — empty fallback for optional inputs, hard error for required ones — so the guarantee holds for any dispatcher, including direct worker invocations.

Retries are idempotent at the level of `(slug, params, input_fingerprint)`: the planner reuses an existing `succeeded` result_set if the fingerprint matches, and a new attempt creates a new `result_set` row (a `failed`/`cancelled` set is never reopened in place).

### Retry posture (v1)

V1 has **no automatic retries.** Failed and cancelled result sets are re-requestable manually (re-issue the indicator request via the API). This is intentional — automatic retry policies require a richer scheduler than v1 ships, and "silent retries hiding a real bug" is a worse failure mode than a visible failed result set.

The duplicate-run guard (see `06_CANONICAL_DATA_MODEL.md`) ensures a manual re-request after a failure does not race with a still-`running` set.

Automatic retry policies (per-indicator, with backoff and max-attempts) are on the v2 line in `07_INDICATOR_ARCHITECTURE.md`. Until then, integrators must not assume "request will eventually succeed if I just keep waiting."

## Scenario context (v1 active)

The scenario data model + worker plumbing are implemented in v1 (the authoring/compare API is parked — see [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md) "Status"). The kernel contract remains scenario-blind — the worker absorbs all scenario plumbing through repository reads.

How `scenario_id` flows through a run:

1. **Request.** `POST /api/v1/projects/{id}/workflow-runs` declares an optional `scenario_id` but refuses one in this release (the scenario surface is parked); below the API, the orchestrator stamps the `scenario_id` it is constructed with on the `runs.scenario_id` field at run creation time.
2. **Planner.** Reads `scenario_id` from the run. Resolves any scenario-level parameter overrides (from `catalog.scenario` plus the project config snapshot). Includes `scenario_id` in `input_fingerprint` composition (see `06_CANONICAL_DATA_MODEL.md`), so two runs against different scenarios never collide on cache reuse.
3. **Worker.** Passes `scenario_id` to every repository read. The repositories apply the scenario overlay automatically — resolving the ancestor chain via `ScenarioRepository.resolve_ancestor_chain`, unioning baseline with scenario adds, filtering removes, applying overrides — and return the unified view. Application code never composes overlays manually.
4. **Result set.** The worker stamps `scenario_id` on the `indicator_result_set` row it opens. The duplicate-run guard composite key includes `scenario_id`.
5. **Kernel.** **Receives the unified input view**, the same shape as a baseline run. The kernel does not branch on scenario state; reading `ctx.scenario_id` inside the kernel is an authoring anti-pattern (see `08_INDICATOR_AUTHORING.md`).
6. **Lineage events.** OpenLineage events carry a `ghsci.scenarioId` facet (null for baseline).

**Travel-mode (`network_mode`) flows the same way, as a parallel run dimension.** The configured `street_network.profile` for the apply is set on `ResolvedApplyArgs.network_mode`, carried by the orchestrator, and passed to `run_indicator`. The worker includes it in `input_fingerprint` (so a network-agnostic indicator like population gets a distinct result_set per mode and never reuses a walking result for a cycling apply), stamps it on the `indicator_result_set` row, and adds it to the duplicate-run guard key `(indicator_slug, input_fingerprint, scenario_id, network_mode)`. One mode per apply in v1; results from separate walk/bike/car applies coexist and compare. Like `scenario_id`, the kernel receives it on `ctx` for lineage only and does not branch on it.

**Per-project indicator parameters flow through a dedicated channel — the indicator-side analogue of loaders' `params_by_role`.** Loaders get per-project params from the resolver (`ProjectConfig` section → `params_by_role[integration_role]`); indicators get theirs the same way: `resolve_indicator_run_args` returns `params_by_slug: dict[str, dict]` alongside the schedulable slug list, the orchestrator threads it into `worker.run_indicator(slug, …, parameters_json=params_by_slug.get(slug))`, and the worker validates it against the indicator's `parameters_model` before invoking the kernel. The fingerprint already folds `parameters_json` in, so a project override changes the result_set identity (no stale reuse). The channel is generic: `indicator_params_by_slug(project_config, slugs)` reads `project_config.indicators.overrides` (`{slug: {param: value}}`) and validates each against the target slug's `parameters_model`. Accessibility producers are tuned by overriding e.g. `sp_distance_*_m` and `sp_local_nh_avg_*` here — there is no dedicated `project_config.accessibility` section. Any indicator with a `parameters_model` is project-tunable through this same overrides map; indicators without an entry run on spec defaults.

The strategic property remains: **kernels are scenario-blind by contract.** Adding new scenario behaviors in the future (multi-scenario comparisons, scenario chaining beyond depth 5, materialization-on-apply for very large scenarios) is repository / worker work; no kernel changes.

## Repository ports used by execution

The execution layer depends on these ports from [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md). Indicator code never sees backend specifics.

- `IndicatorCatalogRepository` — read indicator definitions, inputs, and dependencies (planner).
- `FeatureRepository` — list current features by type and filter (worker).
- `ObservationRepository` — list current observations by attribute key (worker).
- `IndicatorResultRepository` — open / close result sets, bulk-write rows, read upstream results (worker).
- `FileAssetRepository` — read referenced assets, register materialized outputs (worker, materializer).
- `ServingRepository` — read-only convenience reads for APIs and tiles (consumers, not the kernel).

## Cross-references

- Authoring surface: [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md).
- Sync, deprecation, validation surfaces: [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md).
- Canonical schemas, value-union invariant, lineage chain, fingerprint composition: [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md).
- Repository contracts: [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md).
