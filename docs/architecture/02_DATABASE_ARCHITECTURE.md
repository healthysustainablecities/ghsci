# Database Architecture

GHSCI uses two database responsibilities. A single global database holds orchestration state (projects, config snapshots, runs, tasks). Each project gets a separate spatial database that holds canonical data (sources, ingestion runs, features, observations, indicator results, scenarios, reports). **DuckDB with the spatial extension** is the v1 backend for both tiers; the storage layer must be backend-swappable through repository interfaces (see [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md)) so PostgreSQL/PostGIS can be added later without changing application code.

Configuration is managed separately from loaded canonical state. YAML, web forms, and API calls produce validated project intent. Applied intent is stored as immutable config snapshots. The project spatial DB records what actually happened: sources registered, assets created, observations loaded, and results computed.

## DuckDB requirements (v1)

| Requirement | Value | Reason |
|---|---|---|
| **DuckDB version** | **≥ 1.5.0** (excluding 1.5.3) | The pinned floor (`pyproject.toml`: `duckdb>=1.5.0,!=1.5.3`) tracks current stable DuckDB: a stable C/Python API per the 1.0 stability promise (June 2024) and the spatial extension's R-tree (since spatial 1.1, late 2024), and it matches the cross-schema-FK / partial-unique-index limitations verified empirically against v1.5 in the rows below. |
| **Cross-schema foreign keys** | **NOT supported in DuckDB v1.5** (verified empirically: `REFERENCES other_schema.table(id)` raises `BinderException: Creating foreign keys across different schemas or catalogs is not supported`). References from `curated.feature` / `curated.observation` to `catalog.data_source` are therefore **application-level identifiers** documented in the migration column comment, not DB-enforced FKs. The repository layer validates referential integrity on insert. PostgreSQL gets the cross-schema FK from day one. |
| **Partial unique indexes** | **NOT supported in DuckDB v1.5** (verified empirically: `CREATE UNIQUE INDEX … WHERE …`, `ALTER TABLE … ADD CONSTRAINT … UNIQUE … WHERE …`, and expression-index workarounds all raise `NotImplementedException`). The current-row uniqueness invariants on `feature` / `observation` / `feature_relationship` and the duplicate-run guards on `ingestion_run` / `indicator_result_set` are therefore **enforced at the repository layer** (read-modify-write inside a transaction in the `bulk_upsert_*` / `start_*` methods). When a future DuckDB release ships partial unique indexes, migrations can add them additively without changing the repository contract. The PostgreSQL backend gets the partial unique index from day one. |
| **Spatial extension** | **mandatory; loaded at every connection open** (`INSTALL spatial; LOAD spatial;`) | Provides GEOS-backed `ST_*` functions, R-tree spatial indexes (`USING RTREE`), and the `GEOMETRY` type used by every `curated.feature.geometry` column. Not optional — the canonical schema does not work without it. |
| **Spatial extension version** | **≥ 1.5** (R-tree available; tracks the DuckDB ≥ 1.5.0 floor) | R-tree spatial indexing is required by the non-functional contracts in [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md). Earlier versions fall back to sequential scans on geometry filters and miss the city-scale performance budgets. |
| **Concurrency model** | DuckDB MVCC within one process; **exactly one owner process per database file** | Architectural implication: one apply at a time per project (already a v1 invariant per [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md); the apply queue enforces it). Multiple worker threads inside one apply share one connection; multiple processes do not co-write the same project DB. Ownership is arbitrated by an advisory lease — see [Per-project ownership](#per-project-ownership) below, which also records the exact verified DuckDB behaviour. |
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

The scenario **data model is active in v1**: `catalog.scenario`, `curated.scenario_delta`, and the `scenario_id` columns on `runs`, `indicator_result_set`, and `feature_relationship` all ship in the v1 schema. The repository layer applies scenario overlays at read time (see `03_STORAGE_ABSTRACTION.md`, "Scenario-aware read methods"). (The scenario *authoring/compare API* is parked — see `14_SCENARIO_ARCHITECTURE.md` "Status".)

The legacy `jobs` and `artifacts` tables from the pre-rebuild schema are **not part of v1**. `runs`/`tasks` replace `jobs`; `catalog.file_asset` (per-project) replaces `artifacts`. See `20_MIGRATION_STRATEGY.md` Phase 7.

## Global orchestration DB

> **Update (ADR 0026).** The projects, drafts and snapshots described below now live in the SQLite control plane (`data/global.sqlite`, both editions). The global DuckDB keeps only the layers manifest (plus the frozen old `projects`/`project_config_snapshot` tables, read once by the startup import and dropped in the next release); Postgres keeps a thin `projects` anchor row (`id`, `codename`, `name`, `owner_id`). The `runs`/`tasks` tables have no reader or writer.

The global DB owns application execution state:

- **Project registry** — the `projects` table: `id`, `codename` (unique), `name`, `created_at`, `owner_id` (v2 multi-tenancy reservation, nullable in v1), and `draft_config_json` (the work-in-progress draft config; see below).
- **Two config tiers, kept distinct:**
  - **Draft** (`projects.draft_config_json`) — the *mutable, possibly-incomplete* config a user authors incrementally, section by section (general + region first; population/OSM later). Written permissively (no full `ProjectConfig` validation) by `save_draft`; this is the autosave target for the web authoring UI. Stored as one whole-document JSON blob.
  - **Snapshot** (`project_config_snapshot`) — an *immutable, fully-validated* config frozen at **apply**. Completeness is enforced only here. The lifecycle and the draft↔snapshot distinction are owned by `04_CONFIGURATION_MANAGEMENT.md`, "Draft vs snapshot".
- **Run lifecycle (historical; the tables are frozen, see ADR 0026)** (`runs` table — one row per project apply, includes `scenario_id` active in v1) and **task lifecycle** (`tasks` table — one row per DAG node within a run). Full column-level schema is owned by `12_ORCHESTRATION.md`, "Run model" and "Task model".

The global DB **must not** become the canonical spatial data store. It may carry application-level identifiers pointing at per-project records (next section) but it does not duplicate curated features, observations, or indicator results.

Configuration tables in the global DB are allowed because they represent user intent and run reproducibility, not loaded spatial facts.

## Per-project ownership

A project's `.duckdb` file has **one owner process at a time** — the API, or the
apply worker it spawns — and handing it over is the single most failure-prone
moment in the system. Get it wrong and the run dies with
`worker crashed: DbLockedError`.

### What DuckDB actually does

Verified against the pinned version, not inferred from documentation (the
behaviour is version-dependent and the docs do not state all of it). Pinned by
`tests/e2e/test_duckdb_lock_semantics.py`:

| Holder | Second **process** attempts | Result |
|---|---|---|
| read-write | read-write | refused |
| read-write | `read_only=True` | **refused** |
| read-write | `access_mode='READ_ONLY'` | **refused** |
| read-only | read-only | succeeds |
| read-only | read-write | **refused** |

Two consequences the design turns on. First, a read-only open does *not* slip
past a writer, so "let the API keep serving reads during an ingest" is
impossible — reads are refused at the gate with a typed 409 instead. Second,
exclusion runs both ways: read-only handles in the API would lock the *worker*
out, so the lease is exclusive-only.

Within a single process DuckDB enforces nothing — a second `duckdb.connect()` on
the same file simply shares the instance. Its own lock therefore cannot catch a
second `DuckdbBackend`; the lease can, because `flock` binds to the open file
description rather than the process.

There is also **no DuckDB setting for any of this**: no lock timeout, no
lock-wait, no retry. Waiting is necessarily ours.

### Why not Quack or DuckLake

Current DuckDB offers exactly two answers for multi-process writes: the Quack
remote protocol (client-server, beta as of 1.5.2) and DuckLake with a PostgreSQL
catalog. Both solve **concurrent** writes. We need **serialized ownership** — the
API owns the file, lends it to a worker for one phase, takes it back — which
plain read-write mode already supports. Adopting either would be a storage-engine
rewrite for a problem we do not have.

### The mechanism

Two advisory `flock` sidecars per database (`ghsci.storage.project_lease`),
chosen because **the kernel releases an flock when its holder dies**: an orphaned
worker's claim evaporates on its own, so there is no pidfile, no liveness probe
and no reaper to rot.

| File | Meaning |
|---|---|
| `project.duckdb.ghsci-owner.lock` | someone has this database open read-write |
| `project.duckdb.ghsci-handoff.lock` | a worker is about to become, or is, the owner |

Every acquire is `LOCK_EX | LOCK_NB` — nothing blocks in the kernel, because a
blocking acquire under the backend's mutex would deadlock. All waiting is done by
`ghsci.retrying`.

The gate lives *below* every caller, in `open_project_connection`, which returns
the connection and its lease together. That is deliberate: the previous guard
(`project_db_locked`) worked only for routes that remembered to ask, and three did
not — including the SPA's own analysis-state poll, which fires precisely during
data preparation. A route added next year inherits the gate by existing.

The launcher takes the handoff claim *before* dropping the API's handle and then
passes the descriptor to the child (`pass_fds`), so ownership is continuous across
the spawn and dies with the worker however it exits. On success it must
**`detach()`** (close only) and never `release()` — `LOCK_UN` applies to the
shared open file description and would drop the claim for the running child too.

Two rules that are easy to violate later:

- **An advisory lease does not stop `rmtree`.** Anything deleting a project's
  files takes the lease and holds it across the wipe.
- **Never delete a lock file that may be held.** The lock survives on an unnamed
  inode while the next acquirer creates a fresh one and excludes nobody — two
  owners, no error. `remove_data_keeping_diagnostics` preserves the sidecars.

## Per-project transaction primitive

Every DuckDB write path that mutates more than one statement (retire-then-insert for current-row uniqueness, indicator results spanning the result_set + per-feature rows, catalog syncs that delete + bulk-insert) **must** wrap the whole sequence in `ghsci.storage.duckdb.transactions.atomic()`. That helper is the single canonical primitive — it owns the defensive ROLLBACK / BEGIN / try / COMMIT / except / ROLLBACK lifecycle, and is the only place in the storage layer that touches DuckDB's transaction commands. New adapters must consume it; ad-hoc inline `BEGIN`/`COMMIT` is not allowed (`ruff` and code review enforce this; the helper is the audit point).

`atomic()` is **reentrant**: nested calls on the same connection yield without opening a new transaction (the outermost block owns COMMIT/ROLLBACK). This lets composer code like `DuckdbProjectBackend.apply_curated_write_batch` wrap multiple repo methods — each of which independently uses `atomic()` for its own integrity — in one outer transaction. An exception inside any inner block propagates out and the outermost block rolls back. The reentrancy is tracked **per thread** via a `threading.local` depth counter, and each `atomic()` block is **thread-serialized** by a per-connection `threading.RLock` held in a module-level `weakref.WeakKeyDictionary` keyed by connection (entries auto-disappear on connection GC). DuckDB connections don't permit attribute assignment, so the `WeakKeyDictionary` is the workable indirection. (An earlier process-wide `WeakSet` shape had no synchronization and let two threads race into `BEGIN` on the same connection — replaced by the RLock + per-thread depth counter.)

**Single adapter**: DuckDB is the only v1 persistence implementation — the in-memory test fake was removed (see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)), so contract tests run against a real, ephemeral temp-file DuckDB and the rollback semantics above are exercised directly rather than skipped. Application-layer FK validation (e.g. `IndicatorResultRepository` checking every `feature_id`) is enforced inside the same `atomic()` block — that invariant matters in production regardless of partial-failure semantics.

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

When the API starts (`executor.reconcile_orphaned_at_startup`, on by default), the workflow reconciler recovers the phases and tasks a previous process left non-terminal in the control plane: an interrupted phase whose attempts remain is requeued, the rest fail. Opening a project's storage does the same, under the same setting, for that project's `running` ingestion runs and indicator result sets, marking them `failed`. The global `runs`, `tasks` and `incidents` tables are frozen: nothing writes or sweeps them. Nothing is promoted to `succeeded` from a per-step record.

This is the standard "outbox + reconciliation" pattern for transactional consistency without two-phase commit. It is the explicit alternative to a distributed-transaction system: GHSCI's deployment model (one machine, one Python process, one DuckDB-per-tier) does not justify a 2PC infrastructure.

### Forward-compatibility of snapshots

Migrations are **forward-only** (no down-migrations) and **additive** (new columns are added with defaults; existing columns are not renamed or dropped within a major version). This guarantees that re-applying an old `config_snapshot_id` against a newer schema continues to read the original data correctly: the columns the old apply wrote are still there. Schema removal or column renames are reserved for v2 / breaking releases.

## Project spatial DB

The project DB owns canonical spatial state:

- `catalog` schema for sources, assets, ingestion runs, ingestion quarantine, and scenarios.
- `curated` schema for feature types, features, observations, feature relationships, scenario deltas, indicator definitions / inputs / dependencies / result sets / results, and report definitions / runs.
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
| SQLite control | (default) | Projects, snapshots, workflow/phase/task state, incidents, layer manifests and the cache catalog. This is the authoritative control plane. | This doc + [`adr/0003-server-owned-project-workflow.md`](../adr/0003-server-owned-project-workflow.md) |
| Legacy global DuckDB | (default) | The layers manifest, plus frozen old tables dropped in the next release (ADR 0026): `projects`/`project_config_snapshot`, read once by the startup import, and `runs`/`tasks`, with no reader or writer. No new control-plane responsibility belongs here. | [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md) |
| Per-project | `catalog` | Source registration, presets, ingestion attempts, file assets, ingestion quarantine, scenarios. | [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) |
| Per-project | `curated` | Feature types, features, observations, feature_relationship, scenario deltas, indicator definitions / inputs / dependencies / result sets / results, report definitions + runs. | [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) + [`13_REPORTS.md`](13_REPORTS.md) |
| Per-project | `serving` | Read-only views over curated tables (preferred read interface for APIs and tile services). | [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) |
| Per-project | `runtime` | Reserved for future per-project execution scratch. Not used in v1. | — |

## Migration posture

There are four migration sets: SQLite control state, the temporary global DuckDB
executor store, per-project analytical DuckDB — and the identity store. The
first three are **disposable for reset purposes** (a reset destroys and
rebuilds them); `auth.sqlite` is not, because identity survives every data
reset by construction (§5.2). Disposability authorises *resetting a database*.
It no longer authorises anything about migration files: that reading — "the
databases are disposable, so the baseline may be rewritten" — produced two
production-grade outages (the codename-scoping edit, then #293/#294) because
deployments holding real work had applied the original bytes.

Rules:

- **Every series is forward-only, uniformly.** An applied migration is
  history: never edited, never deleted, no down-migrations. A schema change —
  including a removal — is the next numbered forward migration. Destructive
  statements are lint-forbidden except through the reviewed per-file allowlist
  (`_REVIEWED_EXEMPTIONS` in `tests/unit/storage/test_migration_runner.py`),
  and `ALTER TABLE … ADD COLUMN` is the one permitted alteration form.
- **Baselines are final-state as a historical artifact:** the `0001` files
  state their schema directly, with no historical `ALTER`/`DROP` sequence,
  because they were authored before deployment. That is a property of how they
  were written, not a licence to rewrite them.
- **Enforced three ways, per series (DuckDB/SQLite and Postgres):** a
  `CHECKSUMS.txt` manifest records every migration's hash as released;
  `scripts/record_migration_checksums.py` appends new rows and refuses to
  restamp existing ones; and a git tripwire fails when a tracked migration
  `*.sql` changes with a non-addition status
  (`tests/unit/storage/test_migration_checksums.py`).
- **Four sets while the executor cutover remains:** `control_sqlite`, `global`, `project` and `auth`. The `global` set is removed when the remaining legacy executor callers are gone.
- **Tracked in a `_migration` table per DB** (`id`, `applied_at`, `checksum`). The migration runner refuses to re-apply a migration whose checksum has changed.
- **Ledger-owned idempotency.** Baseline DDL uses unguarded `CREATE`; `IF NOT EXISTS` would hide a malformed partial schema. Reopening a valid database is a no-op because the ledger skips applied files.
- **Atomic pristine bootstrap.** When the ledger is empty, the complete migration directory commits or rolls back as one unit.
- **Strict discovery.** A missing/empty directory, malformed filename, checksum drift, or invalid SQL fails startup immediately.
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
