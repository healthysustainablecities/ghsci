# Canonical Data Model

This document defines the minimum v1 logical project spatial data model. DuckDB is the default implementation, but the model is backend-neutral: PostgreSQL or another storage backend may implement the same logical contracts later.

Configuration snapshots are part of the global orchestration/config layer, not the project spatial DB. They are included here because canonical rows must be traceable back to the exact config snapshot that produced them.

## Quick reference

**Project spatial DB tables** (per-project DuckDB):

| Schema | Table | Purpose |
|---|---|---|
| `catalog` | `dataset_preset` | App-catalog reference table: catalog-shipped dataset presets users may select via `SourceSelection.preset`. Ships with each app release. |
| `catalog` | `data_source` | Per-project registered source: provenance + structured citation/attribution/coverage metadata that reports read directly |
| `catalog` | `ingestion_run` | One attempt of one logical loader run; current v1 stores one row per loader invocation carrying the loader's declared transformation steps |
| `catalog` | `file_asset` | Raw, Standardized, materialization, and report files registered with their provenance and content hash |
| `catalog` | `ingestion_quarantine` | Per-record validation failures |
| `catalog` | `scenario` | Named scenarios (active in v1) |
| `curated` | `feature_type` | Feature class registry |
| `curated` | `feature` | Spatial objects with identity |
| `curated` | `observation` | Measured/derived attribute values per feature, except on the project grid |
| `curated` | `grid` | The project grid's lattice and digest (one row) |
| `curated` | `grid_input` | One row per value layer of the grid, naming its raster file ([ADR 0028](../adr/0028-grid-values-are-stored-as-raster-files.md)) |
| `curated` | `feature_relationship` | Typed relationships (containment, proximity, membership); transitive containment closure recomputed on read |
| `curated` | `scenario_delta` | Append-only typed deltas per scenario |
| `curated` | `indicator_definition` | Synced from Python `@indicator` registry |
| `curated` | `indicator_input` | Per-indicator typed input contract rows |
| `curated` | `indicator_dependency` | Indicator-to-indicator DAG edges (derived) |
| `curated` | `indicator_result_set` | Run/batch metadata per execution |
| `curated` | `indicator_result` | Long-format per-feature values, except on the grid |
| `curated` | `report_definition` | Synced from Python `@report` registry. Schema details: see [`13_REPORTS.md`](13_REPORTS.md). |
| `curated` | `report_run` | One render of one report (per language). Schema details: see [`13_REPORTS.md`](13_REPORTS.md). |
| `serving` | views | Stable read contracts over curated tables |

**Global orchestration DB tables** (single shared DuckDB):

| Schema | Table | Purpose |
|---|---|---|
| (default) | `projects` | Project registry (id, codename, owner_id reserved for v2) |
| (default) | `project_config_snapshot` | Immutable normalized config used for reproducible runs (this doc owns the schema). |
| (default) | `runs` | One row per project apply (column-level schema owned by [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md), "Run model") |
| (default) | `tasks` | One row per DAG node within a run (column-level schema owned by [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md), "Task model") |

Per-project rows in `runs` / `tasks` reference canonical-state records in the per-project spatial DB by id (e.g. `tasks.ingestion_run_id`, `tasks.indicator_result_set_id`, `tasks.report_run_id`). These cross-DB references are **application-level identifiers**, not DB-enforced foreign keys (see [`02_DATABASE_ARCHITECTURE.md`](02_DATABASE_ARCHITECTURE.md), "Cross-DB references and transaction policy").

**Key invariants** (full text in sections below):
- All canonical geometries are EPSG:4326 (CRS invariant).
- Timestamps in canonical tables are UTC; there is no project timezone.
- Exactly one of `value_numeric` / `value_text` / `value_json` populated per `indicator_result` row, discriminated by `value_type`.
- Current-row uniqueness on `feature`, `observation`, and `feature_relationship` enforced via partial constraints / repository invariants.
- Every result_set traces to `config_snapshot_id` + ingestion runs of inputs (lineage chain).
- `input_fingerprint` = deterministic hash of `(slug, version, scenario_id, network_mode, parameters_hash, ordered inputs)`.
- `indicator_result_set.network_mode` — nullable travel-mode run dimension (walking/cycling/driving; `NULL` for pre-mode rows, backfilled to `walking`), a sibling of `scenario_id`. The configured `street_network.profile` for the apply is stamped here so walk/bike/car results coexist; it joins the duplicate-run guard `(indicator_slug, input_fingerprint, scenario_id, network_mode)` and the serving dedup partition. `indicator_result` rows inherit it via `result_set_id` (no column), exactly like `scenario_id`.

## Spatial reference system (CRS) invariant

**All canonical spatial state is EPSG:4326 (WGS84) unless an asset explicitly documents otherwise.** Specifically:

- All `curated.feature.geometry` columns store EPSG:4326 geometries. No exceptions; if a source arrives in a different CRS, the loader reprojects in its `standardize` step (see `05_DATA_PIPELINE.md`, "Reprojection policy").
- `catalog.file_asset` rows record the asset's *actual* CRS in `metadata_json.crs` so multi-CRS Standardized assets (e.g. a Mollweide population raster) remain analyzable in their native CRS for raster operations like zonal stats. The reprojection from raster CRS to EPSG:4326 happens at the moment values are written to `curated.observation` against canonical features.
- Indicator kernels never reproject. They assume canonical CRS for any feature/observation row they receive through typed inputs.

This is the single architectural rule for spatial reference systems. Reprojection policy details (which step, how, recorded where) live in `05_DATA_PIPELINE.md`.

## Temporal model

GHSCI carries time at three levels: **system time**, **validity time**, and **analysis time**. Each has a single defined meaning across the architecture.

| Time concept | Purpose | Storage shape |
|---|---|---|
| **System time** | When did the row enter the database? | `created_at` on every row; UTC always. |
| **Validity time** | What real-world period does this fact describe? | `valid_from`, `valid_to`, `is_current` on `curated.feature` and `curated.observation`; UTC always; `valid_to IS NULL` means "open-ended / current." |
| **Analysis time** | What time should the user see in reports / UI? | No project setting: the API serves UTC and the browser shows each timestamp in the viewer's own locale and time zone. Never used for query semantics. |

Rules:

- **All timestamps in canonical tables are UTC.** Time-zone conversion is a presentation concern. The reference repo's `analysis_timezone` is preserved as a project-config field for display only; it does not participate in query predicates against canonical state.
- **"Current" means `valid_to IS NULL OR valid_to > now()`** combined with the explicit `is_current = true` flag. The flag is denormalized for fast lookups; partial uniqueness constraints (see "Current-row uniqueness" rules under `curated.feature` and `curated.observation`) enforce that exactly one current row exists per identity tuple.
- **Replacement retires old rows.** When new observations arrive that supersede current ones, the repository sets `valid_to = now()` and `is_current = false` on the prior row in the same transaction as it inserts the new row. No silent overwrites; full history preserved.
- **Multi-temporal observations** (e.g. `population_total_2015` and `population_total_2020` for the same feature) are different `attribute_key` values, not different `valid_from` slices of the same key. The `attribute_key` carries the temporal scope when it matters; `valid_from`/`valid_to` carry data-vintage information (when the dataset was published).
- **Multi-year temporal queries** (e.g. "compare the population across vintages") in v1 use the `attribute_key` distinction. v2 may add `as_of(timestamp)` planner support against historical rows retired by `valid_to`. Reserved as a deferred capability; the current schema supports it without change.

This three-level split (system / validity / analysis) is the standard pattern in temporal-database literature (Snodgrass, "Developing Time-Oriented Database Applications in SQL") and matches how mature analytical platforms (OMOP, Iceberg time travel, dbt snapshots) separate the same concerns.

## JSON-column policy

Several tables carry `*_json` columns (`parameters_json`, `materializations_json`, `lineage_json`, `metadata_json`, `attributes_json`, `details_json`). These are **display, audit, and pass-through metadata only**. Anything the planner, worker, sync algorithm, API contract, or repository code branches on must live in a **typed column** (or its own row in a sibling table).

Rules:

- Repositories must not require backend-specific JSON-path queries to satisfy domain operations. If a query needs `WHERE json_extract(...) = ...` to be fast, that field belongs in a typed column.
- Sync, planner, and worker code reads typed columns only. JSON columns are serialized for clients, never inspected for control flow.
- Schema evolution of a JSON-column field is *not* a database migration; it is a Pydantic-model evolution surfaced through the public catalog API.

This rule prevents the JSON-column anti-pattern (slow queries, drift, hidden contracts) while keeping the convenience of carrying audit blobs.

## Logical schema overview

```mermaid
erDiagram
    DATASET_PRESET ||--o{ DATA_SOURCE : "seeds (when selected)"
    DATA_SOURCE ||--o{ INGESTION_RUN : has
    DATA_SOURCE ||--o{ FILE_ASSET : owns
    INGESTION_RUN ||--o{ FILE_ASSET : creates
    INGESTION_RUN ||--o{ INGESTION_QUARANTINE : "rejects to"
    INGESTION_RUN ||--o{ FEATURE : loads
    INGESTION_RUN ||--o{ OBSERVATION : derives
    INGESTION_RUN ||--o{ FEATURE_RELATIONSHIP : establishes
    FEATURE_TYPE ||--o{ FEATURE : classifies
    FEATURE_TYPE ||--o{ FEATURE_TYPE : "parent_type_slug"
    FEATURE ||--o{ OBSERVATION : described_by
    FEATURE ||--o{ FEATURE_RELATIONSHIP : "child of"
    FEATURE ||--o{ FEATURE_RELATIONSHIP : "parent of"
    SCENARIO ||--o{ SCENARIO : "parent_scenario_id"
    SCENARIO ||--o{ SCENARIO_DELTA : declares
    SCENARIO ||--o{ INDICATOR_RESULT_SET : "scenario_id (overlay)"
    SCENARIO ||--o{ FEATURE_RELATIONSHIP : "scenario_id (overlay)"
    SCENARIO_DELTA }o..|| FEATURE : "feature_add/remove (overlay)"
    SCENARIO_DELTA }o..|| OBSERVATION : "obs override/remove (overlay)"
    SCENARIO_DELTA }o..|| FEATURE_RELATIONSHIP : "rel add/remove (overlay)"
    INDICATOR_DEFINITION ||--o{ INDICATOR_INPUT : requires
    INDICATOR_DEFINITION ||--o{ INDICATOR_DEPENDENCY : depends_on
    INDICATOR_DEFINITION ||--o{ INDICATOR_RESULT_SET : runs
    INDICATOR_RESULT_SET ||--o{ INDICATOR_RESULT : contains
    FEATURE ||--o{ INDICATOR_RESULT : scored_by
    INGESTION_RUN ||--o{ INDICATOR_RESULT_SET : lineage
    REPORT_DEFINITION ||--o{ REPORT_RUN : runs
    REPORT_RUN ||--o{ FILE_ASSET : produces
```

The diagram shows the **per-project spatial DB** only. Control-plane tables (`projects`, `project_config_snapshot`, workflow runs; ADR 0026) reference per-project records via application-level identifiers (see [`02_DATABASE_ARCHITECTURE.md`](02_DATABASE_ARCHITECTURE.md)).

## Global `project_config_snapshot`

Stores immutable normalized configuration used for reproducible runs.

Minimum fields:

- `id`
- `project_id`
- `config_version`
- `config_hash`
- `config_json` — raw user intent (suitable for re-edit / re-export).
- `resolved_sources_json` — every `SourceSelection` resolved against the catalog at snapshot time (preset `default_params` merged, full `DatasetMetadata` frozen). Reports + indicator runs read this column so bundled-catalog revisions don't retroactively change the metadata an old snapshot cites.
- `source`
- `code_version` — `<git-sha-short>[-dirty]/<package-version>` of the process that validated the snapshot. Stamped at snapshot creation; complements (but is independent from) `indicator_result_set.code_version` which records what code *executed* a downstream run.
- `created_by`
- `created_at`

Rules:

- Snapshots are immutable.
- YAML import, web form save/apply, CLI, and API calls all use the same validation pipeline.
- Runs and ingestion attempts must reference the snapshot they used.
- The latest saved config is project intent; snapshots are execution evidence.

## `catalog.data_source`

Registers source identity **and structured dataset metadata**. Three orthogonal concerns are tracked as typed columns: *provenance* (where the bytes come from), *coverage* (what the data describes), and *citation/attribution* (used directly by reports). This separation replaces the legacy free-form-blob approach so reports branch on typed columns, not JSON paths. See [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), `DatasetMetadata`.

### Identity (NOT NULL)

- `id` — UUIDv7 primary key.
- `slot_name` — the user-facing identifier within the project's `ProjectConfig.sources` (e.g. `population`, `osm`, `gtfs.0`, `gtfs.1`, `custom_data.0`). Becomes the multi-instance discriminator: two GTFS feeds (metro + bus) get distinct `slot_name` values. Stable across the project lifetime.
- `provider` — the organization or service publishing the data (e.g. `GHS-POP`, `OpenStreetMap`, `user`).
- `storage_type` — `raster`, `vector`, `tabular`, `network`, `gtfs`.
- `integration_role` — `population`, `osm`, `gtfs`, `region`, `reference_benchmark`, `custom`.
- `loader` — which loader handled this source (application-level reference to the registered loader catalog by slug).
- `preset_id` — when populated, the `catalog.dataset_preset.id` from which metadata was inherited; null for custom uploads.

### Citation block — required for report rendering

These columns are **NOT NULL** because reports cannot cite anonymous data. They're populated either from the resolved `dataset_preset.metadata_json` (bundled selections) or from the user's `SourceSelection.metadata` (custom uploads). Resolution-time validation rejects selections that produce a null in any of: `title`, `attribution`, `license`, `citations_json`.

- `title` (NOT NULL) — display title, e.g. "Global Human Settlement Population".
- `short_name` (nullable) — for figure captions.
- `citations_json` (NOT NULL; `list[str]`, may be empty array but typed JSON is enforced) — multi-citation list (data citation + methodology paper, etc.). Typed JSON because list ordering and exact text matter; reports concatenate.
- `attribution` (NOT NULL) — e.g. "© European Commission JRC".
- `license` (NOT NULL) — SPDX identifier preferred (`CC-BY-4.0`, `ODbL-1.0`); free text accepted.
- `methodology_url` (nullable) — link to dataset methodology documentation.

### Coverage (queryable; nullable)

- `coverage_temporal_from` — date; what period the data describes (start). Distinct from `retrieved_at` (when fetched) and `upstream_version` (which edition).
- `coverage_temporal_to` — date; what period the data describes (end).
- `coverage_spatial` — free text: `Global`, ISO 3166-1 alpha-3 code, or a bbox literal.

### Provenance (filled by loader at first apply; snapshot-pinned; nullable until first fetch)

- `upstream_version` — e.g. `GHS-POP-2023A`, `Geofabrik 2024-03-15`. Replaces the legacy free-form `version`.
- `last_known_upstream_version` — free-text marker (ETag, release tag, last-modified) recorded at last successful ingestion. Used to detect upstream change without a full refetch.
- `retrieved_at` — UTC timestamp.
- `source_url` — origin URL.
- `storage_uri` — where the raw asset lives in our storage.
- `expected_update_frequency` — controlled vocabulary aligned with DCAT `accrualPeriodicity`: `continuous`, `daily`, `weekly`, `monthly`, `annual`, `irregular`, `static`. Drives UI freshness indicators.

### Free-form

- `notes_json` — small typed JSON for display-only metadata: limitations, caveats, contact info. Per the JSON-column policy: no planner / sync / worker code reads this.

### Lifecycle

- `created_at`

**Uniqueness** is `(slot_name, upstream_version)` within a per-project DB. `slot_name` distinguishes multi-instance loaders (e.g. two GTFS feeds get `gtfs.0` / `gtfs.1`), so two feeds at the same `upstream_version` do not collide. The repository port owns the exact upsert behavior. The `preset_id` column is denormalized: it lets the API return inherited-from information without joining on snapshot resolution history.

## `catalog.dataset_preset` (Layer A reference table)

Catalog-shipped dataset presets that users may select via `SourceSelection.preset` (see [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md)). This is **app-catalog data**, not user data — it ships with each app release, is read-only at runtime, and seeds `catalog.data_source` rows when first selected.

| Column | Type | Notes |
|---|---|---|
| `id` | text | snake_case stable slug, e.g. `ghs_pop_2023a`, `osm_geofabrik_planet_latest` |
| `loader` | text | which loader handles this preset; FK-style ref (by slug) to the registered loader catalog |
| `default_params_json` | json | loader-specific defaults; merged under user-supplied `params` at resolution time |
| `metadata_json` | json | a `DatasetMetadata` *template* — the citation, coverage, and a stable subset of provenance fields (`source_url`, `expected_update_frequency`, `update_cadence`-like values that are intrinsic to the dataset edition). Excludes fetch-time fields (`retrieved_at`, `last_known_upstream_version`, `storage_uri`) which are populated only by the loader at first apply. |
| `display_order` | int | for UI listings |
| `available_from` | date \| null | first app version that shipped this entry |
| `available_to` | date \| null | when removed (selecting a removed dataset id raises a clear error so old snapshots fail loudly) |

A snapshot stores the **resolved** `(loader, params, metadata)` triple inline — a removed preset id does not corrupt past snapshots; it only blocks new selections.

## `catalog.ingestion_run`

Records one attempt to load or derive canonical state.

**Granularity.** The logical model supports per-transformation-step lineage,
but current v1 records one `ingestion_run` per loader invocation. That row
carries the loader's ordered `transformation_steps` and is the lineage anchor
for all Raw, Standardized, and Curated outputs produced by that invocation.
Splitting this into one row per step is a compatible future refinement, not a
different data model.

Minimum fields:

- `id`
- `source_id`
- `orchestrator`
- `orchestrator_run_id` (stored as `phase_run_id`) — the phase that last produced
  or reused this run. A row is the latest state of one logical input, so a later
  phase that reuses it takes it over once its reuse holds (rehydrated, or derived
  again and completed): `IngestionRunRepository.record_reuse`. A failed reuse
  leaves it with the phase that last settled it. `list_by_phase_run` answers
  "which inputs did this phase use", reused ones included; the phase that first
  made a run is the earliest task naming it (`tasks.ingestion_run_id`).
- `transformation_step`
- `code_version`
- `idempotency_key` — deterministic hash; see "Ingestion idempotency" below.
- `source_content_sha256` — content hash of the upstream payload for this run (for `raw_fetch` steps); null for derived steps.
- `status`
- `started_at`
- `completed_at`
- `parameters_json`
- `details_json`
- `error`
- `config_snapshot_id`

Status values: `running`, `succeeded`, `failed`, `cancelled`.

### Ingestion idempotency

`idempotency_key` is a deterministic hash over a canonical, ordered serialization of:

1. `source_id`
2. `config_snapshot_id`
3. `transformation_step` / ordered `transformation_steps` for the loader invocation
4. `parameters_hash` (resolved loader parameters)
5. `source_content_sha256` for external inputs when present; for derived work, each upstream's output identity: the digests of what it stored (its output manifest), or, for an upstream that stored no rows or wrote files its consumers read (OSM), its `ingestion_run.id`. An upstream that recomputes to the same rows leaves its consumers' keys as they were.
6. The loader's own code identity (`loader_code_version(loader_cls)`): its module and every `ghsci` module it imports, transitively, plus the loader machinery every loader runs through (`ghsci/loaders/*.py`), plus the storage code it reads inputs and writes rows through (both adapters, chosen at run time, and the shared storage modules they import), plus the numeric and geometry library versions. `from pkg import submodule` reads the submodule, not what the package's `__init__` imports, so an edit to one loader keeps every other loader's key. Not the deployed commit, which every run row still records: a deploy that changes no code a loader runs keeps every key, so the next run reuses the loaders' output instead of rewriting identical data. Each module counts as its syntax tree without its docstrings, not its bytes, so an edit to a docstring or a comment keeps every key too (`_code_identity.canonical_source`; see `12_ORCHESTRATION.md`, "Idempotency at task dispatch").

The backend must enforce: **at most one `ingestion_run` row exists with a given `idempotency_key` in `status IN ('running', 'succeeded')`.** `failed` and `cancelled` rows are not constrained, so retries are always allowed.

Backend implementations:

- PostgreSQL: a partial unique index on `(idempotency_key) WHERE status IN ('running', 'succeeded')`.
- DuckDB (v1.5): partial unique indexes are **not supported by the engine**, so the invariant is enforced inside `IngestionRunRepository.start_ingestion_run` via read-modify-write under the per-project single-writer transaction. The repository raises `DuplicateIngestionError` on collision; Tier 3 tests exercise it against the v1 DuckDB backend (the in-memory adapter was removed — see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)), and a future PostgreSQL backend reuses the same contract.

Repositories surface a typed `DuplicateIngestionError` when a worker tries to start a run that violates the guard. The pipeline translates this into a "reuse" decision (return the existing successful run, or wait for the running one) rather than a failure.

This mirrors the indicator duplicate-run guard on `indicator_result_set` so concurrency semantics across the platform are consistent.

## `catalog.file_asset`

Registers durable files.

Minimum fields:

- `id`
- `source_id`
- `ingestion_run_id`
- `storage_uri`
- `format`
- `crs`
- `resolution`
- `bounds_json`
- `metadata_json`
- `created_at`

Files are assets, not canonical results by themselves.

## `catalog.ingestion_quarantine`

Holds records that failed validation during an ingestion run instead of silently dropping them. Inspectable from the UI; replayable as an explicit user action.

Minimum fields:

- `id`
- `ingestion_run_id`
- `record_kind` — `feature` | `observation` | `asset` | `tabular_row`
- `target_feature_type_slug` (nullable)
- `target_attribute_key` (nullable)
- `payload_json` — the original record (or a pointer to it for very large payloads)
- `error_code` — controlled vocabulary owned by [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), "Validation gate → `error_code` vocabulary on `ingestion_quarantine`". Canonical v1 set: `geometry_invalid`, `geometry_empty`, `geometry_off_region`, `crs_mismatch`, `null_required_field`, `value_out_of_range`, `unique_violation`, `referential_integrity_violation`, `schema_mismatch`, `parse_error`, `loader_specific`. Adding a code is additive (no DB migration); removing or renaming is a breaking change to the API surfaced through [`17_API_DESIGN.md`](17_API_DESIGN.md).
- `error_detail` — free-text diagnostic
- `expectation_id` (nullable) — references the specific expectation in the loader's `ExpectationSet` that failed
- `created_at`

Rules:

- Quarantine writes happen inside the same transaction as the ingestion_run state update, so a failed promote leaves the run + the quarantine rows in a consistent state.
- Quarantine rows are append-only. Replay creates a new ingestion_run; quarantine rows from prior runs are retained as audit history.
- The UI surfaces a per-run quarantine count and one-click drill-down to the offending records.
- The repository layer exposes paginated reads keyed by `(ingestion_run_id, error_code)`.

## `curated.feature_type`

Defines feature classes.

Minimum fields:

- `id`
- `type_slug`
- `name`
- `geometry_family`
- `description`
- `parent_type_slug` (nullable) — advisory: the feature_type that features of this type are typically contained in via `spatial_containment` relationships. For `sample_point`, `parent_type_slug='grid_cell'`. For `grid_cell`, `parent_type_slug='region'`. Used by the catalog API for type-level hierarchy advertising and by sync-time validation (a `grouped_by` declaration on an indicator input is checked against this field). It is metadata, not a hard constraint.
- `metadata_json`

Initial expected slugs (each with `parent_type_slug` advisory in parentheses where containment-style aggregation is the canonical pattern):

- `region` — top-level study area (no parent).
- `grid_cell` (parent: `region`) — analytical tessellation.
- `sample_point` (parent: `grid_cell`) — sample-point grain for accessibility indicators.
- `pt_stop` (parent: `grid_cell`) — public transport stop, written by `GtfsLoader`; containment relationship populated by the same loader for `grouped_by="grid_cell"` aggregations like "fraction of stops with frequent service per grid cell."
- `poi` (parent: `region`) — destination POIs derived from OSM by `PoiLoader`.
- `open_space` (parent: `region`) — public open space derived from OSM by `OpenSpaceLoader`.
- `network` — a single sentinel feature written by `NetworkLoader` whose `attributes_json` carries the nodes/edges GeoParquet paths + `target_crs`; the routable graph is rebuilt from those files at compute time (there are no per-node/per-edge feature rows).
- `custom_area` — a polygon of the user's own file (school district, suburb), written by `CustomAreasLoader`, clipped to the analysis region. No `spatial_containment` edges: a grid cell can sit in several areas, so the indicators resolve membership from geometry ([ADR 0020](../adr/0020-custom-area-grain.md)).

## `curated.feature`

Stores spatial objects with identity.

Minimum fields:

- `id`
- `feature_type_id`
- `source_id`
- `ingestion_run_id`
- `type_slug`
- `geometry`
- `name`
- `source_record_ref`
- `attributes_json`
- `valid_from`
- `valid_to`
- `is_current`
- `created_at`

Rules:

- Features should be in EPSG:4326 unless explicitly documented otherwise.
- A feature defines an object, not a measurement.
- Source identity and ingestion lineage must be preserved.
- **Current-row uniqueness:** at most one `curated.feature` row with `is_current = true` per `(feature_type_id, source_id, source_record_ref)`. PostgreSQL enforces via a partial unique index `WHERE is_current = true`. **DuckDB does not support partial unique indexes** (verified on v1.5; see `02_DATABASE_ARCHITECTURE.md` "DuckDB requirements"); the repository's bulk-upsert method enforces the invariant at the application layer (read-modify-write inside a transaction). The invariant is defined by the repository-port contract; Tier 3 tests exercise it against the v1 DuckDB backend (the in-memory adapter was removed — see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)), and a future PostgreSQL backend reuses the same contract. Direct `UPDATE … SET is_current = true` outside the `FeatureRepository.bulk_insert_features` / replace-current path is forbidden — the repository is the only legal way to flip the current bit, retiring old rows and inserting new in one atomic step.

## `curated.observation`

Stores measured or derived values about features.

Minimum fields:

- `id`
- `feature_id`
- `source_id`
- `ingestion_run_id`
- `attribute_key`
- `value_type`
- `value_numeric`
- `value_text`
- `value_json`
- `unit`
- `quality_flag`
- `lineage_json`
- `valid_from`
- `valid_to`
- `is_current`
- `created_at`

Rules:

- Observations are long-format.
- A value on the project grid (`grid_cell`), the population included, is never an observation: it is in a raster file, one per key, named by a row of `curated.grid_input` ([ADR 0028](../adr/0028-grid-values-are-stored-as-raster-files.md)). A batch that holds such a row is refused, and a missing or outdated layer is an error, never an empty or zero value.
- Exactly one value field is populated per row.
- **Current-row uniqueness:** at most one `curated.observation` row with `is_current = true` per `(feature_id, attribute_key)`. PostgreSQL enforces via a partial unique index `WHERE is_current = true`. **DuckDB does not support partial unique indexes** (verified on v1.5; see `02_DATABASE_ARCHITECTURE.md` "DuckDB requirements"); the repository's bulk-upsert method enforces the invariant at the application layer (read-modify-write inside a transaction). The invariant is defined by the repository-port contract; Tier 3 tests exercise it against the v1 DuckDB backend (the in-memory adapter was removed — see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)), and a future PostgreSQL backend reuses the same contract.
- Replacement must retire old current rows rather than overwrite them. The repository's `ObservationRepository.write_current_observations` is the only legal path to flip `is_current`; it retires-old + inserts-new in one atomic transaction, and keeps a current row that already says exactly what the write says (value, type, unit, flag, confidence, source and lineage; for an edge, endpoints, kind, metric, distance and metadata) instead of re-issuing it. The kept row keeps the run that wrote it. Its generation term moves only when a row actually changed, so an identical re-apply leaves indicator reuse keys alone. Direct `UPDATE … SET is_current = true` outside this path is forbidden.

## `curated.feature_relationship`

Stores typed relationships between features. The schema is general across multiple relationship kinds (containment, proximity, membership) and supports the standard relational bridge-table pattern (Kimball dimensional modeling), structurally identical to OMOP's `concept_relationship` and OSM's `relations` table.

Minimum fields:

- `id`
- `parent_feature_id` — references `curated.feature.id`. For containment kinds: the coarser feature (e.g. grid_cell). For proximity kinds: the "from" / source feature.
- `child_feature_id` — references `curated.feature.id`. For containment: the finer feature (e.g. sample_point). For proximity: the "to" / target feature.
- `relationship_kind` — controlled vocabulary; v1 enum has 3 values:
  - `spatial_containment` — child geometry contained in parent geometry; one-parent-per-child; transitive (descendants/ancestors recomputed on read). Used by every grid-cell and city-grain aggregation indicator.
  - `network_proximity` — child reachable from parent within a stated network distance via the project's pedestrian network. Many-to-many; non-transitive. Used by the accessibility indicators to persist nearest-N proximity sets across indicator runs.
  - `euclidean_proximity` — child within stated crow-flies distance. Many-to-many; non-transitive. Used for "buffer" semantics where network distance is not required.

The enum is closed but **additively extensible** — adding a new kind (e.g. `administrative_parent` for distinct administrative hierarchies, `aoi_membership` for v2 AOI features) is a controlled vocabulary extension, not a schema change.
- `relationship_metric` — nullable text. For proximity kinds, names the metric used (e.g. `network_walking`, `network_cycling`, `euclidean`). NULL for containment / membership kinds.
- `distance_m` — nullable numeric. For proximity kinds, the measured distance from parent to child in metres. NULL for non-proximity kinds. (Index requirement is in "Non-functional contracts" below.)
- `derived_from_ingestion_run_id` — references `catalog.ingestion_run.id`; lineage to the loader run that established this relationship.
- `valid_from`, `valid_to`, `is_current` — same temporal model as `feature` and `observation` (UTC; `valid_to IS NULL` = open-ended).
- `scenario_id` — nullable; baseline = `NULL`. v1 implements scenario overlay for relationships per `14_SCENARIO_ARCHITECTURE.md`: a scenario row supersedes a baseline row for the same identity tuple when read with `scenario_id` set.
- `is_removal` — boolean, default `false`. When `true`, this row records that the corresponding baseline relationship is *removed* under this scenario. Only meaningful when `scenario_id IS NOT NULL`; always `false` for baseline rows.
- `metadata_json` — per-relationship metadata (spatial-join method, edge-case flags such as "child geometry on parent boundary").
- `created_at`

Rules per kind:

| `relationship_kind` | Cardinality | Transitive | Uniqueness invariant for `is_current = true` |
|---|---|---|---|
| `spatial_containment` | one parent per child | yes (recomputed on read) | `(child_feature_id, relationship_kind, scenario_id)` |
| `network_proximity` | many-to-many | no | `(parent_feature_id, child_feature_id, relationship_kind, relationship_metric, scenario_id)` |
| `euclidean_proximity` | many-to-many | no | `(parent_feature_id, child_feature_id, relationship_kind, relationship_metric, scenario_id)` |

PostgreSQL enforces uniqueness via a partial unique index `WHERE is_current = true` over the discriminator columns shown. DuckDB v1.5 does not support partial unique indexes, so `FeatureRelationshipRepository.bulk_upsert_current_relationships` enforces the invariant at the application layer (same pattern as `feature` and `observation` current-row uniqueness).

Other rules:

- The repository's `bulk_upsert_current_relationships` is the only legal write path; direct `UPDATE … SET is_current = true` is forbidden.
- Replacement retires old current rows (`valid_to = now()`, `is_current = false`) in the same transaction as the new insert.
- For transitive kinds (currently `spatial_containment`), transitive descendants are **recomputed on read** (see "Transitive containment reads" below) — there is no materialized closure table. Cycle prevention on write walks the base edges.
- `parent_feature_id` and `child_feature_id` must reference features whose `feature_type.parent_type_slug` advisory is consistent with containment-kind relationships — sync warns at startup if a loader produces features without producing the expected relationship rows.

## Transitive containment reads — recomputed on read

`spatial_containment` is transitive: callers need "all sample points within this region, regardless of the intermediate grid_cell layer". There is **no materialized closure table** — transitive descendants are recomputed on read by a recursive CTE over the base `curated.feature_relationship` edges (both adapters).

Cycle prevention on write walks the same base edges (`assert_acyclic_containment`). The read method (`list_descendant_ids_of`, baseline only) returns the descendant ids, filtered by feature type in SQL when asked; `max_depth` caps the walk inclusively.

**Why no closure table.** Containment hierarchies are shallow — only `region → grid_cell → sample_point` (depth ≤ 2) at single-city scale — and the only transitive read is the reporting scope's id set (the worker's `grouped_by` resolves a single direct-parent level and rejects transitive grouping). A materialized closure was the riskiest, most-duplicated code in the storage layer; deleting it and recomputing on read (sub-millisecond at depth ≤ 2) removes a class of maintenance bugs. With DuckDB the single v1 adapter (the in-memory adapter — and its cross-adapter byte-equality regression test — were removed; see `docs/adr/0001-eliminate-in-memory-storage-adapter.md`), the recursive CTE stands alone as the canonical transitive read.

> **Superseded design (never implemented).** Earlier drafts specified a `curated.feature_relationship_closure` table maintained by a four-case Celko closure-update algorithm (with a `path_json` column), plus scenario-tagged closure rows and `is_removal` "shadow-retirement" rows for scenario overlays. None of that shipped: scenarios always recomputed transitive closure on read (BFS over the effective overlay edge set), and no closure row was ever written with a non-null `scenario_id`. The recompute-on-read design above replaces it for baseline too.

### Transitive reads under scenario overlay

Reads under `scenario_id=S` apply the relationship overlay (`relationship_add` / `relationship_remove` deltas along S's ancestor chain via `ScenarioRepository.resolve_ancestor_chain`) to the baseline edge set, then recompute the closure via the same shared BFS over the *effective* edges. A cycle introduced by the overlay raises `CycleDetectedError`. Bounded by the scenario's delta-set size + base edge count (depth ≤ 2, ≤ 100 deltas → sub-second).

## `catalog.scenario`

Registers a named scenario (a what-if overlay on baseline canonical state). Implemented in v1 (graduated from the prior reservation — see `14_SCENARIO_ARCHITECTURE.md`).

Minimum fields:

- `id`
- `project_id` — references the global `projects` table
- `name` — project-unique
- `description`
- `parent_scenario_id` — nullable; references `catalog.scenario.id`. Allows derived scenarios ("Scenario B = Scenario A + extra parks"). Maximum chain depth in v1 is **5** (a hard cap enforced at write time; raising it is a v2 schema/perf decision, not a per-project knob).
- `config_snapshot_id` — references `project_config_snapshot.id`; the snapshot in which this scenario was declared.
- `created_by`
- `created_at`

Rules:

- A scenario belongs to exactly one project.
- A scenario is **immutable once any `indicator_result_set` references it**. Modifying creates a new scenario id; the old scenario continues to be queryable for historical results.
- Cycles via `parent_scenario_id` are rejected at write time.

## `curated.scenario_delta`

Stores the per-row changes that make up a scenario. The repository applies deltas as overlays at read time over baseline canonical state.

Minimum fields:

- `id`
- `scenario_id` — references `catalog.scenario.id`
- `delta_kind` — enum: - `feature_add` — a new feature - `feature_remove` — retires a baseline feature under this scenario - `observation_override` — replaces a baseline observation value - `observation_remove` — retires a baseline observation under this scenario - `relationship_add` — adds a feature_relationship - `relationship_remove` — retires a baseline feature_relationship under this scenario
- `target_feature_type_slug` — nullable; required for `feature_add` (declares the type of the new feature).
- `target_feature_id` — semantics depend on `delta_kind`:
  - For `feature_remove`, `observation_override`, `observation_remove`: NOT NULL — the baseline `feature.id` to mask / override.
  - For `feature_add`: NOT NULL — the **new feature's UUIDv7 id** (chosen client-side at delta-write time so downstream relationship-add deltas can reference it). Indicators querying under the scenario see this id alongside baseline ids; baseline reads do not.
  - For `relationship_add`: NULL — the new relationship row goes in `payload_json`; no single feature is the "target".
  - For `relationship_remove`: NOT NULL when the targeted baseline relationship has a one-parent-per-child kind (containment); otherwise NULL with full identifiers in `payload_json`.
- `target_attribute_key` — nullable; required for `observation_override` and `observation_remove`. On a grid square they change the value of the grid layer of that key, for this scenario's readers only.
- `payload_json` — the new feature row, the override observation value, the new relationship row, etc.
- `derived_from_ingestion_run_id` — nullable; the ingestion run that applied this delta (if a loader runs under a scenario and produces deltas as side-effects)
- `created_at`

Rules:

- Deltas are append-only per scenario. To "remove a delta," create a new scenario.
- A scenario's resolved view is computed by the repository at read time:
  ```
  scenario_view(scenario_id) :=
    (baseline ∪ adds_for_ancestor_scenarios) − removals_for_ancestor_scenarios
  ```
with overrides taking precedence over adds, and the chain walked through `parent_scenario_id` (so deltas from the scenario's parent chain are inherited).
- Repository read methods apply this overlay automatically when the caller passes `scenario_id`.
- Bounded depth: the chain length is capped (default 5) to keep overlay-resolution time bounded.

## `curated.indicator_definition`

Stores synced indicator definitions. This is the canonical catalog table for what an indicator is, independent of any one run.

Minimum fields:

- `id`
- `slug`
- `name`
- `description`
- `category`
- `version`
- `status`
- `computation_kind`
- `implementation_ref`
- `result_grain`
- `applies_to`
- `value_type`
- `unit`
- `valid_min`
- `valid_max`
- `aggregation_method`
- `parameters_json`
- `materializations_json`
- `metadata_json`
- `synced_at`

The Python decorator remains the authoring source in v1. The catalog is the runtime/read-side contract.

Rules:

- `slug` is the stable public identifier.
- `status` supports `active`, `deprecated`, and `experimental`.
- `computation_kind` supports at least `direct`, `derived`, and `composite`.
- `implementation_ref` points to the Python function or plugin entrypoint.
- `result_grain` names the feature type the result is written for, such as `grid_cell`, `region`, or `custom_area`.
- `applies_to` lists compatible feature types when an indicator can run at multiple grains.
- `materializations_json` describes optional artifacts such as GeoParquet, COG, or map layers. It is not the canonical result.

## `curated.indicator_input`

Declares the canonical inputs an indicator needs. This is the replacement for old layer-only thinking.

Minimum fields:

- `indicator_slug`
- `input_alias`
- `input_kind`
- `required`
- `feature_type_slug`
- `observation_attribute_key`
- `dependency_indicator_slug`
- `asset_role`
- `cardinality`
- `filters_json`
- `metadata_json`

Rules:

- `input_kind` supports `feature`, `observation`, `indicator_result`, `asset`, and `parameter`.
- `input_alias` is what the compute function receives.
- Feature inputs reference feature types.
- Observation inputs reference attribute keys and optional feature types.
- Indicator-result inputs reference another indicator slug.
- Asset inputs are allowed for low-level ingestion/processing indicators, but published analytical indicators should prefer features, observations, or prior indicator results.
- The planner can use `indicator_input` to determine missing prerequisites, stale inputs, and UI requirements.

## `curated.indicator_dependency`

Stores the indicator-to-indicator dependency graph. This is a planning shortcut and composite-weight table derived from `indicator_input` entries where `input_kind = indicator_result`.

Minimum fields:

- `indicator_slug`
- `depends_on_slug`
- `dependency_role`
- `weight`
- `metadata_json`

Rules:

- Dependencies come from decorator metadata in v1.
- Cycles are invalid.
- Weighted composites should have all weights present and summing to 1.0.

## `curated.indicator_result_set`

Stores metadata for one batch of indicator results. This avoids repeating run, parameter, config, and lineage metadata on every feature row.

Minimum fields:

- `id` — UUIDv7.
- `indicator_slug`
- `task_id` — application-level reference to `tasks.id` in the global orchestration DB (the task that opened this result_set). Replaces the legacy `job_id` field from the pre-rebuild schema.
- `scenario_id` — nullable; baseline = `NULL`. Active in v1; participates in the duplicate-run guard and the input fingerprint (see below).
- `source_ingestion_run_id` — nullable; references the dominant upstream `ingestion_run` in the lineage chain. Full lineage map lives in `lineage_json`.
- `config_snapshot_id` — references the global `project_config_snapshot.id` used.
- `parameters_hash`
- `parameters_json`
- `input_fingerprint`
- `code_version`
- `status` — `running`, `succeeded`, `failed`, `stale`, `cancelled`.
- `lineage_json` — always carries `methodology` (version, `label`,
  `policy_sha256`, and for `legacy_v4_16` `sub_version` and `aligned`) and
  `software` (the versions it was computed with, by name). See
  [`10_INDICATOR_EXECUTION.md`](10_INDICATOR_EXECUTION.md), step 4. Neither is
  part of any hash, so a set written before they existed is identified by its
  version name alone.
- `created_at`
- `completed_at`

Rules:

- One result set represents one logical execution of one indicator.
- Result sets can be `running`, `succeeded`, `failed`, `stale`, or `cancelled`.
- Result rows reference the result set. A result on the project grid has no rows: the set names its raster file (`grid_layer_digest`) and the grid the file is of (`grid_digest`) ([ADR 0028](../adr/0028-grid-values-are-stored-as-raster-files.md)). Both are null for every other set.
- Recomputing an indicator creates a new result set. Result sets are immutable
  compute/cache records; serving state changes only through generation
  publication rather than per-set mutation.

### Atomic result publication

Three small relations separate build state from serving state:

- `indicator_result_generation` identifies one successful analysis generation
  for a scenario/network-mode scope, and the grid it was published on
  (`grid_digest`): a run that fails in part replaces it only when the grid has changed;
- `indicator_result_generation_member` is its immutable slug-to-result-set
  manifest;
- `indicator_result_publication` is the single mutable pointer for that scope.

The orchestrator validates that every manifest member succeeded, belongs to the
same scenario/network-mode scope, and has a unique indicator slug. It then writes
the immutable manifest and replaces the pointer in one transaction. API, tile,
export, and workspace reads join from this pointer, so they observe either the
complete previous generation or the complete replacement—never a per-indicator
mixture. A cancelled replacement leaves the pointer unchanged, and so does one in
which an indicator failed, unless no result of the current grid is served: then what
succeeded is published (ADR 0028, decision 6).

Cache reuse and in-run dependency resolution bind each upstream input to the
*build* result set that upstream produced in the same run (computed, reused, or
re-adopted on resume), which is not yet published. Serving surfaces use only the
published view. This explicit split prevents private sibling results from being
invisible to downstream indicators without leaking them to users. The binding is
to this run's set, never to the newest succeeded one: after a failed run that can
be a set that was never published, and a consumer computed from it would be
published beside a different upstream.

### Scenario semantics

The `scenario_id` column declared above participates in two cross-cutting mechanisms:

1. The **duplicate-run guard** (next section) — composite uniqueness over `(indicator_slug, input_fingerprint, scenario_id)` so concurrent runs against different scenarios never collide on cache reuse.
2. The **input fingerprint** (defined further below) — `scenario_id` is one of the hash inputs so two runs against different scenarios produce distinct fingerprints by construction.

Baseline runs leave `scenario_id = NULL`. Cross-cutting story owned by [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md).

### Concurrency / duplicate-run guard

To prevent two workers from racing on the same logical execution, the backend must enforce: **at most one `indicator_result_set` row exists with a given `(indicator_slug, input_fingerprint, scenario_id)` in a non-terminal or successful state.** Operationally this is a partial uniqueness constraint over rows where `status IN ('running', 'succeeded')`. `failed` and `cancelled` rows are not constrained, so retries are always allowed.

`scenario_id IS NULL` participates in the guard as a stable sentinel for baseline (so two concurrent baseline runs of the same indicator with the same fingerprint cannot both open).

Backend implementations:

- PostgreSQL: a partial unique index on `(indicator_slug, input_fingerprint, COALESCE(scenario_id, '00000000-0000-0000-0000-000000000000')) WHERE status IN ('running', 'succeeded')`.
- DuckDB (v1.5): partial unique indexes are not supported; the invariant is enforced inside `IndicatorResultRepository.open_result_set` via read-modify-write under the per-project single-writer transaction. The repository raises `DuplicateRunError` on collision. The duplicate-run guard is a repository-port contract; Tier 3 tests exercise it against the v1 DuckDB backend (the in-memory adapter was removed — see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)), and a future PostgreSQL backend reuses the same contract.

Repositories surface a typed `DuplicateRunError` when a worker tries to open a result_set that violates the guard; the worker translates this into a "reuse" decision (the planner's fingerprint hit path) rather than a failure.

### `input_fingerprint` definition

`input_fingerprint` is a deterministic hash that identifies the *exact* set of canonical inputs and parameters that produced a result set. The planner uses it to decide whether an existing result set is still valid for a new request, and the worker stamps it on the result set before kernel execution so identical recomputations are detectable.

The hash is computed over a canonical, ordered serialization of:

1. `indicator_slug`
2. Indicator `version` string (taken from the synced definition).
3. `scenario_id` — the scenario the run is computed against, or a stable sentinel for baseline (e.g. the all-zeros UUID). Always included so two runs against different scenarios produce different fingerprints, and baseline reuse never collides with scenario reuse.
4. `parameters_hash` — a stable hash of the resolved parameter object after defaults are applied and config-snapshot overrides are merged (including any scenario-level parameter overrides).
5. The ordered list of resolved inputs, one tuple per declared `indicator_input.input_alias`: - `input_alias` - `input_kind` (`feature` | `observation` | `indicator_result` | `asset` | `parameter`) - source identity for that kind: - `feature`: `feature_type_slug` + the set of `ingestion_run_id`s that produced the current features of that type. - `observation`: `attribute_key` + `feature_type_slug` (if scoped) + the set of `ingestion_run_id`s that produced the current observations. - `indicator_result`: `dependency_indicator_slug` + the digest of the values the upstream result set stored (`values_sha256` in its `lineage_json`), or, for a set computed before that digest existed, its `indicator_result_set.id` and `input_fingerprint`. - `asset`: `file_asset.id`. - `parameter`: not duplicated here (already covered by `parameters_hash`). - `valid_at` (the temporal slice the worker resolved against, or `null` if temporal scoping is not used).

V1 uses **lineage-based identity** for canonical inputs (ingestion-run IDs, or the generations that stand for them, and asset IDs) rather than content hashes of their rows. This is cheaper and trusts upstream lineage; an identical re-derive keeps the rows and their lineage, so it moves nothing. An upstream indicator result set is the exception: it is identified by the content hash of its values (on the grid, its layer's digest), because its id and fingerprint move on every recompute, and keying on them invalidated every consumer of an upstream that recomputed to the same values (early cutoff, `12_ORCHESTRATION.md`, "Idempotency at task dispatch").

The exact hash function and serialization format are an implementation decision, but the input set above is stable contract. Backends must use the same composition to remain interchangeable.

## `curated.indicator_result`

Stores user-facing computed metric values, one row per feature and result set. A row on a grid square is refused: a result on the grid is a raster file named by its result set, and a missing or outdated file is an error, never an empty or zero value.

Minimum fields:

- `id`
- `result_set_id`
- `feature_id`
- `value_type`
- `value_numeric`
- `value_text`
- `value_json`
- `unit`
- `quality_flag`
- `confidence`
- `status`
- `lineage_json`
- `computed_at`

Rules:

- Indicator results are long-format.
- File outputs are optional materializations, not the canonical result.
- Scenario behavior is **active in v1**: `indicator_result_set.scenario_id` is populated for scenario applies, `NULL` for baseline. The duplicate-run guard's composite uniqueness includes `scenario_id`. See [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md).
- Result rows inherit indicator slug, parameters, config snapshot, code version, and `scenario_id` through `result_set_id`.
- **`feature_id` integrity** — DuckDB v1.x blocks UPDATE on a parent row whose PK is referenced by a child FK, even when the updated column is unrelated. The SQL FK on `curated.indicator_result.feature_id → curated.feature.id` is therefore omitted in v1; integrity is enforced at the application layer by `IndicatorResultRepository.write_indicator_results`, which validates every distinct `feature_id` against `curated.feature` inside the same `atomic()` transaction before inserting any row. The v1 DuckDB backend (now the single persistence implementation — see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)) applies this check; a row referencing a nonexistent feature raises `NotFoundError`. The v2 / PostgreSQL backend reintroduces the SQL FK.

### Value-column-union invariant

`value_type` discriminates which value column is populated. Exactly one of `value_numeric`, `value_text`, or `value_json` carries the value; the others are `NULL`.

| `value_type` | Populated column | Other columns |
|---|---|---|
| `numeric`, `integer`, `boolean` (encoded as 0/1) | `value_numeric` | `value_text`, `value_json` `NULL` |
| `text`, `categorical` | `value_text` | `value_numeric`, `value_json` `NULL` |
| `object`, `array`, `geometry-as-json` | `value_json` | `value_numeric`, `value_text` `NULL` |

This is a hard invariant: backends must enforce it (CHECK constraint, trigger, or repository-port validation, depending on backend capabilities). Indicator kernels return typed `IndicatorResultRow` tuples and the worker selects the correct column based on the indicator's declared `value_type`. Changing `value_type` for an existing indicator is a breaking change (see `09_INDICATOR_LIFECYCLE.md`).

### `quality_flag` and `confidence` vocabulary (v1)

`quality_flag` is a short string drawn from a small controlled vocabulary so consumers can reason across indicators without reading each kernel.

| Value | Meaning |
|---|---|
| `null` | No quality concern recorded; the value is the indicator's normal output. |
| `ok` | Explicitly verified to be within expected quality bounds (use sparingly; rare in practice). |
| `low_coverage` | The kernel produced a value but the resolved inputs covered less of the feature than the indicator's typical threshold. |
| `imputed` | One or more required input values were filled in from a model or default rather than measured. |
| `interpolated` | The value was derived by spatial or temporal interpolation rather than direct measurement. |
| `suspect` | The kernel produced a value but flagged it as outside expected validity (e.g. `valid_min`/`valid_max`). |

The vocabulary above is **closed in v1**. Adding a value requires a coordinated edit to: this table, the `Literal` type in the indicator IDL ([`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md)), and the static-lookup payload returned by `GET /api/v1/catalog/enums` (`quality_flags` key). Ad-hoc free-text values are forbidden — they would silently break consumer reasoning across indicators.

`confidence`, where used, is a numeric `[0.0, 1.0]` interpreted by the indicator. The decorator's documentation must define what the value means for that indicator (coverage fraction, model confidence, weight-schema coverage, etc.); there is no platform-wide semantic.

### Lineage chain

Every indicator value must be traceable back to the exact configuration and inputs that produced it. The chain is:

```
indicator_result
  ↓ result_set_id
indicator_result_set
  ↓ config_snapshot_id, source_ingestion_run_id, parameters_json, code_version, input_fingerprint
project_config_snapshot, catalog.ingestion_run(s), catalog.file_asset(s)
```

A consumer should be able to start from any `indicator_result` row and recover: the indicator definition (via `result_set.indicator_slug`), the parameters and config used (via `result_set.parameters_json` and `result_set.config_snapshot_id`), the source data state (via the upstream ingestion runs referenced by the resolved inputs and recorded in `result_set.lineage_json`), and the code that ran (via `result_set.code_version`).

Repositories must populate this chain on every result-set write. Optional row-level `lineage_json` on `indicator_result` is for cases where a single result-set contains rows whose individual provenance differs (e.g. mixed sources within one batch). It does not replace the result-set chain.

## Serving views

Minimum v1 serving views:

- `serving.feature_v`: current features with feature type metadata.
- `serving.observation_current_v`: current observations joined to feature type.
- `serving.indicator_definition_v`: synced indicator definitions.
- `serving.indicator_input_v`: indicator input contracts.
- `serving.indicator_result_set_v`: result-set metadata for the one atomically
  published generation in each scenario/network-mode scope.
- `serving.indicator_result_current_v`: current indicator results with feature metadata. It holds rows only, so no result on the grid; those are read through `GridLayers`.
- `serving.indicator_result_compare_v`: per-`(scenario_id, indicator_slug)` comparison view + `ServingRepository.list_indicator_compare`, which compares results on the grid in Python, from their two layers. The HTTP scenario-compare endpoint that wrapped it was parked in slice 2c (the view/repository remain); see `14_SCENARIO_ARCHITECTURE.md` "Status".

Serving views are the preferred read interface for APIs, tiles, and workers. They are logical contracts. DuckDB may implement them as views; a later PostgreSQL backend may implement them as views, materialized views, or functions as long as repository/API behavior is equivalent.

## Non-functional contracts (indexes and hot read paths)

The logical model is backend-neutral, but every backend must guarantee acceptable performance on the following hot read paths. Each backend adapter chooses the physical mechanism (B-tree index, expression index, materialized view, partition); the contract is the access pattern, not the SQL.

| Operation | Hot path | Required performance posture |
|---|---|---|
| Resolve current observations for an indicator input | `(attribute_key, feature_type_slug)` filtered by `is_current = true` | Index-supported point/range lookup; not a full scan. |
| Resolve current features by type | `feature_type_id` (or `type_slug`) filtered by `is_current = true` | Index-supported. Spatial filters (when used) must use a spatial index. |
| Look up upstream indicator results for a composite | `(result_set_id)` and private-build `(indicator_slug, status='succeeded', latest)` | Index-supported. Serving lookup starts at the constant-size publication pointer and immutable manifest; it does not rank result history. |
| Fingerprint hit-check at plan time | `(indicator_slug, input_fingerprint, scenario_id)` filtered by `status IN ('running','succeeded')` | Index-supported; this is also the duplicate-run guard composite key. |
| Materialization cache hit | `(role='materialization', source_indicator_result_set_id)` on `file_asset` | Index-supported. |
| Resolve children of a parent feature for `grouped_by` (single level) | `(parent_feature_id, relationship_kind)` filtered by `is_current = true` on `feature_relationship`; equivalent reverse lookup on `(child_feature_id, relationship_kind)` | Index-supported. |
| Resolve transitive descendants for multi-level `grouped_by` | recompute on read by walking `feature_relationship` from `(parent_feature_id, relationship_kind)` filtered by `is_current = true` | Recursive CTE in the duckdb adapter (the single v1 backend); the shared BFS helper backs the scenario overlay's delta walk. Depth ≤ 2 at single-city scale so a read-time walk is sub-millisecond. No materialized closure table. |
| Resolve proximity within distance threshold | `(parent_feature_id, relationship_kind, relationship_metric)` with `distance_m <= max_distance` filter on `feature_relationship` | Compound index on `(parent_feature_id, relationship_kind, relationship_metric, distance_m)`. |
| Resolve scenario overlay reads | All `feature` / `observation` / `feature_relationship` reads with `scenario_id` parameter | Index-supported on `(scenario_id, feature_type_id)` and equivalents; overlay union performed via repository, not application code. |

Backends that cannot meet a contract must document the gap; clients should not have to know which backend they are talking to in order to get predictable read performance.

### Quantitative performance budgets (v1 targets)

The qualitative "index-supported" rule above is binding; the budgets below are *additionally* binding as v1 acceptance criteria. They are expressed as p99 single-query latencies on city-scale data (reference workload: 1 region × ~10⁴ grid cells × ~10⁵ sample points × ~10⁴ destinations × ~10⁶ observations) on a laptop-class machine (8-core, 16 GB RAM, NVMe SSD).

| Operation | p99 budget (city-scale, single query) |
|---|---|
| `list_current_observations((attribute_key, feature_type_slug))` | ≤ 50 ms |
| `list_current_features(feature_type_slug, spatial filter)` | ≤ 100 ms |
| `list_descendant_ids_of(ancestor_feature_id, "spatial_containment")` (recompute-on-read, baseline) | ≤ 50 ms |
| Indicator duplicate-run guard lookup | ≤ 10 ms |
| Full scenario overlay resolution (depth 5, ≤ 10⁴ baseline + delta rows total) | ≤ 1 s |
| Indicator result_set bulk write (10⁵ rows) | ≤ 10 s |
| Apply-DAG construction (≤ 50 nodes) | ≤ 500 ms (orchestration concern; cross-listed here because the planner reads catalog tables; canonical home is [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md)) |

Aggregate budgets:
- A baseline city-scale apply (population vertical slice, single indicator) completes in **≤ 5 minutes** on the reference machine end-to-end.
- A scenario-tagged apply against an unchanged baseline (no fingerprint changes) completes in **≤ 30 seconds** end-to-end (all tasks reuse via duplicate-run guard).

These are starting budgets, refined by Phase 6 measurement. Backends that cannot meet a budget must surface the gap in their adapter documentation; integrators should not silently absorb a 10× regression.
