# Drop the Frozen Project Tables Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Delete everything ADR 0026 left frozen — the old global tables, the one-time import, the dead Postgres anchor columns, unused plane methods — and clear #994's deferred debts.

**Architecture:** Pure deletion, in dependency order: first the import (the only reader of the frozen tables), then the DuckDB drop, then the Postgres drop with the two cleanup functions rewritten and the anchor shrunk to `(id, owner_id, created_at)`, then the plane-repository trim, the restore drill, the code minors, and docs.

**Tech Stack:** Python 3.12, DuckDB 1.5.2+, PostgreSQL (psycopg 3), SQLite control plane, pytest.

**Spec:** `docs/superpowers/specs/2026-12-14-drop-frozen-project-tables-design.md`

## Global Constraints

- Remove everything not strictly needed: each task ends with a sweep of what it touched; code, types, parameters, helpers, test support, comments and docs that only served what was removed go too. No shim, alias or "kept just in case" path; no duplicate of a rule that lives elsewhere. Modularity stays.
- No compatibility path: a deployment that never ran #994's import loses its pre-#994 projects.
- Destructive migrations carry the header `-- migration-lint: destructive <rules> -- <why>` (`deploy/migration_lint.py`); `make migration-checksums` records every new migration; never edit a shipped migration.
- Always the project `.venv` (`PATH="$PWD/.venv/bin:$PATH"`). Postgres tests run with `GHSCI_TEST_POSTGRES_DSN='postgresql:///ghsci_test?host=/tmp'` and must not skip their Postgres legs.
- Stage named files only (never `git add -A`); never stage `docs/architecture/METHODOLOGY_DECISIONS.md`; never bare `git stash`; do not push.
- TDD: each behaviour change starts with a test that fails first. A pure deletion is proved by the grep in its task returning nothing and the suite staying green.

## Review Focus

1. A Postgres project **reset** after the drop: data gone, the `projects` anchor and its partitions kept, the next run writes data (the `keep_identity` path of the rewritten `delete_project_data`). Test in Task 3.
2. A Postgres project **delete** and a deployment **purge** after the drop: they run without naming a dropped table (plpgsql resolves names only at call time). Test in Task 3.
3. An anchor ensured twice for one project with a changed owner (transfer): one row, new owner, no unique-index failure on a reused codename. Test in Task 3.
4. Opening the control plane on a data dir whose `global.duckdb` still holds old project rows: no import, no global backend opened, the app starts with the plane's projects only. Test in Task 1.
5. The restore drill on a freshly restored box whose plane has rows only in its WAL: the count agrees with `/api/v1/projects`. Test in Task 5.

---

### Task 1: Delete the one-time import

**Files:**
- Delete: `src/ghsci/storage/project_import.py`, `tests/integration/test_project_import.py`
- Create: `src/ghsci/migrations/v1/control_sqlite/0015_drop_control_plane_import.sql`
- Modify: `src/ghsci/storage/manager.py` (`open_control_plane`), `src/ghsci/storage/interfaces/backend.py` (`export_projects`), `src/ghsci/storage/duckdb/backend.py`, `src/ghsci_server/storage_postgres/backend.py` (`export_projects`), `src/ghsci/storage/interfaces/project_config.py` (`ProjectExport`, `ExportedOrigin`, the export helper, `EXPORT_PROJECT_COLUMNS`), `src/ghsci_server/migrate.py` (`_plane_projects`), `tests/unit/storage/test_sqlite_control_plane.py`, `src/ghsci/migrations/CHECKSUMS.txt`
- Test: `tests/unit/storage/test_manager.py`

**Interfaces:**
- Produces: `StorageManager.open_control_plane() -> SqliteControlPlane` opens only the plane (never a global backend). `GlobalBackend` has no `export_projects`.

- [ ] **Step 1: Write the failing test** in `tests/unit/storage/test_manager.py`

```python
def test_opening_the_plane_never_touches_the_global_store(tmp_path, monkeypatch):
    manager = StorageManager(<community deployment on tmp_path>)
    monkeypatch.setattr(manager, "open_global_backend", lambda: pytest.fail("opened"))
    monkeypatch.setattr(manager, "open_maintenance_backend", lambda: pytest.fail("opened"))
    plane = manager.open_control_plane()
    try:
        tables = {r[0] for r in plane._con.execute(  # noqa: SLF001
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "control_plane_import" not in tables
    finally:
        plane.close()
```

Build the deployment the way the file's other tests do.

- [ ] **Step 2: Run it** — `pytest tests/unit/storage/test_manager.py::test_opening_the_plane_never_touches_the_global_store -v`. Expected: FAIL (`opened`).

- [ ] **Step 3: Delete the import.** Remove the import hook from `open_control_plane`; delete the files and symbols listed above; `0015_drop_control_plane_import.sql` is `DROP TABLE control_plane_import;`; simplify `migrate.py::_plane_projects` to open and close only the plane (no `_global_backend` read). Run `make migration-checksums`.

- [ ] **Step 4: Sweep and verify.**
  - `grep -rnE "project_import|import_global_projects|global_projects_imported|export_projects|ProjectExport|ExportedOrigin|EXPORT_PROJECT_COLUMNS|control_plane_import" src tests deploy scripts` → only the new migration and CHECKSUMS.txt.
  - `pytest tests/unit/storage tests/contract -q -n 6` and `pytest tests/integration/test_duckdb_to_postgres_migration.py -q` (Postgres DSN) → PASS.

- [ ] **Step 5: Commit** — `refactor(storage): delete the one-time project import`.

### Task 2: DuckDB global store keeps only the layers manifest

**Files:**
- Create: `src/ghsci/migrations/v1/global/0005_drop_frozen_tables.sql`
- Modify: `src/ghsci/migrations/CHECKSUMS.txt`, `tests/unit/test_cache_artifact_service.py`, `tests/unit/test_source_pins_storage.py` (they seed the DuckDB `projects` table), any other test the suite shows seeding a dropped table
- Test: `tests/contract/duckdb/test_schema_invariants.py`

**Interfaces:**
- Consumes: Task 1 (no reader of the frozen tables remains).

- [ ] **Step 1: Write the failing test** in `tests/contract/duckdb/test_schema_invariants.py`

```python
def test_the_global_store_holds_only_the_layers_manifest(tmp_path):
    with duckdb_backend(tmp_path) as backend:
        tables = <names in the global database's main schema, excluding the
                  migration runner's own bookkeeping table>
    assert tables == {"project_layers_manifest"}
```

- [ ] **Step 2: Run it.** Expected: FAIL listing `incidents, project_config_snapshot, projects, runs, tasks`.

- [ ] **Step 3: Write `0005_drop_frozen_tables.sql`**: drop `incidents`, `tasks`, `runs`, `project_config_snapshot`, `projects` (children first), with the `drop-table` destructive header. `make migration-checksums`. Fix the tests that seeded the dropped `projects` table (seed nothing, or seed the plane).

- [ ] **Step 4: Verify** — the new test passes; `pytest tests/unit tests/contract -q -n 6` PASS; `python deploy/migration_lint.py check` reports the migration as declared.

- [ ] **Step 5: Commit** — `refactor(storage): DuckDB global store keeps only the layers manifest`.

### Task 3: Postgres drops the frozen tables; the anchor keeps only id and owner

**Files:**
- Create: `src/ghsci_server/storage_postgres/migrations/0026_drop_frozen_tables.sql`
- Modify: `src/ghsci_server/storage_postgres/migrations/CHECKSUMS.txt` (or wherever this series records them), `src/ghsci_server/storage_postgres/project_anchor.py` (`ensure_anchor`), `src/ghsci_server/storage_postgres/backend.py` (`_PROJECT_TABLES_CHILD_FIRST`), `src/ghsci_server/migrate.py` (`_SKIPPED`, `_COPY_ORDER`), `tests/integration/test_postgres_rls.py`, `tests/integration/test_postgres_project_lifecycle.py`, `tests/integration/test_project_anchor_entry_points.py`, `tests/integration/test_postgres_runtime_roles.py`, any test reading the dropped columns
- Test: `tests/contract/test_project_anchor_contract.py`, `tests/integration/test_postgres_project_lifecycle.py`

**Interfaces:**
- Consumes: Task 1 (`export_projects` gone, so nothing reads `codename`/`name`/draft columns).
- Produces: `ensure_anchor(conn: Connection[Any], record: ProjectRecord) -> None` writes `(id, owner_id)`, `ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id`, then `create_project_partitions(conn, record.id)`. `ProjectAnchor.ensure(record)` unchanged.

- [ ] **Step 1: Write the failing tests.**
  - In `tests/contract/test_project_anchor_contract.py` (Postgres leg): `test_the_anchor_holds_only_identity_and_owner` — the `projects` columns are exactly `{"id", "owner_id", "created_at"}`; `test_a_reused_codename_never_blocks_an_anchor` — ensure two records with different ids, same owner and same codename → both rows exist; ensure the first again with a new owner → one row, new owner.
  - In `tests/integration/test_postgres_project_lifecycle.py`: `test_the_frozen_tables_and_their_types_are_gone` — `to_regclass` is NULL for `runs`, `tasks`, `incidents`, `project_config_snapshot`, and none of `run_kind`, `run_status`, `task_kind`, `task_status`, `incident_severity`, `config_source` is in `pg_type`. Keep (or add if missing) reset / delete / purge tests that call `delete_project_data` with `keep_identity` true and false and `purge_project_data` after the migration, asserting reset keeps the anchor and partitions and delete removes it.

- [ ] **Step 2: Run them** (Postgres DSN). Expected: FAIL (extra columns; tables present).

- [ ] **Step 3: Write `0026_drop_frozen_tables.sql`.**
  - `CREATE OR REPLACE FUNCTION` `delete_project_data(uuid, boolean, boolean)` and `purge_project_data()` with the same signatures, bodies and grants as `0024`, minus every statement or list entry naming `tasks`, `runs`, `incidents`, `project_config_snapshot` (the `keep_identity` skip-list then only matters for the anchor branch; keep the parameter, it decides whether reset keeps the anchor).
  - `DROP TABLE` the four tables; `DROP TYPE` the six enums.
  - `ALTER TABLE projects DROP COLUMN` `codename`, `name`, `draft_config_json`, `origin_template_id`, `origin_template_version`, `origin_template_hash`, `creation_idempotency_key`, `creation_request_fingerprint` (their unique indexes go with them; `ix_projects_owner` stays).
  - Destructive header naming every rule the linter reports (`drop-table`, `drop-column`, and the type drop's rule).
  - Record the checksum.

- [ ] **Step 4: Update the code and tests** — `ensure_anchor` as in Interfaces; drop the frozen names from `_PROJECT_TABLES_CHILD_FIRST` and whatever `migrate.py` derives from it; tests stop allowing for or reading the dropped tables and columns.

- [ ] **Step 5: Verify** — new tests PASS; `pytest tests/integration -q -n 6 -m "not network" -k "postgres or anchor or migration or lifecycle or rls"` (Postgres DSN) PASS with the app/maintenance-login legs not skipped; `grep -rnE "\b(runs|tasks|incidents|project_config_snapshot)\b" src/ghsci_server tests/integration/test_postgres*` returns no live reference (shipped migrations excepted).

- [ ] **Step 6: Commit** — `refactor(postgres): drop the frozen tables; the anchor keeps id and owner`.

### Task 4: Trim the plane repository

**Files:**
- Modify: `src/ghsci/storage/sqlite/repositories/project_config.py`, `src/ghsci/storage/interfaces/project_config.py`, `src/ghsci/storage/duckdb/threadsafe.py` and `src/ghsci/orchestration/resolver/source_canonicalization.py` (docstrings naming `save_intent`), `tests/contract/test_project_config_repository_contract.py`, `tests/contract/test_control_plane_project_delete_contract.py`, `tests/unit/test_builtin_examples.py`, `tests/unit/test_loader_optional_upstreams.py`, `tests/unit/test_validate_static_apply_config.py`, `tests/integration/test_maintenance.py`, and any other caller the grep finds

**Interfaces:**
- Produces: the plane repository and `ProjectConfigRepository` have no `save_intent` and no `delete_project`; `delete_project_if_present` is the one delete.

- [ ] **Step 1: Move the contract cases** — the `delete_project` cases (the leak test included) assert the same through `delete_project_if_present` (it returns whether the project existed; deleting an absent project returns `False`). Run them → PASS on current code.

- [ ] **Step 2: Remove `save_intent` and `delete_project`** from the repository and the port; fix `delete_project_if_present`'s docstring; tests that seeded with `save_intent` use `save_draft` (add one shared seeding helper in `tests/_support/` only if three or more tests need the same lines).

- [ ] **Step 3: Verify** — `grep -rnE "save_intent|\.delete_project\(" src tests` → no hit (the HTTP route `delete_project` handler excepted); `pytest tests/unit tests/contract -q -n 6` and `pytest tests/integration/test_maintenance.py -q` PASS.

- [ ] **Step 4: Commit** — `refactor(storage): one way to seed and one way to delete a plane project`.

### Task 5: Restore drill counts what the API lists

**Files:**
- Modify: `deploy/restore_drill.py` (`plane_project_count`)
- Test: the restore-drill test module (`grep -rln plane_project_count tests`)

- [ ] **Step 1: Write the failing tests.**
  - `test_a_restored_plane_counts_rows_still_in_its_wal` — create a plane in WAL mode, insert one project without checkpointing (keep the writer open, or copy the db and `-wal` files as a backup would), call `plane_project_count` → `1`.
  - `test_the_drill_hides_the_deletions_the_app_hides` — for each stage in `ghsci.storage.interfaces.deletion.ACTIVE_DELETION_STAGES` the project is not counted; for `done` and `failed` it is.

- [ ] **Step 2: Run them.** Expected: the WAL test FAILS (`0`).

- [ ] **Step 3: Fix** — open the plane read-only without `immutable=1` (`mode=ro`), so SQLite reads the WAL. Keep the stage list in the script only if the drill host cannot import `ghsci`; if it can, import `ACTIVE_DELETION_STAGES` and delete the hard-coded list; if it cannot, the second test is what keeps the two in step.

- [ ] **Step 4: Verify** — both tests PASS.

- [ ] **Step 5: Commit** — `fix(deploy): the restore drill counts what the API lists`.

### Task 6: #994's deferred code minors

**Files:** as each item names (`src/ghsci/launch/run_launcher.py`, `src/ghsci/api/__init__.py`, `src/ghsci/api/deletion_service.py`, `src/ghsci/api/template_instantiation.py`, `src/ghsci/api/errors.py`, the docs app that builds a `SqliteControlPlane`, `tests/conftest.py`, `tests/_support/control_plane.py`, `tests/integration/test_real_chain_idempotency.py`, `tests/unit/test_orchestrator.py`, the incident and plane contract tests, the diagnostics test)

- [ ] **Step 1: Template replay** — failing test in `tests/integration/test_template_instantiation.py`: `test_replaying_a_key_with_a_different_request_while_its_copy_is_deleted_is_a_key_conflict` → `IdempotencyKeyConflictError`. Fix: compare the fingerprint before the active-deletion check. Make `ProjectInUseError`'s shared detail text true for every caller (no "delete, reset, or cleanup" list).
- [ ] **Step 2: Plane contract gaps** — tests for an invalid `claim_task` transition and `create_tasks` with an unknown phase (add only if missing; if one fails, fix the plane).
- [ ] **Step 3: Diagnostics** — a test asserts `root_incident` is set when a task has its own incident.
- [ ] **Step 4: Dead and stale code** — `run_launcher`'s dead `run_row` parameter; `progress_backend` required, not optional-then-raise; stale `create_app(backend)` references; local `ProjectInUseError` imports moved to module level; the docs app closes its plane.
- [ ] **Step 5: Test hygiene** — the `mkdtemp` plane cleaned up; the test opening two planes on one file opens one; root `conftest.py` imports `SqliteControlPlane` where used, not at module level; `_run_variation`'s unused `global_backend` removed; the private `_cell_batch` import replaced by a shared helper or public name; the loader-order check in `test_orchestrator` asserts the order again; the incident contract fixture's single parameter inlined; the stale "P2" comment gone.
- [ ] **Step 6: Verify** — `make lint type-check`, `lint-imports`, `pytest tests/unit tests/contract -q -n 6`, and the touched integration files PASS.
- [ ] **Step 7: Commit** — `chore: clear #994's deferred minors`.

### Task 7: Docs and the full gate

**Files:** `docs/adr/0026-control-plane-owns-projects.md`, `docs/architecture/02_DATABASE_ARCHITECTURE.md`, `03_STORAGE_ABSTRACTION.md`, `12_ORCHESTRATION.md`, `21_MULTI_USER.md`, `POSTGRES_RUNTIME_ROLES.md`, `CHANGELOG.md`, `docs/DEPLOY.md`

- [ ] **Step 1: Docs** — ADR 0026 notes the follow-up release; architecture docs stop describing frozen tables, the import, the old anchor columns and the worker writing global tasks; CHANGELOG says what is dropped, that the deploy holds for `deploy.sh --approve-destructive`, and that a deployment that skipped #994's release loses its pre-#994 projects; `DEPLOY.md` notes the approve step.
- [ ] **Step 2: Sweep** — `grep -rnE "frozen|import_global_projects|control_plane_import|export_projects|save_intent|draft_config_json|project_config_snapshot" docs src tests deploy scripts` (excluding `docs/superpowers/`, older ADRs and shipped migrations) → nothing describing current behaviour.
- [ ] **Step 3: Full gate** — `make lint type-check`, `lint-imports`, `python deploy/migration_lint.py check`, `make test-fast`, `pytest tests/integration tests/e2e -q -n 6 -m "not network"` with the Postgres DSN → PASS, Postgres legs not skipped.
- [ ] **Step 4: Commit** — `docs: the frozen project tables are gone`.
