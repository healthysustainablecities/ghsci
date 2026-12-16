# Drop the frozen project tables (follow-up to ADR 0026)

Status: approved 2026-12-14. Follows PR #994 (ADR 0026, the control plane owns projects).

## Why

ADR 0026 made the SQLite control plane (`data_dir/global.sqlite`) the only owner of
projects, drafts and snapshots, and froze the old global tables so one release could
import them. That release is out. What is left is dead weight: tables nothing reads,
an importer that has done its job, a Postgres `projects` row that still carries the
old draft columns and two uniqueness rules the plane already enforces (one of them
made a stray anchor block a codename, see the final review of #994), plus the minor
debts the #994 reviews deferred. The owner wants the cleanest code and the least
stored data.

## Decisions (owner)

- **No compatibility path.** No running instance matters; a deployment that never ran
  #994's import loses its old projects. No startup guard, no kept importer.
- **Approach A now, B separately.** This release deletes what is frozen (A). Moving the
  layers manifest into the plane, which would remove `global.duckdb` from the community
  edition, is its own small change right after (B), not part of this one.

- **Nothing that is not strictly needed (binding on every task).** Each change ends
  with a sweep of what it touched: code, types, parameters, helpers, test support,
  comments and docs that only served what was removed are deleted too; no duplicate of
  a rule that already lives elsewhere; no shim, alias or "kept just in case" path.
  Modularity stays: a removal never folds two responsibilities into one module.

## Approaches considered

- **A. Delete what is frozen (chosen).** Drop the tables, the importer, the dead anchor
  columns, the unused plane methods; fix the deferred minors. Pure deletion: low risk,
  easy review.
- **B. A plus the manifest move.** Cleanest end state (no `global.duckdb` in the
  community edition) but changes what the map page reads and how Postgres RLS covers
  the manifest: a move, not a deletion. Deferred to its own change so a map
  regression cannot hide in a deletion diff.
- **Guarded drop** (refuse to start until the import ran) and **keep the importer one
  more release**: rejected by the owner (no instances to protect).

## What changes

### 1. Global stores: drop the frozen tables

- **DuckDB** (`src/ghsci/migrations/v1/global/`): new migration drops `incidents`,
  `tasks`, `runs`, `project_config_snapshot`, `projects` (children first: `runs`
  references `project_config_snapshot`). `project_layers_manifest` stays.
- **Postgres** (`src/ghsci_server/storage_postgres/migrations/`): new migration drops
  `incidents`, `tasks`, `runs`, `project_config_snapshot` (their RLS policies, grants,
  indexes and `runs.launcher_lock_key` go with them) and the enum types only they used
  (`run_kind`, `run_status`, `task_kind`, `task_status`, `incident_severity`,
  `config_source`; the connection reads enum OIDs from `pg_type` at run time, so
  nothing caches them). *(Builder check: my call to drop the enums, for the cleanest
  schema.)*
- **The same migration rewrites the two SECURITY DEFINER functions from
  `0024_runtime_maintenance.sql`** that name the dropped tables, or every project
  delete, reset and purge fails at run time (plpgsql resolves names only when it runs):
  `delete_project_data` loses its `tasks`/`runs`/`incidents`/`project_config_snapshot`
  statements, and `purge_project_data` its `TRUNCATE` of them. Grants and the
  `ensure_project_partitions` call stay. The `keep_identity` parameter stays only if it
  still decides something (whether the `projects` anchor survives a reset); if it no
  longer does, remove it and its Python callers. *(My call.)*
- Python lists of Postgres tables drop the frozen names:
  `storage_postgres/backend.py::_PROJECT_TABLES_CHILD_FIRST` and what `migrate.py`
  derives from it (`_SKIPPED`, `_COPY_ORDER`); tests that allow for the frozen tables
  (`test_postgres_rls.py` frozen allowance, `test_postgres_project_lifecycle.py`
  exclusions) and tests that seed the DuckDB `projects` table
  (`test_cache_artifact_service.py`, `test_source_pins_storage.py`) are updated.
- **Deploy order** is not a concern: one API process (ADR 0005), and the new release's
  migrations run before its code serves, so no old code writes the dropped columns.
- Both migrations carry the `-- migration-lint: destructive` declaration
  (`deploy/migration_lint.py`), so the deploy holds until `deploy.sh
  --approve-destructive`. `src/ghsci/migrations/CHECKSUMS.txt` is updated as the
  project requires.

### 2. Postgres anchor: only what the data needs

- `projects` keeps `id` (the primary key every data table's FK targets), `owner_id`
  (row-level security) and `created_at`. It drops `codename`, `name`,
  `draft_config_json`, `origin_template_id`, `origin_template_version`,
  `origin_template_hash`, `creation_idempotency_key`, `creation_request_fingerprint`,
  and with them `ux_projects_owner_codename` and `ux_projects_owner_idempotency`.
  `ix_projects_owner` stays.
- `ensure_anchor(conn, record)` (`storage_postgres/project_anchor.py`) writes
  `(id, owner_id)` and on conflict updates `owner_id`. `ProjectAnchor.ensure(record)`
  keeps its signature (it reads `record.id` and `record.owner_id`), so its callers do
  not change.
- `ghsci_server/migrate.py` and any test that inserts or reads the removed columns are
  updated.

### 3. Delete the one-time import

- Delete `src/ghsci/storage/project_import.py`, the import hook in
  `StorageManager.open_control_plane` (`storage/manager.py`), `export_projects` on the
  `GlobalBackend` port and both adapters, `ProjectExport`, `ExportedOrigin`, the export
  helper and `EXPORT_PROJECT_COLUMNS`, and `tests/integration/test_project_import.py`
  (plus the import cases in `tests/unit/storage/test_sqlite_control_plane.py`).
- New control-plane migration (`control_sqlite/0015`) drops `control_plane_import`.
- `StorageManager.open_control_plane` no longer opens a global backend (the manager's
  `open_global_backend` stays for the app, activation and workflow wiring), which also
  removes the `_global_backend` private read in `migrate.py::_plane_projects`.

### 4. Trim the plane repository

- Remove `save_intent` and `delete_project` from `SqliteProjectConfigRepository` and the
  `ProjectConfigRepository` port (`storage/interfaces/project_config.py`) if no
  production caller remains (the final review found only the contract test; the
  builder re-checks, including `duckdb/threadsafe.py` and
  `resolver/source_canonicalization.py`). Tests that seed a project with `save_intent`
  move to the method production uses (`save_draft`) or a shared test helper. The
  `delete_project` contract cases (including the leak test) move to
  `delete_project_if_present`, and its docstring stops pointing at the removed method.
  *(My call.)*

### 5. Restore drill

- `deploy/restore_drill.py`: count plane projects in a way that agrees with
  `/api/v1/projects` on a freshly restored box (not an `immutable=1` read of a WAL
  file that may hold uncheckpointed rows), and stop hard-coding deletion stages
  (read the same "active deletion" rule the app uses, or document why the script
  cannot import it).

### 6. Deferred minors from #994 (fix all that still apply)

- `run_launcher`: dead `run_row` parameter; `progress_backend` typed optional but raises
  at run time when absent.
- Stale `create_app(backend)` references (`api/__init__.py`, `run_launcher.py`).
- Local `ProjectInUseError` imports in `api/deletion_service.py`.
- Template replay during deletion with a different fingerprint returns
  `ProjectInUseError`; check the fingerprint first so it returns
  `IdempotencyKeyConflictError`. The shared `ProjectInUseError` detail text names
  "delete, reset, or cleanup": make it fit every caller.
- `docs_app`'s `SqliteControlPlane` is never closed.
- Tests: plane created with `mkdtemp` never cleaned; one test opens two planes on one
  file; root `conftest.py` imports `SqliteControlPlane` at module level;
  `_run_variation`'s unused `global_backend` parameter; a contract test importing a
  private `_cell_batch` from another test module; the weakened loader-order check in
  `test_orchestrator`; the incident contract's single-parameter fixture; the stale
  "P2" comment in `tests/_support/control_plane.py`.
- Confirm the plane contract tests cover an invalid `claim_task` transition and
  `create_tasks` with an unknown phase; add them if not.
- A diagnostics test asserts `root_incident` when a task has its own incident.

### 7. Docs

- ADR 0026: a note that the follow-up release dropped the frozen tables and the import.
- Architecture docs (`02_DATABASE_ARCHITECTURE.md`, `03_STORAGE_ABSTRACTION.md`,
  `12_ORCHESTRATION.md`, `21_MULTI_USER.md`, `POSTGRES_RUNTIME_ROLES.md`) stop describing
  frozen tables, the import or the anchor's old columns; the stale paragraph on the
  worker writing global tasks goes.
- CHANGELOG: what is dropped, that the deploy is held for `--approve-destructive`, and
  that a deployment that skipped #994's release loses its pre-#994 projects.
- `docs/DEPLOY.md`: the approve step for this release.

## Goals, non-goals, anti-goals

- **Goals:** no frozen table, no importer, a minimal anchor, no deferred #994 debt left;
  all test tiers green on both editions.
- **Non-goals:** moving the layers manifest (B); changing any user-visible behaviour
  apart from dropped data; reclaiming DuckDB file space (DuckDB does not shrink a file
  after `DROP`; `global.duckdb` is under 1 MB, and B removes it).
- **Anti-goals:** a compatibility shim, a kept reader "just in case", or a second
  uniqueness rule outside the plane.

## Constraints

- Project `.venv` (DuckDB 1.5.2+, pandas 3.x). Postgres tests with
  `GHSCI_TEST_POSTGRES_DSN='postgresql:///ghsci_test?host=/tmp'`, including the
  restricted app and maintenance logins.
- Stage named files only; never `docs/architecture/METHODOLOGY_DECISIONS.md`.
- One PR for the whole release.

## Left to the builder

- Exact migration numbers and the destructive-declaration wording.
- Whether the plane-method trim needs a shared test seeding helper or a direct
  `save_draft` call per test.
- How the restore drill shares the active-deletion rule (import, or a documented copy).
