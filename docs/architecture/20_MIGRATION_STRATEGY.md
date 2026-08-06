# Migration Strategy

The architecture should be adopted gradually. The goal is a controlled transition, not a big-bang rewrite.

## Phases

```mermaid
flowchart TD
    docs["1. Approve architecture docs"] --> config["2. Define config model + snapshots"]
    config --> ports["3. Define storage ports"]
    ports --> schema["4. Add DuckDB project DB migrations<br/>(idempotency, current-row uniqueness, freshness, quarantine,<br/>relationships, scenarios + deltas)"]
    schema --> repos["5. Add DuckDB repository adapters<br/>(incl. ScenarioRepository, recompute-on-read transitive reads)"]
    repos --> pop["6. Implement population vertical slice"]
    pop --> api["7. Add canonical API reads<br/>(incl. scenario apply + comparison endpoints)"]
    api --> migrate["8. Migrate indicators one by one"]
    migrate --> stable["=== backend stable ==="]
    stable --> apife["9. API design consolidation +<br/>Frontend buildout"]
    apife --> ux["10. Scenario UX polish + comparison reports"]
    ux --> cleanup["11. Remove legacy-only paths"]
```

## Phase 1: Documentation approval

Complete and review this architecture documentation set before implementation.

Exit criteria:

- Terms are accepted.
- Database boundary is accepted.
- YAML/web configuration management is accepted.
- Storage abstraction and repository boundaries are accepted.
- Minimum v1 tables are accepted.
- Population vertical slice is accepted.
- Open questions are explicit.

## Phase 2: Configuration model and snapshots

Make configuration management explicit before canonical data writes.

Rules:

- Keep YAML import/export.
- Keep JSON Schema generated forms as a primary UI path.
- Use one validation/normalization pipeline for YAML, forms, API, and CLI.
- Store current project intent.
- Store immutable config snapshots for apply/run operations.
- Link runs and ingestion runs to the config snapshot used.

## Phase 3: Storage ports

Define backend-neutral repository interfaces before writing storage-specific code.

Rules:

- Application services, ingestion workers, indicators, and tile services depend on ports.
- DuckDB-specific SQL lives only in DuckDB adapters.
- PostgreSQL/PostGIS remains unimplemented in v1 but must be addable by creating new adapters for the same ports.
- Contract tests should target repository behavior, not only DuckDB SQL details.

## Phase 4: Project DB migrations

Add migrations for the project spatial DB only.

Rules:

- Do not disrupt global orchestration DB migrations.
- Create `catalog`, `curated`, and `serving` schemas.
- Add only the minimum v1 tables and views.
- Add tests that verify schema presence and basic invariants.

### Pipeline contracts that must land in Phase 4 (before Phase 5 adapters)

The repository adapters in Phase 5 need to know the concurrency, uniqueness, and validation contracts at construction time — adding them later forces the adapters to be rewritten. Phase 4 must therefore include:

- **Ingestion idempotency.** `catalog.ingestion_run.idempotency_key` + `source_content_sha256`, with the partial uniqueness guard on `(idempotency_key)` for `status IN ('running', 'succeeded')`. See `06_CANONICAL_DATA_MODEL.md`, "Ingestion idempotency".
- **Current-row uniqueness.** Partial unique constraints (or repository-enforced invariants) on `curated.feature`, `curated.observation`, and `curated.feature_relationship` so only one `is_current = true` row exists per identity tuple. See `06_CANONICAL_DATA_MODEL.md`, "Current-row uniqueness" under each table.
- **Feature relationships.** `curated.feature_relationship` table with `parent_feature_id`, `child_feature_id`, `relationship_kind` (v1: `spatial_containment`, `network_proximity`, `euclidean_proximity`), `relationship_metric`, `distance_m`, temporal columns, and active `scenario_id`. The advisory `parent_type_slug` field on `curated.feature_type`. See `06_CANONICAL_DATA_MODEL.md`, "`curated.feature_relationship`".
- **Transitive containment reads.** Multi-level `grouped_by` reads (`grouped_by="region"` from sample_point inputs) recompute transitive descendants/ancestors on read by walking the base `feature_relationship` edges (a recursive CTE in the duckdb adapter, the single v1 backend). No materialized closure table — depth ≤ 2 at single-city scale (see `06_CANONICAL_DATA_MODEL.md` "Transitive containment reads").
- **Scenario tables.** `catalog.scenario` and `curated.scenario_delta`. v1 implements scenario behavior; the tables are not reserved-only.
- **Source freshness columns.** `catalog.data_source.expected_update_frequency` and `last_known_upstream_version`.
- **Quarantine table.** `catalog.ingestion_quarantine` for record-level validation failures (see `06_CANONICAL_DATA_MODEL.md`).
- **Indicator duplicate-run guard.** Partial uniqueness on `(indicator_slug, input_fingerprint, scenario_id)` over `indicator_result_set` rows in `running|succeeded`.

Migrations that establish these constraints must land before Phase 5 repository adapters because adapter signatures and transaction shapes encode them. Adapters built without these contracts will need rework.

## Phase 5: DuckDB repository adapters

Add DuckDB implementations for the operation-shaped repositories.

Initial repositories:

- Source catalog repository.
- File asset repository.
- Feature repository.
- Observation repository.
- Indicator catalog repository.
- Indicator result repository.

DuckDB is the only v1 implementation, but code outside the adapter layer must not depend on that fact.

## Phase 6: Population vertical slice

Implement the first canonical workflow:

- Register population source.
- Land Raw (content-addressed).
- Produce Standardized raster (COG, EPSG:4326).
- Register file asset.
- Ensure region/grid features.
- Write population observations.
- Write population indicator results.
- Continue producing compatibility artifacts.

## Phase 7: API + orchestration cutover

Ship the new `/api/v1/runs/*` surface, migrate the SvelteKit frontend's API SDK to call them, and **delete the legacy `/api/v1/jobs/*` endpoints + the underlying `src/ghsci/api/services/job_*.py` services in the same phase**. No parallel run; no backward compatibility for legacy clients (notebooks/scripts must update to the new SDK).

The unified API design pass + the broader frontend buildout (scenario UX, JSON-Schema forms, accessibility, component-system rebuild) remain in Phase 9 after the indicator catalog is complete. Phase 7's frontend touch is **tightly scoped**: regenerate the SDK from the new openapi.json; update existing job-status / job-list components to use run terminology. Nothing else.

Rules:

- New endpoints follow the conventions in [`17_API_DESIGN.md`](17_API_DESIGN.md) — error contract (RFC 9457), pagination, idempotency-key support, SSE conventions, OpenAPI generation pipeline.
- Legacy `/api/v1/jobs/*` endpoints + their backing services are **deleted in this phase**, not preserved. External clients of legacy endpoints must update.
- The frontend's switch to `/api/v1/runs/*` happens in this phase too, scoped to the SDK swap. The broader Phase 9 rebuild then builds richer UX on top of the already-migrated SDK.

### Orchestration alignment

Phase 7 is also where the orchestration refactor lands, because the new `/api/v1/runs/*` endpoints replace the existing `/api/v1/jobs/*` surface. The sequence (additive, no big bang) is documented in `12_ORCHESTRATION.md`, "Existing-code alignment":

1. Build a fresh `src/ghsci/orchestration/` module from scratch against the documented `Orchestrator` port. The legacy `run_store.py`, `task_scheduler.py`, `job_stream.py`, `indicator_run_planner.py`, etc. are read for understanding — not extended in place.
2. Implement `dag.py` with full loader DAG construction (the legacy code only handled an implicit / scripted loader chain).
3. Land the new canonical schema as fresh migrations starting from `0001`. The legacy `migrations/0001_init.sql` through `migrations/0013_runs_tasks_artifacts.sql` are reference for understanding the previous shape; they are **deleted in the same milestone** as the legacy code that depends on them (Phase 7 for orchestration tables; Phases 5–8 for the canonical-state tables superseded by their replacement schemas).
4. Cut new `/api/v1/runs/*` endpoints in a new `routes/runs.py` and **delete `routes/jobs.py` + `src/ghsci/api/services/job_*.py` in the same PR**. No parallel run, no deprecation window.
5. Migrate the SvelteKit frontend's API SDK to `/runs/*` in the same milestone.
6. Delete the old `jobs_store.py`, `jobs_service.py`, `job_*.py` once the frontend migration completes.

The goal is concept reduction (collapse "jobs" and "runs" into one thing), not LOC reduction for its own sake. After this phase the orchestrator port (~10 methods) is the only contract between the FastAPI layer and the execution layer.

## Phase 8: Indicator migration

Migrate indicators individually.

Recommended order:

1. **Population vertical slice** (`RegionLoader`, `RasterGridLoader`, `population_per_sqkm` indicator). Phase 6.
2. **OSM-derived features**: `OsmLoader` standardizes the PBF (no curated features), then `NetworkLoader` (→ `network` sentinel), `PoiLoader` (→ `poi`), and `OpenSpaceLoader` (→ `open_space`) each derive one feature type; the `SamplePointLoader` (region + network + raster_grid → sample points).
3. **Accessibility producers** (the network-derived metrics on sample points: distance-to-nearest + density (population, intersection)). **Status:** these migrated from a planned `AccessibilityLoader` to `direct`/`composite` **indicators** (`indicators/builtins/accessibility.py`) — the graph Dijkstra now runs in the indicator compute run, not an ingest loader. Read "Accessibility loader" below as "accessibility producers".
4. **Sample-point indicators** that read accessibility observations (e.g. `dist_to_nearest_fresh_food_market`, `pop_density_within_1000m`, `intersection_density_within_1000m`).
5. **GTFS loader** (stops as features + per-stop headway observations) and the GTFS-aware accessibility indicators.
6. **Composite indicators** (`sp_daily_living_score`, `sp_walkability_index`) that read other indicators' results via `IndicatorResultInput`.
7. **Aggregations** to grid-cell and city grains (`pct_access_500m_*`, `pop_pct_access_500m_*`, `pop_walkability`).

Each migrated indicator should read canonical inputs and write canonical results, while keeping compatibility artifacts until clients no longer need them.

### Derived feature types are produced by upstream loaders

Several feature types the indicators depend on are not directly fetched from external sources — they are derived from other features (or from features + assets). In the canonical architecture these are produced by **upstream loaders that chain via `upstream_loaders`**, not by indicators and not by ad-hoc procedural scripts (the legacy `_03 → _07` pattern). The complete set required for v1 indicator migration:

| Derived feature type | Upstream loader (role) | Upstream chain |
|---|---|---|
| `network` (sentinel; nodes/edges GeoParquet) | `NetworkLoader` (`network`) | `region` + `osm` |
| `poi` | `PoiLoader` (`poi`) | `region` + `osm` (with destination-taxonomy overlay) |
| `open_space` | `OpenSpaceLoader` (`open_space`) | `region` + `osm` (fixed legacy open-space definition) |
| `grid_cell` | `RasterGridLoader` (`raster_grid`) | `region` |
| `sample_point` | `SamplePointLoader` (`sample_points`) | `region` + `network` + `raster_grid` |
| `pt_stop` (with headway observations) | `GtfsLoader` (`gtfs`) | `region` |
| **Accessibility metrics** on `sample_point` features (`distance_to_nearest_<category>_m`, `population_within_<buffer>m_network_per_sqkm`, `intersection_density_within_<buffer>m_network_per_sqkm`) | **migrated to indicators** (was `AccessibilityLoader`) | reads `FeatureInput(region/network/sample_point/poi/open_space)` + `ObservationInput(population_total)`; the graph Dijkstra lives in `indicators/builtins/accessibility.py` |

> **Status caveat:** the accessibility row above no longer describes a loader. Accessibility migrated from a planned `AccessibilityLoader` to scalar `direct` distance/density indicators plus `composite` access-score indicators (`indicators/builtins/accessibility.py`); they run in the `kind="indicator_computation"` compute run, not the ingest loader chain.

This is the **normal loader pattern**, not a special case. The full contract is in `05_DATA_PIPELINE.md`, "Loader contract". Indicator migrations should assume their declared upstream feature types exist; adding a missing derivation is a loader change, not an indicator change.

### Per-indicator migration checklist

Use this checklist for each indicator promoted from the legacy `@indicator(id=..., input_layers=...)` shape into the canonical contract. Pair it with [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md) for the new decorator surface and [`09_INDICATOR_LIFECYCLE.md`](09_INDICATOR_LIFECYCLE.md) for sync rules.

1. Pick a stable `slug` (rename only if required by the canonical model).
2. Restate metadata: `computation_kind`, `result_grain`, `value_type`, `unit`, optional `valid_min` / `valid_max`, `aggregation_method`.
3. Replace `input_layers` with typed `inputs` — one entry per `FeatureInput` / `ObservationInput` / `IndicatorResultInput` / `AssetInput` / `ParameterInput`.
4. Replace `prerequisites` with `IndicatorResultInput` entries; delete the old field.
5. Convert legacy `parameters` to a JSON Schema and check defaults are explicit.
6. Declare `materializations` for any compatibility outputs the existing API/frontend still consumes (lazy in v1).
7. Refactor the kernel signature to `(ctx, inputs, params) -> Iterable[IndicatorResultRow]`; remove direct `duckdb`, file, and prerequisite-dict access.
8. Add a kernel-only unit test that does not touch the database.
9. Confirm catalog sync passes locally (no schema/cycle/grain errors).
10. Run the indicator end-to-end against the canonical pipeline; confirm `indicator_result_set` + `indicator_result` rows are written and the legacy artifact (if any) is registered as a `materialization` instead of being the only output.
11. Update the module docstring to describe the metric and reference any superseded slugs.

## Backend stability checkpoint

After Phase 8, the backend is stable: the canonical schema, every loader, every indicator, the orchestrator, the API endpoints, and the per-step lineage / OpenLineage emission are all in place. The performance budgets from `06_CANONICAL_DATA_MODEL.md` have been exercised against city-scale workloads. The architecture's load-bearing claims (`19_POPULATION_VERTICAL_SLICE.md`'s Verification by Phase 6 items) all hold.

**Frontend and unified API design pass come *after* this checkpoint,** not before. The user-facing buildout sits on a stable backend foundation rather than chasing a moving target.

## Phase 9: API design consolidation + Frontend buildout

Two pieces of work, scheduled together because the frontend depends on the consolidated API surface.

### 9a — API design consolidation

The endpoints have been shipped incrementally across Phases 2–8. This sub-phase formalizes them against [`17_API_DESIGN.md`](17_API_DESIGN.md):

1. **Audit every endpoint** against the conventions in `17_API_DESIGN.md`: error contract (RFC 9457 `application/problem+json` shape), pagination (cursor-based, opaque tokens), idempotency-key support on writes, SSE conventions, snake-case JSON, ISO 8601 UTC timestamps. Fix any drift.
2. **Generate `openapi.json`** as a committed artifact in the repo; diff-review on every API-affecting PR.
3. **Generate the TypeScript SDK** via `openapi-typescript` (the frontend already depends on this; pin it as the only legal API access path from JS).
4. **Generate a Python SDK** via `openapi-python-client` for notebook / scripting use.
5. **Catalog all v1 endpoints** in the table in `17_API_DESIGN.md` — this becomes the single source-of-truth reference replacing scattered specs in feature docs (those continue to own request / response shape detail; the catalog points to them).
6. **Deprecation headers** on legacy `/api/v1/jobs/*` endpoints per `17_API_DESIGN.md` versioning policy (`Deprecation: true`, `Sunset: <date>`).

### 9b — Frontend buildout

Aligns the existing SvelteKit code in `svelte/` against [`18_FRONTEND_ARCHITECTURE.md`](18_FRONTEND_ARCHITECTURE.md):

1. **Flat routes, single current project.** The shipped model is a **single current project** resolved from `projectStore` + a `localStorage` id pointer, with **flat** routes (`/explore`, `/results`, `/indicators`, `/data`, `/settings/<section>`) — not a `/projects/[project_id]/…` tree. See `18_FRONTEND_ARCHITECTURE.md` "Route structure".
2. **Generated SDK as the only API access path.** Refactor any hand-written `fetch` calls to use the typed client wrapper. Add the lint rule.
3. **SSE consumption module** (`RunEventStream` in `src/lib/services/sse.ts`) per `18_FRONTEND_ARCHITECTURE.md` conventions, with reconnection and polling fallback.
4. **State management alignment.** Convert any pre-runes patterns to Svelte 5 runes. Cross-route state in `lib/stores/` only when genuinely cross-route.
5. **Component organization** per `18_FRONTEND_ARCHITECTURE.md` layout (primitives / domain / page sections).
6. **JSON-Schema-driven config form** for project settings; library decision (`@jsonforms/svelte` vs custom) made and committed.
7. **Map view** with per-indicator MapLibre layers and scenario overlay support.
8. **Run detail page** with live SSE updates, task list, OpenLineage facet display.
9. **Indicator catalog browser** consuming `GET /api/v1/indicators`.
10. **Frontend `/jobs` → `/runs` SDK swap.** Lands in Phase 7 alongside the legacy `/api/v1/jobs/*` endpoint deletion (no parallel-run window — see Phase 7 above).
11. **Accessibility tests** (`@axe-core/playwright`) wired into the e2e test tier; failures block merge.
12. **i18n library decision and first multilingual deliverable** (a translated config form or a multilingual policy report).

### Why this is one phase

API consolidation and frontend buildout share a tight dependency loop: every drift the audit finds in 9a manifests as a frontend bug; every frontend pattern in 9b stresses the API contract. Doing them together (in alternating short cycles) is the practical reality; splitting them into separate phases would create artificial hand-offs.

### Exit criteria

- Every endpoint conforms to `17_API_DESIGN.md` (audit complete; no drift).
- The committed `openapi.json` matches what FastAPI generates.
- The TypeScript SDK is the only API access path in the frontend.
- All routes are project-scoped or globally-addressable per `18_FRONTEND_ARCHITECTURE.md`.
- The frontend e2e tier (Playwright) passes against a real backend including: apply → SSE → result browsing.
- Accessibility tests pass on every page.
- GTFS Tier-4 integration test still passes (no regression); validation is `gtfs-kit` + the domain-specific `GtfsExpectations` Pydantic model — Python-only, no JVM.

## Phase 10: Scenario UX polish + advanced reports

Core scenario behavior shipped in Phases 4–7; the frontend has basic scenario consumption from Phase 9. Phase 10 adds the polish:

1. **Frontend scenario authoring UI.** Drop-a-pin to add a POI, drag-to-edit region boundary, table editor for observation overrides. Builds on the form components from Phase 9b.
2. **Multi-scenario comparison reports.** `@report` declarations that consume N scenarios at once (e.g. baseline vs scenario-A vs scenario-B side by side). The per-indicator comparison **serving view** (`indicator_result_compare_v`) exists, but its HTTP endpoint was parked in slice 2c; this phase re-adds it plus the per-scenario aggregate endpoints (`GET /api/v1/scenarios/{a}/vs/{b}`) and the UI.
3. **Materialization-on-apply** for very large scenarios where on-the-fly overlay resolution is too slow. Behind the same `ScenarioRepository` contract; per-scenario `materialize_on_apply: bool`.
4. **Scenario chaining beyond depth 5.** Addressed only if user workflows require it.
5. **Multilingual policy reports** at scale — every shipped report localized to the configured project languages.

This phase is additive over Phase 9; nothing here changes existing scenario semantics or the API contract.

## Phase 11: Cleanup

After enough indicators migrate:

- Remove duplicate persistence paths.
- Demote file artifacts to optional materializations.
- Simplify cache keys using canonical source/asset/observation lineage.
- Retire loaders that bypass the canonical pipeline for published workflows.

## Compatibility constraints

- Existing tests should continue passing during transition.
- Existing projects should not be made unreadable.
- Old artifacts may remain readable even after canonical results exist.
- YAML remains accepted input and export format.
- Web forms remain the primary user-facing config surface.
- Config snapshots are required for reproducible apply/run operations.
- DuckDB is the default backend, but storage selection must remain behind a storage manager and repository interfaces.
- Scenario behavior **is implemented in v1** (data model, repository overlay, worker propagation, fingerprint participation, comparison endpoints). Scenario UX polish (authoring forms, multi-scenario reports, materialization-on-apply) lands in Phase 9.

## Open questions to resolve before coding

- Exact grid-cell generation strategy for population v1.
- Whether Raw for service-downloaded population stores raw source tiles or a reproducible source manifest.
- Exact naming convention for population observation keys.
