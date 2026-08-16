# Indicator Architecture

This document is the **hub** for the indicator subsystem. It states the system-level model, the fixed design constraints, and the layer seams. Detailed contracts live in companion documents:

- [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md) — how to add or change an indicator (the contributor surface).
- [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md) — catalog sync, deprecation, validation surfaces.
- [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md) — planner, worker, kernel, materialization, failure semantics.
- [`11_INDICATOR_CATALOG.md`](11_INDICATOR_CATALOG.md) — methodology behind the v1 indicators (**one unified set, no `__legacy` twins**; the legacy↔modern method choice is a per-slug parameter defaulted to the published methodology): what each family computes and why each default is the published one. The roster — slugs, grains, units, inputs — is read from the registry rather than restated in prose anywhere.
- [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md) — cross-cutting scenario story; v1 implements core behavior (data model, repository overlay, worker propagation, comparison endpoints).

For canonical tables see [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md). For repository ports see [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md). For vocabulary see [`01_TERMINOLOGY.md`](01_TERMINOLOGY.md). Do not redefine those terms here.

## System model

```mermaid
flowchart TD
    py["Python @indicator definition"] --> sync["Catalog sync"]
    sync --> def["curated.indicator_definition"]
    sync --> inputs["curated.indicator_input"]
    sync --> deps["curated.indicator_dependency"]

    def --> planner["DAG planner"]
    inputs --> planner
    deps --> planner

    planner --> job["Worker / job execution"]
    job --> repos["Repository ports"]
    repos --> serving["serving views"]
    serving --> kernel["Indicator compute kernel"]
    kernel --> set["curated.indicator_result_set"]
    set --> result["curated.indicator_result"]
    set --> mat["optional materializations<br/>(file_asset)"]

    result --> api["API / tiles / frontend"]
    mat --> api
```

Read this diagram top to bottom: the Python decorator is the authoring source of truth; the catalog tables are a *projection* of the registered Python definitions; the planner reads the catalog only; the worker is the only layer that writes canonical results; materializations and APIs read from canonical tables, never the other way around.

## Layered model

The subsystem has five primary layers plus two orthogonal projections. Each layer has one purpose and a stable seam to the next.

```mermaid
flowchart TD
    auth["1. Authoring<br/>Python @indicator"]
    cat["2. Catalog<br/>curated.indicator_definition / _input / _dependency"]
    plan["3. Planning<br/>DAG, fingerprint, staleness"]
    exec["4. Execution<br/>Worker (shell) → Kernel (core)"]
    persist["5. Persistence<br/>indicator_result_set + indicator_result"]
    mat["Materialization<br/>file_asset (lazy)"]
    serv["Serving<br/>views (read-only)"]

    auth -->|"sync"| cat
    cat -->|"reads"| plan
    plan -->|"schedules"| exec
    exec -->|"writes"| persist
    persist -->|"projected to"| mat
    persist -->|"exposed via"| serv
```

| # | Layer | Purpose | Owns | Forbidden |
|---|---|---|---|---|
| 1 | Authoring | Express an indicator as a typed Python decorator + compute function. | `@indicator` decorator metadata; the kernel function body. | Catalog writes; canonical I/O. |
| 2 | Catalog | Hold the runtime/read-side projection of registered Python indicators. | Rows in `curated.indicator_definition`, `_input`, `_dependency`. | Computing values; mutating outside the sync algorithm. |
| 3 | Planning | Resolve dependencies, decide what is stale, schedule jobs. | The execution DAG and the input fingerprint. | Invoking the kernel; writing canonical rows. |
| 4 | Execution | Run an indicator: resolve inputs, invoke kernel, persist results. | Worker (imperative shell) + kernel (functional core). | Bypassing repository ports; writing materializations as the durable result. |
| 5 | Persistence | Hold canonical, queryable results long-format. | `indicator_result_set` (lineage/run metadata) + `indicator_result` (per-feature values). | Carrying file-only results; embedding kernel logic. |
| Materialization | Project canonical rows into files (COG, MVT, GeoParquet, GeoJSON). | `catalog.file_asset` rows with `role='materialization'`. | Being the only durable representation of a result. |
| Serving | Stable read views over canonical rows for API / tiles / workers. | Logical `serving.*` views. | Mutating canonical state; backend-specific SQL leaking to clients. |

Rules between layers:

- Arrows in the diagram point downward. Upward calls are forbidden.
- The planner may **read** the catalog but **cannot invoke** kernels.
- The kernel may **not** read or write canonical tables. It receives typed inputs from the worker and returns typed result rows; the worker persists.
- Materializations are *post-write* projections only. A consumer may receive a materialization for performance, but the canonical answer always lives in `indicator_result`.

## Authoring contract (summary)

Adding an indicator should require **one Python module with one decorated function** and **no database migration, manual catalog insert, or backend-specific SQL.**

The decorator carries: `slug`, `name`, `description`, `category`, `version`, `computation_kind`, `result_grain`, `value_type`, `unit`, optional valid range, `aggregation_method`, typed `inputs` (a discriminated union over `FeatureInput | ObservationInput | IndicatorResultInput | AssetInput | ParameterInput`), `parameters` (JSON-Schema-compatible), and optional `materializations`.

The decorator describes *behavior and contracts*. It does not own persistence details.

Full signature, examples, anti-patterns, and the contributor checklist are in [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md).

## Public catalog API

The catalog is the **stable public contract** of the indicator subsystem. Everything that is not the kernel itself — frontend forms, notebook integrations, BI dashboards, third-party clients — consumes the catalog through one stable read API rather than reaching into repository methods or database tables directly.

Catalog-browse endpoints — **planned, not yet routed.** The registry is fully
built and the project-scoped listing
(`GET /api/v1/projects/{id}/indicators`, which reports per-project
schedulability) is live, but no global browse route is wired; none of the three
below appears in `openapi.json`. They are the target surface:

- `GET /api/v1/indicators` *(planned)* — list active indicator definitions, with optional filters by `category`, `result_grain`, `computation_kind`.
- `GET /api/v1/indicators/{slug}` *(planned)* — full definition for one indicator, including its typed inputs, parameter JSON Schema, materializations, and declared dependencies.
- `GET /api/v1/indicators/{slug}/dependencies` *(planned)* — resolved upstream graph.

The response shape is **generated from the same Pydantic v2 models** that the decorator consumes (see [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md), "Indicator IDL"). The OpenAPI schema is generated; client SDKs (TypeScript for the SvelteKit frontend; Python for notebooks) are generated. Hand-coded catalog responses are forbidden because they always drift.

This API is read-only. Mutations go through the indicator authoring workflow (Python module + sync), not the API.

## Catalog (summary)

The Python registry is authoritative for indicator metadata in v1. At startup or project init, registered indicators sync into `curated.indicator_definition`, `curated.indicator_input`, and `curated.indicator_dependency`.

Sync is **idempotent**, **fail-fast**, and **non-destructive**: missing indicators are deprecated (not deleted) when historical results reference them; cycles are rejected; identical input hash is a no-op. The full algorithm and validation surfaces are in [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md).

## Execution (summary)

1. **Planner** resolves required canonical inputs from synced metadata, builds a DAG, and computes an input fingerprint per node.
2. **Worker** opens a storage session via the storage manager, reads canonical inputs through repository ports, builds typed `Inputs` and `IndicatorContext`, invokes the kernel, opens a `result_set`, bulk-writes `result` rows, and optionally invokes materializers.
3. **Kernel** is a pure-ish function `(ctx, inputs, params) -> Iterable[IndicatorResultRow]`. It must not import or call canonical persistence directly. It may use `ctx.scratch` for analytical scratch work — a disposable in-memory database the worker opens lazily and closes when the indicator finishes. `ctx.scratch` is typed as the `AnalyticalScratch` protocol (`indicators/idl.py`), so kernels stay free of database imports under lint rule TID251; the DuckDB implementation is `storage/duckdb/scratch.py`. It never attaches the project database, never sees `curated.*`, and never loads the spatial extension. Durable results still go back through the worker.

   Use it when a kernel has just computed a large intermediate whose reduction is relational. The neighbourhood-density producers are the reference case: joining 27.6 M reachability pairs to a node→cell map and taking a per-source distinct-cell mean costs 6.7 s and ~2.6 GB as Python sets and dicts, and 208 ms of SQL over chunked Arrow. **A kernel using `ctx.scratch` must still work without it** (`None` for direct unit calls) — the density producers keep their in-process reduction as the fallback, and a contract test pins the two paths to bit-identical output.

Full contracts in [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md).

## Canonical results vs artifacts

- `curated.indicator_result_set` carries run/job, config snapshot, parameters, input fingerprint, status, code version, and lineage. One per logical execution.
- `curated.indicator_result` holds long-format per-feature values, with `quality_flag`, `confidence`, and optional row-level lineage. One row per (feature, result_set).
- A **file artifact** is a materialization, used for downloads, maps, and legacy compatibility. It must not be the only durable representation of a published indicator result once that indicator has migrated.

Schemas and invariants live in [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md).

## Fixed design constraints

These are stable and are not re-decided per indicator:

- Python decorators are the authoring interface and remain so.
- Indicator code depends on **repository ports**, not concrete databases. No `import duckdb` in indicator code.
- Indicator metadata syncs into project spatial catalogs; the catalog never owns metadata that the decorator does not.
- Long-format result rows are canonical. File artifacts are projections.
- Scenario / intervention behavior **is implemented in v1** (data model, repository overlay, worker propagation, fingerprint participation, comparison endpoints). Scenario UX polish (authoring forms, multi-scenario aggregate reports, materialization-on-apply) lands in Phase 9. Kernels are scenario-blind by contract. See [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md).

## Migration approach (summary)

Indicators migrate **one at a time** to keep the system shippable throughout. The recommended order is in [`20_MIGRATION_STRATEGY.md`](20_MIGRATION_STRATEGY.md) Phase 8. A per-indicator checklist lives there.

The first migrated indicator is **population**, exercised end-to-end in [`19_POPULATION_VERTICAL_SLICE.md`](19_POPULATION_VERTICAL_SLICE.md). Accessibility, POI distance, and network-derived indicators follow once data-pipeline contracts are proven.

## v1 / v2 line (deferred items)

These would be standard in a mature platform but solve problems v1 does not yet have. They are listed so reviewers can challenge if any belong in v1; the default is defer.

| Deferred item | v1 posture | v2 note |
|---|---|---|
| SemVer MAJOR/MINOR/PATCH for indicators | `version` is a string label; breaking change → new slug. | Add SemVer rules once we have ≥ ~10 indicators with active consumers. |
| Compound `(slug, version)` catalog identity | Slug-only identity. | Move to compound identity when we need to keep multiple active versions of the same indicator. |
| Eager-vs-lazy materialization triggers | Lazy-on-request only. | Add a per-materialization `trigger: eager|lazy` field when there is a real performance pull. |
| Per-indicator auto-generated serving views | One global `serving.indicator_result_current_v`. | Generate per-indicator views on sync only when client patterns require them. |
| Third-party / entry-point plugin indicators | Builtins only. `implementation_ref` exists in the catalog so plugins are *addable* later without schema change. | Spec the entry-point boundary when a real third-party contributor appears. |
| `INDICATOR_PATTERNS.md` cookbook | Two worked examples in `08_INDICATOR_AUTHORING.md`. | Write a pattern catalog when contributors are confused, not before. |
| `NetworkInput` typed input (kernel-time graph access) | Not added. All network-derived metrics in v1 are computed by the accessibility producer indicators (`sp_distance_*_m`, `sp_local_nh_avg_*`), which read `FeatureInput(network/sample_point/destination)` and run the Dijkstra in-kernel. | Add a `NetworkInput` typed input only when a concrete indicator appears that genuinely cannot be expressed as observation precomputation (custom decay model, multi-criteria routing, reachability subgraphs). Until then, `NetworkInput` is YAGNI. |
| Declarative (YAML/SQL) indicators with no Python kernel | Python kernel only. `implementation_ref` is generic so non-Python implementations are *addable* without schema change. | dbt and Cube.dev show that simple aggregates / threshold-binning indicators do not need Python. Add a declarative authoring path once a critical mass of indicators are pure aggregations. Do not add catalog columns now that assume Python is the only implementation. |
| Consumer `min_required_version` guard | None — version is a free-text label. Downstream consumers cannot assert "I require ≥ this version." | Add when a consumer (frontend feature, downstream indicator) needs to fail-fast on stale upstream versions. Couples to the SemVer rules item above. |
| Automatic retry policies (per-indicator backoff, max-attempts) | None. Failed result sets are re-requestable manually only. | Add once a richer scheduler exists. Until then, manual re-request is the contract; integrators must not assume eventual success. |
| GTFS-Realtime feeds (vehicle positions, real-time delays, trip updates) | Static GTFS Schedule only — `GtfsLoader` reads published timetables and computes headway from `stop_times.txt`. | Add a `GtfsRealtimeLoader` behind the existing loader contract using `MobilityData/gtfs-realtime-bindings` (Apache-2.0, actively maintained). Out of v1 scope because the reference catalog's transit indicators all read from static schedules. |

Reviewers may re-open any of these by editing this section and the corresponding companion doc.
