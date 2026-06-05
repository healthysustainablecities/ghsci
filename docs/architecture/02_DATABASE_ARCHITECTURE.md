# Database Architecture

GHSCI uses two database responsibilities. A single global database holds orchestration state (projects, config snapshots, runs, tasks). Each project gets a separate spatial database that holds canonical data (sources, ingestion runs, features, observations, indicator results, scenarios, reports). **DuckDB with the spatial extension** is the v1 backend for both tiers; the storage layer must be backend-swappable through repository interfaces (see [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md)) so PostgreSQL/PostGIS can be added later without changing application code.

Configuration is managed separately from loaded canonical state. YAML, web forms, and API calls produce validated project intent. Applied intent is stored as immutable config snapshots. The project spatial DB records what actually happened: sources registered, assets created, observations loaded, and results computed.

## DuckDB requirements (v1)

| Requirement | Value | Reason |
|---|---|---|
| **DuckDB version** | **≥ 1.1.0** | Pinning ≥ 1.1 ensures: a stable C/Python API per the DuckDB 1.0 stability promise (June 2024); compatibility with the spatial extension's R-tree (introduced in spatial 1.1, late 2024). |
| **Cross-schema foreign keys** | **NOT supported in DuckDB v1.5** (verified empirically: `REFERENCES other_schema.table(id)` raises `BinderException: Creating foreign keys across different schemas or catalogs is not supported`). References from `curated.feature` / `curated.observation` to `catalog.data_source` are therefore **application-level identifiers** documented in the migration column comment, not DB-enforced FKs. The repository layer validates referential integrity on insert. PostgreSQL gets the cross-schema FK from day one. |
| **Partial unique indexes** | **NOT supported in DuckDB v1.5** (verified empirically: `CREATE UNIQUE INDEX … WHERE …`, `ALTER TABLE … ADD CONSTRAINT … UNIQUE … WHERE …`, and expression-index workarounds all raise `NotImplementedException`). The current-row uniqueness invariants on `feature` / `observation` / `feature_relationship` and the duplicate-run guards on `ingestion_run` / `indicator_result_set` are therefore **enforced at the repository layer** (read-modify-write inside a transaction in the `bulk_upsert_*` / `start_*` methods). When a future DuckDB release ships partial unique indexes, migrations can add them additively without changing the repository contract. The PostgreSQL backend gets the partial unique index from day one. |
| **Spatial extension** | **mandatory; loaded at every connection open** (`INSTALL spatial; LOAD spatial;`) | Provides GEOS-backed `ST_*` functions, R-tree spatial indexes (`USING RTREE`), and the `GEOMETRY` type used by every `curated.feature.geometry` column. Not optional — the canonical schema does not work without it. |
| **Spatial extension version** | **≥ 1.1** (R-tree available) | R-tree spatial indexing is required by the non-functional contracts in [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md). Earlier versions fall back to sequential scans on geometry filters and miss the city-scale performance budgets. |
| **Concurrency model** | DuckDB MVCC: multiple readers + **single writer process per database file** | Architectural implication: one apply at a time per project (already a v1 invariant per [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md), `apply_concurrency_per_project=1`). Multiple worker threads inside one apply share one connection; multiple processes do not co-write the same project DB. |
| **Threads / memory** | `PRAGMA threads = N` (set to `cpu_workers`); `PRAGMA memory_limit = '<budget>'` (default 4 GB per project DB session) | Bounds DuckDB's internal parallelism and per-query memory use. Set at connection open by the storage manager based on `DeploymentConfig.executor`. |
| **WAL / durability** | Default WAL on; `CHECKPOINT` after large bulk writes | Crash-recovery safe; checkpoints keep the WAL bounded after `bulk_insert_features` / `bulk_upsert_current_observations` batches. |
| **JSON / list types** | Native (no extension required) | `_json` columns use DuckDB's native `JSON` type; list columns (e.g. `applies_to`, `citations_json`) use native `LIST(...)` where typed. |
| **UUID type** | Native `UUID` type (since 0.5); UUIDv7 stored as `UUID` | Time-sortable, B-tree friendly. Generated client-side; DuckDB does not have a built-in UUIDv7 generator. |
| **Storage** | One `.duckdb` file for the global DB; one `.duckdb` file per project | Backup is filesystem-level copy when no transactions are open. `EXPORT DATABASE 'path'` is the supported alternative for hot backups. |

**Storage manager responsibility.** A single `StorageManager` (per [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md)) owns connection lifecycle, runs `INSTALL spatial; LOAD spatial;` on every freshly-opened connection, applies the pragmas above, and exposes scoped sessions to repositories. Application code never opens a `duckdb.connect()` directly.

## Database boundary

```mermaid
flowchart LR
    subgraph GlobalDB["Global orchestration DB"]
      projects["projects"]
      config["project_config_snapshot"]
      runs["runs<br/>(scenario_id active)"]
      tasks["tasks"]
    end

    subgraph ProjectDB["Per-project spatial DB"]
      source["catalog.data_source"]
      run["catalog.ingestion_run"]
      asset["catalog.file_asset"]
      quar["catalog.ingestion_quarantine"]
      scenario["catalog.scenario"]
      ftype["curated.feature_type"]
      feature["curated.feature"]
      obs["curated.observation"]
      rel["curated.feature_relationship"]
      relc["curated.feature_relationship_closure"]
      sdelta["curated.scenario_delta"]
      idef["curated.indicator_definition"]
      iinp["curated.indicator_input"]
      idep["curated.indicator_dependency"]
      irs["curated.indicator_result_set<br/>(scenario_id + network_mode)"]
      ires["curated.indicator_result"]
      rdef["curated.report_definition"]
      rrun["curated.report_run"]
      views["serving views"]
    end

    config -->|snapshots used by| runs
    runs --> tasks
    tasks -->|FK| run
    tasks -->|FK| irs
    tasks -->|FK| rrun
    source --> run --> asset
    run --> quar
    ftype --> feature
    feature --> obs
    feature --> rel
    rel --> relc
    scenario --> sdelta
    sdelta -.overlay.-> feature
    sdelta -.overlay.-> obs
    sdelta -.overlay.-> rel
    idef --> iinp
    idef --> idep
    idef --> irs
    irs --> ires
    feature --> ires
    obs --> ires
    rdef --> rrun
    rrun --> asset
    views --> feature
    views --> obs
    views --> ires
```

The scenario **data model is active in v1**: `catalog.scenario`, `curated.scenario_delta`, the `scenario_id` columns on `runs`, `indicator_result_set`, `feature_relationship`, and `feature_relationship_closure` all ship in the v1 schema. The repository layer applies scenario overlays at read time (see `03_STORAGE_ABSTRACTION.md`, "Scenario-aware read methods"). (The scenario *authoring/compare API* is parked — see `14_SCENARIO_ARCHITECTURE.md` "Status".)

The legacy `jobs` and `artifacts` tables from the pre-rebuild schema are **not part of v1**. `runs`/`tasks` replace `jobs`; `catalog.file_asset` (per-project) replaces `artifacts`. See `20_MIGRATION_STRATEGY.md` Phase 7.

## Global orchestration DB

The global DB owns application execution state:

- **Project registry** — the `projects` table: `id`, `codename` (unique), `name`, `created_at`, `owner_id` (v2 multi-tenancy reservation, nullable in v1), and `draft_config_json` (the work-in-progress draft config; see below).
- **Two config tiers, kept distinct:**
  - **Draft** (`projects.draft_config_json`) — the *mutable, possibly-incomplete* config a user authors incrementally, section by section (general + region first; population/OSM later). Written permissively (no full `ProjectConfig` validation) by `save_draft`; this is the autosave target for the web authoring UI. Stored as one whole-document JSON blob.
  - **Snapshot** (`project_config_snapshot`) — an *immutable, fully-validated* config frozen at **apply**. Completeness is enforced only here. The lifecycle and the draft↔snapshot distinction are owned by `04_CONFIGURATION_MANAGEMENT.md`, "Draft vs snapshot".
- **Run lifecycle** (`runs` table — one row per project apply, includes `scenario_id` active in v1) and **task lifecycle** (`tasks` table — one row per DAG node within a run). Full column-level schema is owned by `12_ORCHESTRATION.md`, "Run model" and "Task model".

The global DB **must not** become the canonical spatial data store. It may carry application-level identifiers pointing at per-project records (next section) but it does not duplicate curated features, observations, or indicator results.

Configuration tables in the global DB are allowed because they represent user intent and run reproducibility, not loaded spatial facts.

## Per-project transaction primitive

Every DuckDB write path that mutates more than one statement (retire-then-insert for current-row uniqueness, base-row + closure maintenance, indicator results spanning the result_set + per-feature rows, catalog syncs that delete + bulk-insert) **must** wrap the whole sequence in `ghsci.storage.duckdb.transactions.atomic()`. That helper is the single canonical primitive — it owns the defensive ROLLBACK / BEGIN / try / COMMIT / except / ROLLBACK lifecycle, and is the only place in the storage layer that touches DuckDB's transaction commands. New adapters must consume it; ad-hoc inline `BEGIN`/`COMMIT` is not allowed (`ruff` and code review enforce this; the helper is the audit point).

`atomic()` is **reentrant**: nested calls on the same connection yield without opening a new transaction (the outermost block owns COMMIT/ROLLBACK). This lets composer code like `DuckdbProjectBackend.apply_curated_write_batch` wrap multiple repo methods — each of which independently uses `atomic()` for its own integrity — in one outer transaction. An exception inside any inner block propagates out and the outermost block rolls back. The reentrancy is tracked **per thread** via a `threading.local` depth counter, and each `atomic()` block is **thread-serialized** by a per-connection `threading.RLock` held in a module-level `weakref.WeakKeyDictionary` keyed by connection (entries auto-disappear on connection GC). DuckDB connections don't permit attribute assignment, so the `WeakKeyDictionary` is the workable indirection. (An earlier process-wide `WeakSet` shape had no synchronization and let two threads race into `BEGIN` on the same connection — replaced by the RLock + per-thread depth counter.)

**Memory backend asymmetry**: the `MemoryBackend` adapters mutate plain Python dicts. Each `dict[k] = v` / `del dict[k]` is a single bytecode-level operation; partial-failure mid-statement is not a real risk in CPython. Adding deepcopy-based rollback to a test-only backend would impose runtime cost and complexity for no production-correctness benefit. Contract tests that exercise rollback semantics on duckdb skip on memory with an explicit reason. Application-layer FK validation (e.g. `IndicatorResultRepository` checking every `feature_id`) *is* applied uniformly on both backends — that invariant matters in production regardless of partial-failure semantics.

## Cross-DB references and transaction policy

`tasks` rows in the global DB carry application-level identifiers pointing at per-step canonical-state records in the per-project spatial DB:

- `tasks.ingestion_run_id` references `catalog.ingestion_run.id` in the project DB.
- `tasks.indicator_result_set_id` references `curated.indicator_result_set.id` in the project DB.
- `tasks.report_run_id` references `curated.report_run.id` in the project DB.

These are **application-level reference identifiers, not database-enforced foreign keys**. DuckDB enforces foreign keys only within a single database file; references that span two `.duckdb` files (the global file and a per-project file) are not validated by the database. The storage manager *can* `ATTACH` both files in one connection for cross-DB SELECT joins (used by the orchestrator's reconciliation pass), but FK constraints are deliberately not declared across the boundary.

### Commit-order policy

Every task that produces a per-step canonical record follows the **same commit order**, chosen so that the per-project canonical state is always the source of truth and the global task row is a derived label:

```text
1. Worker opens a per-project transaction.
2. Worker writes the per-step canonical record (e.g. inserts an
   `ingestion_run` row with status='running'; later updates it to
   'succeeded' alongside the curated rows it produces).
3. Worker COMMITs the per-project transaction.
4. Worker writes a separate update to the global `tasks` row,
   stamping `ingestion_run_id`, `status='succeeded'`, and
   `completed_at`. This is a second, independent transaction.
```

If the worker process crashes between steps 3 and 4, the per-project canonical state is committed but the global task is still `running`. This is reconciled at startup (next subsection). If the worker crashes between 1 and 3, the per-project transaction rolls back; no per-step row exists; the global task remains `running` and is reconciled to `failed` on the next pass. Either way, **the per-project canonical state is never inconsistent with itself**, and the global task is at most temporarily out of date.

### Reconciliation on startup

On orchestrator startup (and as a periodic safety net), the orchestrator scans for `tasks.status = 'running'` rows whose `created_at` is older than the configured stale-task threshold (default: 1 hour) and reconciles them:

| Task state | Per-step record state | Reconciliation |
|---|---|---|
| `running` (stale) | per-step record exists, `status='succeeded'` | Promote task to `succeeded`; copy `completed_at` from the per-step record. |
| `running` (stale) | per-step record exists, `status='failed'` | Promote task to `failed`; copy the error. |
| `running` (stale) | per-step record exists, `status='running'` (orphan, no live worker) | Mark task and per-step record as `failed` with reason `worker_lost`. |
| `running` (stale) | no per-step record | Mark task as `failed` with reason `pre_commit_crash`. |

This is the standard "outbox + reconciliation" pattern for transactional consistency without two-phase commit. It is the explicit alternative to a distributed-transaction system: GHSCI's deployment model (one machine, one Python process, one DuckDB-per-tier) does not justify a 2PC infrastructure.

### Forward-compatibility of snapshots

Migrations are **forward-only** (no down-migrations) and **additive** (new columns are added with defaults; existing columns are not renamed or dropped within a major version). This guarantees that re-applying an old `config_snapshot_id` against a newer schema continues to read the original data correctly: the columns the old apply wrote are still there. Schema removal or column renames are reserved for v2 / breaking releases.

## Project spatial DB

The project DB owns canonical spatial state:

- `catalog` schema for sources, assets, ingestion runs, ingestion quarantine, and scenarios.
- `curated` schema for feature types, features, observations, feature relationships and closure, scenario deltas, indicator definitions / inputs / dependencies / result sets / results, and report definitions / runs.
- `serving` schema for read-only views used by APIs, workers, and tiles.

For DuckDB, the project DB path remains under the project directory, keyed by
`project_id` (not name):

```text
data/projects/<project_id>/project.duckdb
```

For a future PostgreSQL/PostGIS backend, the same logical schemas and repository contracts apply, but the storage manager opens a Postgres connection instead of a DuckDB file.

## Schema ownership

| DB | Schema | Tables / Responsibility | Documentation owner |
|---|---|---|---|
| Global | (default) | `projects`, `project_config_snapshot` — project intent and immutable validated snapshots. | This doc + [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) (`project_config_snapshot` schema) |
| Global | (default) | `runs`, `tasks` — run + task lifecycle. | [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md) ("Run model", "Task model") |
| Per-project | `catalog` | Source registration, presets, ingestion attempts, file assets, ingestion quarantine, scenarios. | [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) |
| Per-project | `curated` | Feature types, features, observations, feature_relationship + closure, scenario deltas, indicator definitions / inputs / dependencies / result sets / results, report definitions + runs. | [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) + [`13_REPORTS.md`](13_REPORTS.md) |
| Per-project | `serving` | Read-only views over curated tables (preferred read interface for APIs and tile services). | [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) |
| Per-project | `runtime` | Reserved for future per-project execution scratch. Not used in v1. | — |

## Migration posture

V1 migrations target DuckDB only. They are written so a future PostgreSQL implementation can mirror the same logical model, but v1 does not require Postgres-specific features.

Rules:

- **Two migration sets, one per DB tier:** `migrations/v1/global/0001_*.sql` for the global orchestration DB; `migrations/v1/project/0001_*.sql` for each project spatial DB. Per-project migrations run on every project-DB creation; global migrations run once at app start.
- **Forward-only.** No down-migrations. Schema removal / column rename is reserved for v2.
- **Additive within a major version.** New columns are added with defaults; existing columns are not renamed or dropped. This is what makes old snapshot reproducibility safe (see "Forward-compatibility of snapshots" above).
- **Tracked in a `_migration` table per DB** (`id`, `applied_at`, `checksum`). The migration runner refuses to re-apply a migration whose checksum has changed.
- **Idempotent DDL** via `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`, etc. — a re-run of all migrations on a populated DB is a no-op.
- **Schema-qualified table names** everywhere (`catalog.data_source`, never bare `data_source`).
- **Geometry columns in EPSG:4326** unless a table explicitly documents a different CRS (the canonical-CRS invariant).
- **No backend-specific SQL outside the migration files and the DuckDB adapter.** Application services, ingestion workers, and indicators call repository methods, never raw SQL.
- **Spatial extension loaded before any spatial migration runs.** The migration runner does `LOAD spatial;` before applying migrations that reference `GEOMETRY` columns or R-tree indexes.

## Transaction and lineage rules

- Every curated row created from ingestion must reference an ingestion run.
- Every ingestion run must reference a data source.
- Every file asset must reference both source and ingestion run.
- Failure states must be recorded after rolling back any aborted write transaction.
- Curated writes should happen in atomic units: register run, write outputs, mark run succeeded.
- Long-running workers may commit an ingestion-run row before heavy processing so failures leave visible provenance.

## Backend-swappable storage

Repository protocols hide storage-specific SQL. v1 ships DuckDB adapters only; PostgreSQL/PostGIS adapters can be added later by implementing the same ports against the same logical schemas. Full port/adapter contract: [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md).
