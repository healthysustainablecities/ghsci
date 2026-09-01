# Storage Abstraction

GHSCI is DuckDB-first in v1, but application code must not be DuckDB-bound. The storage backend is an implementation detail behind repository interfaces. A future PostgreSQL/PostGIS backend should be addable by implementing the same ports, not by rewriting indicators, pipelines, APIs, or UI code.

## Design rule

Domain code depends on repository contracts, not concrete databases.

```mermaid
flowchart TD
    api["API services"] --> ports["Repository interfaces / storage ports"]
    orch["Orchestrator workers<br/>(loaders + indicators)"] --> ports
    reports["Report renderers"] --> ports
    tiles["Tile / read services"] --> ports

    ports --> duck["DuckDB implementation<br/>default v1"]
    ports -. later .-> pg["PostgreSQL/PostGIS implementation"]
    ports -. later .-> other["Other backend"]
```

Allowed in domain/application code:

- Calling repository methods.
- Reading from serving-view abstractions exposed by repositories.
- Passing transaction/session handles through a storage manager.
- Referring to logical schemas, tables, feature types, and indicator slugs.

Not allowed in domain/application code:

- Importing `duckdb` directly for canonical persistence.
- Building backend-specific SQL inside indicators.
- Depending on DuckDB-only data types or functions outside backend adapters.
- Reading project DB files directly from API or indicator code.

## Backend selection

Backend selection lives in `DeploymentConfig.storage` (per [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md), Layer A1). Pydantic `BaseSettings` reads it from environment variables using `env_prefix='GHSCI_'` and `env_nested_delimiter='__'`:

V1 default:

```text
GHSCI_STORAGE__BACKEND=duckdb
```

Future-compatible examples:

```text
GHSCI_STORAGE__BACKEND=postgres
GHSCI_STORAGE__DSN=postgresql://...
```

The architectural requirement is stable: backend choice is configuration, not application-code branching.

## Repository ports

The v1 inventory splits into two tiers (per [`02_DATABASE_ARCHITECTURE.md`](02_DATABASE_ARCHITECTURE.md), "Database boundary"):

**Global tier** (one DB per process; `StorageManager.open_global_backend()`):

- `ProjectConfigRepository` — `projects` + immutable `project_config_snapshot`.

**Per-project tier** (one DB file per project; `StorageManager.open_project_backend(project_id)` returns a project-scoped handle, so individual methods don't take a `project_id` parameter unless they cross the global/per-project boundary — currently only `ScenarioRepository.create_scenario` and `ScenarioRepository.list_scenarios`):

- `DatasetPresetRepository` — read-only over `catalog.dataset_preset` (the Layer A reference catalog of selectable preset templates per [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md)).
- `SourceCatalogRepository` — `catalog.data_source` (registered sources, with structured metadata that reports read directly).
- `IngestionRunRepository` — `catalog.ingestion_run` lifecycle.
- `IngestionQuarantineRepository` — `catalog.ingestion_quarantine` reads (replays from quarantine; surfaces per-run quarantine summaries to the API). Writes to quarantine happen inside `IngestionRunRepository.complete_ingestion_run` so they share a transaction with the run state update.
- `FileAssetRepository` — `catalog.file_asset` (Raw, Standardized, materialization, report assets).
- `FeatureTypeRepository` — `curated.feature_type` registry (idempotent on `type_slug`). Owned separately from `FeatureRepository` because the type registry is upserted at loader-startup time, distinct from feature-row writes.
- `FeatureRepository` — `curated.feature` writes + scenario-aware reads.
- `FeatureRelationshipRepository` — typed parent/child relationships between features. v1 kinds: `spatial_containment`, `network_proximity`, `euclidean_proximity` (closed enum, additively extensible without schema migration). Backs cross-grain aggregation indicators via the `grouped_by` typed input and accessibility loaders via proximity edges. See `06_CANONICAL_DATA_MODEL.md`, "`curated.feature_relationship`".
- `ObservationRepository` — `curated.observation` long-format writes + scenario-aware reads.
- `IndicatorCatalogRepository` — `curated.indicator_definition` / `_input` / `_dependency` (synced from the Python registry).
- `IndicatorResultRepository` — `curated.indicator_result_set` + `curated.indicator_result`; owns the duplicate-run guard (composite key `(indicator_slug, input_fingerprint, scenario_id, network_mode)` — the result-set finders accept both nullable dimensions) and bulk-write atomicity.
- `ReportCatalogRepository` — `curated.report_definition` (synced from the Python `@report` registry).
- `ReportRunRepository` — `curated.report_run` lifecycle and lookups.
- `ServingRepository` — read-only access over `serving.*` views.
- `ScenarioRepository` — **active in v1**. Owns CRUD on `catalog.scenario` and append-only writes to `curated.scenario_delta`. See [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md).

The list grows additively as the canonical schema grows; adding a port is a localized change (one Protocol + one adapter + one contract test suite).

`OsmPbfNetworkReader` is a read-only source adapter port rather than a
canonical persistence repository. It accepts a typed network profile and a
guarded polygon, then returns minimal directed node/edge tables plus extraction
statistics. PBF decoding and DuckDB SQL remain in
`storage/duckdb/osm_network.py`; component filtering, simplification,
truncation, projection, and canonical hashing remain in the backend-neutral
spatial core. This boundary prevents the fast network builder from coupling
scientific processing to DuckDB while avoiding a NetworkX object graph during
construction.

`ScenarioRepository` operations:

- `create_scenario(*, project_id, name, description, parent_scenario_id=None, config_snapshot_id, created_by) -> ScenarioId`
- `get_scenario(scenario_id) -> Scenario`
- `list_scenarios(project_id) -> Iterable[Scenario]`
- `add_delta(scenario_id, delta: ScenarioDelta) -> None` — append-only; rejects writes once any `indicator_result_set` references the scenario (immutability rule)
- `list_deltas(scenario_id) -> Iterable[ScenarioDelta]` — for scenario inspection / UI
- `resolve_ancestor_chain(scenario_id) -> list[ScenarioId]` — walks `parent_scenario_id` up to bounded depth; cycle detection at creation prevents loops

### Scenario-aware read methods (v1 active)

Every repository read method that returns canonical state (`FeatureRepository`, `FeatureRelationshipRepository`, `ObservationRepository`, `IndicatorResultRepository`, the corresponding `ServingRepository` reads) **accepts an optional `scenario_id` parameter, defaulting to `None` (baseline)**.

When `scenario_id` is non-null, the repository **applies the scenario overlay** at read time:

1. Resolve the scenario's ancestor chain via `ScenarioRepository.resolve_ancestor_chain`.
2. Read baseline rows.
3. Apply delta operations from the chain in order: adds union with baseline, removes filtered out, overrides supersede baseline.
4. Return the unified view to the caller.

Application code never composes overlays manually. The repository is the only layer that knows scenarios exist beyond the `ScenarioRepository` itself.

Write methods (e.g. `bulk_insert_features`, `bulk_upsert_current_observations`, `bulk_upsert_current_relationships`) are **baseline-only**. Scenario state is written through `ScenarioRepository.add_delta` as typed delta rows, never through the baseline write methods. This separation prevents accidental scenario state from leaking into baseline canonical tables.

Each port is operation-shaped. It exposes domain operations rather than generic SQL execution.

Examples:

- `register_or_get_source(*, slot_name, provider, integration_role, ...)` — returns the existing `data_source` row for the project's `(slot_name, upstream_version)` pair or creates a new one. Multi-instance loaders pass distinct `slot_name`s (`gtfs.0`, `gtfs.1`) so two feeds at the same upstream version do not collide. See [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md), "`catalog.data_source`".
- `start_ingestion_run(...)` / `complete_ingestion_run(...)`
- `register_file_asset(...)`
- `upsert_feature_type(...)` (on `FeatureTypeRepository`)
- `bulk_insert_features(...)`
- `bulk_upsert_current_observations(...)`
- `bulk_upsert_current_relationships(...)` — atomic insert of base rows + retire-current; cycles rejected by walking the base edges (transitive closure is recomputed on read, not materialized)
- `list_children_of(parent_feature_id, *, relationship_kind, child_type_slug=None, scenario_id=None)` — single-level direct children
- `list_parent_of(child_feature_id, *, relationship_kind, scenario_id=None)` — direct parent (for one-parent kinds)
- `list_relationships_by_kind(*, relationship_kind, child_type_slug, scenario_id=None)` — all current rows of a kind
- `list_descendants_of(ancestor_feature_id, *, relationship_kind, max_depth=None, descendant_type_slug=None, scenario_id=None)` — transitive descendants, recomputed on read; `max_depth=None` means unbounded
- `list_ancestors_of(descendant_feature_id, *, relationship_kind, max_depth=None, scenario_id=None)` — transitive ancestors, recomputed on read
- `list_proximate(*, source_feature_id, relationship_kind, relationship_metric, max_distance_m, target_type_slug=None, scenario_id=None)` — proximity reads with distance filter
- `list_current_observations(*, attribute_key, feature_type_slug, scenario_id=None, limit=None, cursor=None)` — paginated, scenario-aware reads of current observations.
- `IndicatorCatalogRepository.sync(manifest)` — atomic upsert of `indicator_definition` / `_input` / `_dependency` rows; idempotent on `manifest_hash`.
- `write_indicator_results(...)`
- `list_quarantine_records(*, ingestion_run_id, error_code=None, limit=None, cursor=None)` — paginated reads from `catalog.ingestion_quarantine` for the API's `/runs/{run_id}/quarantine` endpoint.

## Storage manager

A storage manager owns backend selection and connection/session construction.

Responsibilities:

- Read backend configuration from `DeploymentConfig.storage`.
- Open the correct backend connection — for the v1 DuckDB backend this includes loading the spatial extension on every connection (`INSTALL spatial; LOAD spatial;`) and applying pragma defaults (`threads`, `memory_limit`). Full DuckDB-specific operational requirements live in [`02_DATABASE_ARCHITECTURE.md`](02_DATABASE_ARCHITECTURE.md), "DuckDB requirements (v1)".
- Return repository implementations for that backend.
- Provide transaction scopes (one per logical unit of work; nested transactions are not supported by DuckDB and are not part of the contract). The DuckDB adapter exposes this as `ghsci.storage.duckdb.transactions.atomic(con)` — a context manager that owns the `defensive ROLLBACK / BEGIN / COMMIT / except-ROLLBACK` lifecycle. Multi-statement DuckDB write paths **must** use it; ad-hoc inline `BEGIN`/`COMMIT` is not allowed. DuckDB is the single v1 adapter (the in-memory adapter was removed — see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)), so `atomic()` is the one transaction boundary in the storage layer. Application-layer FK validation (e.g. `IndicatorResultRepository.write_indicator_results` checking every `feature_id` against `curated.feature`) is enforced inside that same `atomic()` block, separately from the rollback story.
- Hide backend-specific connection classes from application code.
- Enforce per-project single-writer semantics consistent with DuckDB's MVCC concurrency model — application-level coordination is the orchestrator's responsibility (the apply queue admits one apply per project) but the storage manager refuses to hand out concurrent write sessions for the same project DB.

The storage manager is the only layer that should know whether the project is using DuckDB, PostgreSQL, or another supported backend.

## SQL and schema compatibility

The canonical data model is logical. Each backend may implement physical details differently if behavior is equivalent.

Rules:

- Logical table and view names remain stable.
- Repository behavior is defined by the port contracts, verified by Tier 3 contract tests. v1 ships a single DuckDB adapter, so those tests run against an ephemeral DuckDB (per [`15_TESTING.md`](15_TESTING.md) and [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)); when a second backend (PostgreSQL) is added it runs the same suite, guaranteeing identical behavior across backends.
- Backend-specific SQL belongs in backend adapters; lint rejects `import duckdb` outside `src/ghsci/storage/duckdb/`.
- Tests define behavior contracts once against the ports; a future second backend reuses the same suite unchanged.
- DuckDB migrations are the v1 implementation; the migration policy (forward-only, additive, two migration sets per tier, `_migration` tracking table) is documented in [`02_DATABASE_ARCHITECTURE.md`](02_DATABASE_ARCHITECTURE.md), "Migration posture". PostgreSQL migrations mirror the same policy.

## Serving views

`serving` is a logical read contract. In DuckDB it may be implemented as views in the project database. In PostgreSQL it may be views, materialized views, or functions. Application code should access serving data through repositories or documented API read services rather than relying on backend-specific query text.

## Reading outside the store

Not every read belongs on the repository ports. Batch analysis — benchmarks,
cross-engine parity, city comparison, the report phase when it lands — reads
published GeoParquet **generation snapshots** with DuckDB instead, so that work
never competes with request serving for the transactional database. See
`25_ANALYTICS_SNAPSHOTS.md`.

Two rules keep that lane from becoming a second source of truth:

- a snapshot is derived and disposable, reproducible from the store; the store
  is never reproducible from a snapshot, and every write still goes through
  `apply_curated_write_batch`;
- no live API read is served from a snapshot. Snapshots are per-generation and
  therefore lag by construction.

The export itself stays on the ports (`export_layer_geoparquet`,
`export_current_observations_parquet`, `export_current_results_parquet`), so
both adapters own their own SQL and the artifact is engine-independent.

## Migration implication

The first implementation must create DuckDB repositories, but it should place interfaces and backend adapters in a structure that can later add:

```text
storage/
  interfaces.py
  manager.py
  duckdb/
  postgres/
```

The Postgres directory can remain empty or unimplemented in v1, but the interface boundary must exist from the start.
