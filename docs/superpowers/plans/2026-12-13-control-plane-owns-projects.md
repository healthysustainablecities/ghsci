# The control plane owns projects — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the SQLite control plane the only store of projects, drafts and snapshots in both editions, and remove the legacy run/task/incident ledger code.

**Architecture:** First the dead ledger code goes, fixing the incident routes on the way (its tables stay, frozen, until the follow-up release). Then a one-method `ProjectAnchor` port on the maintenance backend gives Postgres the `projects` row its foreign keys, partitions and row-level security need. The plane becomes a required dependency, existing projects are imported into it once by the first process that opens it, every reader and writer switches to it, and the three-copy repository and the mirror are deleted.

**Tech Stack:** Python 3.12, FastAPI, SQLite (`storage/sqlite`), DuckDB 2.0.1, Postgres (`ghsci_server/storage_postgres`), pydantic v2, pytest, import-linter.

**Spec:** `docs/superpowers/specs/2026-12-13-control-plane-owns-projects-design.md` (D1-D9). ADR: `docs/adr/0026-control-plane-owns-projects.md`.

## Global Constraints

- Branch `refactor/control-plane-owns-projects`, worktree `.claude/worktrees/control-plane-owns-projects`. Never commit to main; push or open a PR only on the owner's words.
- Run every tool through the worktree's `.venv` (`PATH="$PWD/.venv/bin:$PATH"`); DuckDB stays at `==2.0.1`.
- Gates per task: `make lint type-check test-fast`; before the final review also `make test-pre-merge` and `pytest tests/e2e`. Postgres tests need the local Postgres the Makefile targets start; a skipped Postgres suite is reported as skipped, never as passed.
- No destructive migration in this release (no `DROP TABLE`/`DROP COLUMN`): the frozen tables are dropped in the follow-up release. The only new migration is the plane's `0014_control_plane_import.sql`, recorded with `make migration-checksums`.
- Postgres anchor writes go through the maintenance backend only (`StorageManager.open_maintenance_backend()`, `app.state.maintenance_backend`), never the restricted `ghsci_app` pool.
- Stage named files only (`git add <paths>`), never `git add -A`; never `git stash` bare.
- No compatibility shims: a removed name is removed everywhere (src, tests, docs), not aliased.
- `mypy --strict src/ghsci` stays clean and `lint-imports` keeps all contracts.

## Review Focus

1. A project whose deletion is parked (`blocked`): invisible in every list and lookup, its codename still taken (a new `x` becomes `x_2`); a terminally `failed` deletion makes it visible again. Test in Task 6.
2. A Postgres project created through each entry point (draft PUT with `create_if_absent`, template, duplicate, built-in example clone, upload migration) has its anchor row and partitions before its first workflow writes data. Test in Task 6.
3. The import interrupted (process killed mid-transaction) or failing: plane unchanged, marker unset, process does not start; the next start imports everything. Test in Task 5.
4. Owner transfer stored mid-way by the old code (state `duck_updated` or `mirrored`): resume completes, plane owner and anchor owner are the destination. Test in Task 6.
5. Workflow start racing a deletion request: either the workflow is refused (404) or the deletion parks; never a re-created anchor after `global_records`. Test in Task 6.

---

### Task 1: Incident routes read the control plane

**Files:**
- Modify: `src/ghsci/api/routes/incidents.py` (`get_incident` :205, `list_run_incidents` :230, `run_diagnostics` :257-285, `list_project_incidents` :360-368)
- Test: `tests/e2e/test_incidents_endpoints.py`

**Interfaces:**
- Consumes: `SqliteControlPlane.incident` (`storage/sqlite/repositories/incident.py`: `record(IncidentWrite)` :48, `get`, `list_for_run`, `list_for_project`, `root_for_run`).
- Produces: incident routes that read only the plane (the global `incident` member is unused after this task; Task 2 deletes it).

- [ ] **Step 1: Write the failing tests** in `tests/e2e/test_incidents_endpoints.py`, in the file's own style (each test takes `tmp_path` and builds its app; attach the plane with `tests/_support/workflow_plane.py::attach_workflow_plane`): `test_a_workflow_incident_is_served_by_id` and `test_a_workflow_incident_is_listed_for_its_run_and_project`. Record one `IncidentWrite` through `app.state.control_plane.incident.record(...)` with a phase-run id as `run_id`; assert `GET /api/v1/incidents/{id}` returns it, and `GET /api/v1/runs/{phase_run_id}/incidents` and `GET /api/v1/projects/{project_id}/incidents` list exactly that id.
- [ ] **Step 2: Run them.** `pytest tests/e2e/test_incidents_endpoints.py -k workflow_incident -q`. Expected: FAIL (404 / empty: the routes read the global table).
- [ ] **Step 3: Point the four routes at `get_control_plane(request).incident`.** In `run_diagnostics` delete the global branch (`backend.run.get`, `backend.task.list_for_run`) and keep the control-plane branch. Move tests in the file that seed incidents through the global backend (`backend.complete_task_with_incident`, `backend.incident.record`) to the plane, or delete the ones that only test the global path.
- [ ] **Step 4: Run** `pytest tests/e2e/test_incidents_endpoints.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(incidents): serve workflow incidents from the control plane`.

### Task 2: Remove the legacy run/task/incident ledger code

**Files:**
- Modify: `src/ghsci/storage/interfaces/run.py`, `task.py` (delete `RunRepository` :111-132, `TaskRepository` :139-154; keep the progress types and protocols, spec D6); `interfaces/backend.py` (delete `GlobalBackend.run`/`.task`/`.incident` :231-235, the `OrchestrationProgressBackend` base of `GlobalBackend` :217, `RunTaskBackend` :142-158 and its export in `interfaces/__init__.py:12,165`); `storage/row_mapping.py` (`run_row`, `task_row`); `storage/duckdb/backend.py` (members :481-482, mixin :408, the `runs`/`tasks` statements in delete/reset/verify/purge :680-681, :786-787, :827-831, :860-861, :930-931 and the two-transaction split they needed); `ghsci_server/storage_postgres/backend.py` (members :153-154, mixin :95, busy guard :295-330 → plain `yield`, verify count :367-371, `"incidents"` :80 and `"runs"` :82 in `_PROJECT_TABLES_CHILD_FIRST`); `api/app.py` (startup reconcile :304-306 and the `reconcile_at_startup` knob); `launch/run_launcher.py` (`fail_owned_run`'s `backend.run` branch :224-231; `spawn` takes `progress_backend` only, :517); `ghsci_server/migrate.py` (drop `runs`, `tasks`, `incidents` from `_COPY_ORDER` :82-92 and :363-365); `api/deletion_service.py` (busy check)
- Delete: `src/ghsci/storage/duckdb/run.py`, `task.py`, `ghsci_server/storage_postgres/run.py`, `task.py`, the global incident repositories (`grep -ln "class .*IncidentRepository" src/ghsci/storage/duckdb src/ghsci_server`), `src/ghsci/storage/_incident_completion.py`, `tests/contract/test_run_repository_contract.py`, `tests/integration/test_postgres_orchestration_guards.py`
- Create: `tests/_support/progress.py`
- Test: `tests/integration/test_project_deletion_service.py`, `tests/integration/test_postgres_deletion_busy.py`; the orchestrator test files listed in Step 4

**Interfaces:**
- Consumes: `WorkflowProgressBackend` (`workflow/progress.py`), `tests/_support/workflow_plane.py::open_running_phase(plane, project_id, phase_key)`.
- Produces: `tests/_support/progress.py::plane_progress(plane: SqliteControlPlane, project_id: ProjectId, phase_key: str = "data_preparation") -> WorkflowProgressBackend` (opens a running workflow and phase, returns the adapter the orchestrator writes through). `GlobalBackend` without `run`, `task`, `incident`.

- [ ] **Step 1: Write the failing busy tests.** In `tests/integration/test_project_deletion_service.py` (fixture `control`), `test_deletion_parks_while_the_plane_has_a_running_workflow`: `open_running_phase(control, pid, "data_preparation")`, request the deletion through the service, assert the operation is `blocked` at stage `pending` and the project directory still exists. In `tests/integration/test_postgres_deletion_busy.py`, the same scenario on Postgres, replacing the file's `runs`-row setup.
- [ ] **Step 2: Run them.** Expected: the Postgres one FAILS (its guard reads `runs`, which nothing writes); the DuckDB one may already pass through the file claim.
- [ ] **Step 3: In `ProjectDeletionService`, before the `global_records` stage,** raise `ProjectInUseError(project_id, reason=f"workflow {w.id} is {w.status}")` when `self._control.workflow.list_non_terminal_workflows()` has one for the project. Delete the Postgres `runs` guard.
- [ ] **Step 4: Write `plane_progress`** and convert each test that builds `Orchestrator(global_backend=<real backend>)` to `Orchestrator(global_backend=plane_progress(plane, pid))`: `tests/integration/test_orchestrator.py`, `test_run_lineage.py`, `test_green_space_reapply.py`, `test_urban_heat_reapply.py`, `test_source_downloads.py`, `test_real_chain_idempotency.py`, `test_pmtiles_overlaps_indicators.py`, `test_loader_noop_reuse.py`, `test_loader_reuse_source_switch.py`, `test_input_cache_parity.py`, `test_ephemeral_sample_grain.py`, `test_early_cutoff.py`, `test_custom_areas_add_up.py`, `test_reuse_key_worker.py`, `test_worker_subprocess.py`, `test_resume_drill.py`, `tests/_support/real_chain.py:132`, `tests/e2e/test_lineage_emission.py`. Assertions that read `backend.run.get(...)` read the plane's phase/task rows instead (`workflow/progress.py` maps the statuses). Find stragglers with `grep -rln "global_backend=.*backend\b" tests`.
- [ ] **Step 5: Delete the ledger code listed under Files.** Trim the run/task/incident parts of `tests/integration/test_postgres_backend_global.py`, `test_postgres_global_schema.py`, `tests/contract/duckdb/test_schema_invariants.py`, `test_maintenance.py`, `test_project_deletion.py`, `tests/e2e/test_deployment_factory_guards.py`. The frozen tables stay in the schemas (no migration).
- [ ] **Step 6: Run** `grep -rnE "RunRepository|TaskRepository|IncidentCompletionMixin|RunTaskBackend|_incident_completion|backend\.(run|task|incident)\b|complete_task_with_incident\(" src tests`. Expected: no hits except `complete_task_with_incident` on `WorkflowProgressBackend` / the worker adapters. Then `make lint type-check test-fast`. Expected: PASS.
- [ ] **Step 7: Commit** `refactor(storage): remove the legacy run, task and incident ledger code`.

### Task 3: The `ProjectAnchor` port

**Files:**
- Create: `src/ghsci/storage/interfaces/project_anchor.py`, `src/ghsci/storage/duckdb/project_anchor.py`, `src/ghsci_server/storage_postgres/project_anchor.py`, `tests/contract/test_project_anchor_contract.py`
- Modify: `storage/interfaces/backend.py` (`GlobalBackend.project_anchor: ProjectAnchor`), both backends' constructors

**Interfaces:**
- Consumes: `ProjectRecord` (`storage/interfaces/project_config.py`), `create_project_partitions(conn, project_id)` (`ghsci_server/storage_postgres`, imported today by `project_config.py:47`).
- Produces (spec D3):

```python
class ProjectAnchor(Protocol):
    def ensure(self, record: ProjectRecord) -> None: ...
```

`DuckdbProjectAnchor.ensure` does nothing. `PostgresProjectAnchor.ensure`: one transaction, `INSERT INTO projects (id, codename, name, owner_id) … ON CONFLICT (id) DO UPDATE SET codename, name, owner_id`, then `create_project_partitions(conn, id)`.

- [ ] **Step 1: Write the contract tests** (Postgres only; DuckDB's is a no-op), on the maintenance backend:
  - `test_ensure_is_idempotent_and_follows_the_owner`: `ensure(record)` twice, then `ensure(record with owner B)`; `SELECT owner_id FROM projects WHERE id = …` returns B, one row.
  - `test_an_ensured_project_takes_data_rows`: after `ensure`, write one feature row for the project through `open_project(...)`; it lands in the project's own partition, not DEFAULT.
- [ ] **Step 2: Run them.** Expected: FAIL (`AttributeError: project_anchor`).
- [ ] **Step 3: Implement the port and both adapters.**
- [ ] **Step 4: Run** the contract test and `make lint type-check`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(storage): a project anchor for the edition whose data references projects`.

### Task 4: The control plane is a required dependency

**Files:**
- Modify: `src/ghsci/api/app.py` (`create_app(backend, *, control_plane: SqliteControlPlane, …)`; `_build_app` passes the durable one), `api/docs_app.py:101`, `api/dependencies.py` (`get_control_plane(request) -> SqliteControlPlane`), `api/workflow_wiring.py` (no longer sets `app.state.control_plane`; passes the plane to `AccountDeletionService` :453 and to the phase thunk factories :386-403), `api/account_deletion.py`, `workflow/phase_thunks.py` (factories take `plane`), `api/maintenance_service.py`, `api/builtin_examples.py`, `api/template_instantiation.py` (`self._control` required), `api/routes/projects.py` (delete the inline delete path :493-505)
- Modify: `tests/_support/workflow_plane.py` (new `make_control_plane(tmp_path) -> SqliteControlPlane`; `attach_workflow_plane` keeps the registry and deletion service, the plane comes from `create_app`), every test calling `create_app(` (`grep -rln "create_app(" tests`)
- Test: `tests/unit/test_app_requires_control_plane.py` (create)

**Interfaces:**
- Consumes: `SqliteControlPlane(path)`.
- Produces: `create_app(..., control_plane=...)` required; `get_control_plane` never `None`; `AccountDeletionService(backend, control_plane, …)`; phase thunk factories with a `plane` parameter. No behaviour change yet: projects are still read from the global store.

- [ ] **Step 1: Write the failing test** `test_create_app_requires_a_control_plane`: `create_app(backend)` raises `TypeError` mentioning `control_plane`.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Make the parameter required and thread the plane** to the services named above; drop every `if plane is None` / `if self._control is None` branch.
- [ ] **Step 4: Update the test apps** to pass `control_plane=make_control_plane(tmp_path)`. Run `make test-fast`. Expected: PASS.
- [ ] **Step 5: Commit** `refactor(api): the control plane is a required dependency`.

### Task 5: Import existing projects into the plane, once

**Files:**
- Create: `src/ghsci/migrations/v1/control_sqlite/0014_control_plane_import.sql` (`CREATE TABLE control_plane_import (name TEXT NOT NULL PRIMARY KEY, completed_at TEXT NOT NULL) STRICT;`), `src/ghsci/storage/project_import.py`, `tests/integration/test_project_import.py`
- Modify: `storage/interfaces/project_config.py` (`ProjectExport`), `storage/interfaces/backend.py` (`GlobalBackend.export_projects`), both backends, `storage/manager.py` (`open_control_plane` runs the import before first return), `src/ghsci/migrations/CHECKSUMS.txt`

**Interfaces:**
- Consumes: the global stores' `projects` and `project_config_snapshot` tables, read with SQL (not the repositories Task 7 deletes), after the global store's migrations ran.
- Produces:

```python
class ProjectExport(BaseModel):
    record: ProjectRecord
    origin: TemplateOrigin | None          # id, version, hash
    draft: dict[str, object] | None
    creation_idempotency_key: str | None
    creation_request_fingerprint: str | None
    snapshots: list[ConfigSnapshot]

GlobalBackend.export_projects(self) -> list[ProjectExport]
storage/project_import.py:
    import_global_projects(backend: GlobalBackend, plane: SqliteControlPlane) -> int
    # no-op once control_plane_import has 'global_projects'; else, in ONE plane
    # transaction: upsert every exported project (global values win), insert
    # absent snapshots by id, delete plane project rows not exported, set marker.
    # Errors propagate (fail closed). Returns the number of projects imported.
```

- [ ] **Step 1: Write the failing tests** in `tests/integration/test_project_import.py`, both editions, seeding the global store through its current repository (deleted in Task 7):
  - `test_every_global_project_and_snapshot_reaches_the_plane`: two projects, one with two snapshots and a template origin; after import, the plane returns the same ids, owner, codename, draft, origin (id, version, hash), idempotency key and snapshot ids.
  - `test_a_mirrored_project_takes_the_global_values`: plane row with `owner_id=None` and an old draft; after import, the global owner and draft.
  - `test_a_plane_row_without_a_global_project_is_removed`.
  - `test_unowned_codenames_that_swap_do_not_collide`: global unowned `x` (id A) and `x_2` (id B); plane mirror rows hold A=`x_2`, B=`x`; import succeeds.
  - `test_the_import_runs_once`: second call returns 0 and changes nothing.
  - `test_a_failed_import_changes_nothing_and_raises` (Review Focus 3): make `export_projects` return a project whose snapshot violates a constraint; the call raises, the plane is unchanged, the marker unset; a clean second call imports everything.
  - `test_opening_the_plane_imports`: `StorageManager(...).open_control_plane()` on a data dir with a global project returns a plane that has it.
- [ ] **Step 2: Run them.** Expected: FAIL (`export_projects` undefined).
- [ ] **Step 3: Implement** the migration (then `make migration-checksums`), `ProjectExport`, `export_projects` on both backends, `import_global_projects`, and the call in `open_control_plane`.
- [ ] **Step 4: Run** the file on both editions, then `make test-fast`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(storage): import the global store's projects into the control plane once`.

### Task 6: Every project read and write goes to the plane

**Files:**
- Modify: `api/dependencies.py` (`get_project_config_repo` and `_owned_project` :67, :222 read `get_control_plane(request).project_config`); `storage/sqlite/repositories/project_config.py` (D4 filter; `_codename_taken_by_other` stays unfiltered; every write stamps `owner_id` when given; new `exists_unfiltered(project_id) -> bool`); `storage/sqlite/repositories/workflow.py` or the workflow service (create the workflow row in one transaction with the "no active deletion" check, D4); every global-store call site: `api/workflow_service.py` (+ `ensure` after the workflow commits), `workflow/phase_thunks.py` (:463, :478, :574-580), `launch/data_preparation.py`, `api/workflow_wiring.py:369`, `api/template_instantiation.py`, `api/transfer_service.py`, `api/account_deletion.py`, `api/maintenance_service.py`, `api/usage_sweep.py`, `api/builtin_examples.py`, `api/lifespan.py:289` + `launch/gtfs_link_keys.py` (known projects from the plane), `api/project_db.py`, `api/workspace.py`, `api/analysis_state.py`, `api/map_generation.py`, routes (`health`, `workflow`, `account`, `reports`, `incidents`, `admin/users`, `indicators`, `gtfs`, `projects`), `api/indicator_service.py`, `auth/bootstrap.py`, `auth/activate.py`, `auth/migrate_uploads.py`, `scripts/reclaim_disk.py`, `deploy/restore_drill.py:241,321` (count plane projects); both backends' `delete_project`, `reset_project`, `delete_indicator_results`, `delete_all_indicator_results`, `verify_project_absent`, `delete_project_records_if_present` (D5); `api/deletion_service.py` (`verified` also asserts `not plane.project_config.exists_unfiltered(id)`); `storage/interfaces/isolation.py` (`TransferState` docstring, D8)
- Test: `tests/integration/test_project_deletion_service.py`, `test_ownership_transfer.py`, `test_template_instantiation.py`, `test_maintenance.py`, `tests/integration/test_project_anchor_entry_points.py` (create)

**Interfaces:**
- Consumes: Task 3 `maintenance_backend.project_anchor.ensure`, Task 4 required plane, Task 5 import.
- Produces: no non-test use of a global backend's `project_config` left; `ensure` at every create path, template instantiation, transfer, adopt, upload migration and workflow start.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_project_being_deleted_is_invisible` (Review Focus 1): a deletion parked `blocked`; `GET /projects` omits it, `GET /projects/{id}` is 404; a new project named `x` gets `x_2`; mark the operation `failed`: the project is listed again.
  - `test_every_entry_point_anchors_the_project` (Review Focus 2, Postgres): create through draft PUT `create_if_absent`, template, duplicate, built-in example clone and upload migration; each has a `projects` row and its partitions.
  - `test_a_transfer_stored_mid_way_by_the_old_code_resumes` (Review Focus 4): seed an `ownership_transfer_operation` in state `duck_updated`, resume; plane owner and Postgres `projects.owner_id` are the destination.
  - `test_a_workflow_cannot_start_on_a_project_being_deleted` (Review Focus 5): request deletion, then `POST` workflow start: 404, and no `projects` row is re-created after `global_records`.
  - `test_reset_keeps_the_project_and_factory_reset_empties_it`: reset keeps the plane row, draft, snapshots; factory reset leaves no plane project and no Postgres `projects` row.
  - `test_the_plane_is_the_only_project_store`: create a project over HTTP; the global DuckDB `projects` table gains no row.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Switch every call site** in the Files list to the plane; add the `ensure` calls on the maintenance backend; remove the backends' existence checks (the caller checks the plane and raises `UnknownProjectError`); add to the six D4 reads `AND NOT EXISTS (SELECT 1 FROM project_deletion_operation d WHERE d.project_id = projects.id AND d.stage IN (<ACTIVE_DELETION_STAGES>))`.
- [ ] **Step 4: Update `tests/_support/backends.py::open_project`** to `plane.project_config.save_intent` + `maintenance_backend.project_anchor.ensure` (Postgres `config_snapshot_id` columns carry no FK). Run `make test-fast` and the test files above on both editions. Expected: PASS.
- [ ] **Step 5: Run** `grep -rnE "project_config\b" src scripts deploy | grep -vE "sqlite|control_plane|plane\.|_control\.|interfaces/project_config|project_import"`. Expected: only the two global repository modules Task 7 deletes and their `GlobalBackend` member.
- [ ] **Step 6: Commit** `refactor(projects): the control plane is the only project store`.

### Task 7: Delete the global project repositories and the mirror

**Files:**
- Delete: `src/ghsci/storage/duckdb/project_config.py`, `src/ghsci_server/storage_postgres/project_config.py`
- Modify: `storage/interfaces/backend.py` (`GlobalBackend.project_config` removed), both backends; `storage/sqlite/repositories/project_config.py` (delete `mirror_snapshot` :311; the absent-row no-op branches, around :391 and :419, raise `UnknownProjectError`); `storage/interfaces/project_config.py:210` docstring; `api/errors.py` (`MirrorReconciliationError` :493); `api/template_instantiation.py` (`_reconcile_mirror`, lingering-row check :157-168); `api/transfer_service.py` (`self._mirror`); `api/routes/admin/transfers.py:127`; `auth/activate.py` (`_check_mirror_agreement` :217-242); `auth/migrate_uploads.py:170-184`; `api/workflow_service.py:91-104,158`; `launch/gtfs_link_keys.py` (one repository, not `*copies`); `storage/sqlite/backend.py:88-98` docstring; `tests/_support/control_plane.py` (the project-config contract runs on SQLite only); `pyproject.toml:344-345` (ruff per-file ignores of deleted files)
- Test: `tests/contract/test_project_config_repository_contract.py`

**Interfaces:**
- Consumes: Task 6 (no callers left).
- Produces: one `ProjectConfigRepository` implementation; `export_projects` (Task 5) is the only reader of the frozen tables.

- [ ] **Step 1: Run** `grep -rnE "mirror_snapshot|MirrorReconciliationError|_check_mirror_agreement|_reconcile_mirror|DuckdbProjectConfigRepository|PostgresProjectConfigRepository" src tests`. Expected: hits (the code to delete).
- [ ] **Step 2: Delete it all;** reword every "mirror" docstring and comment that now describes the owner (`grep -rni "mirror" src/ghsci/api src/ghsci/auth src/ghsci/storage/sqlite`).
- [ ] **Step 3: Run** the Step 1 grep again. Expected: no hits. Then `make lint type-check test-fast` and `lint-imports`. Expected: PASS.
- [ ] **Step 4: Commit** `refactor(storage): one project repository; delete the mirror`.

### Task 8: The DuckDB-to-Postgres port reads projects from the plane

**Files:**
- Modify: `src/ghsci_server/migrate.py` (project ids from the plane instead of DuckDB `projects` :550-556; drop `projects` and `project_config_snapshot` from `_COPY_ORDER` :82-92; `ensure` each project on the target's maintenance backend before its data copy)
- Test: the existing `migrate.py` integration test (`grep -rln "ghsci_server.migrate\|from ghsci_server import migrate" tests`)

**Interfaces:**
- Consumes: Task 3 `ensure`, Task 5 (opening the plane imports).
- Produces: a port that carries post-cutover projects.

- [ ] **Step 1: Write the failing test** `test_a_project_created_after_the_cutover_is_ported`: create a project through the plane only, run the port; the target Postgres has its `projects` row and its copied feature rows.
- [ ] **Step 2: Run it.** Expected: FAIL (the id is not listed; the data copy hits the FK).
- [ ] **Step 3: Implement** the three changes listed under Files.
- [ ] **Step 4: Run** the test file. Expected: PASS.
- [ ] **Step 5: Commit** `fix(migrate): port projects from the control plane`.

### Task 9: Documents, changelog, full gates

**Files:**
- Modify: `docs/adr/0003-server-owned-project-workflow.md`, `0005-single-worker-api-retained.md`, `0007-two-editions-duckdb-and-postgis.md` (one "Superseded in part by ADR 0026" line each); `docs/adr/0026-control-plane-owns-projects.md` (status); `docs/architecture/02_DATABASE_ARCHITECTURE.md`, `03_STORAGE_ABSTRACTION.md`, `04_CONFIGURATION_MANAGEMENT.md`, `06_CANONICAL_DATA_MODEL.md`, `12_ORCHESTRATION.md` (Run/Task model), `16_SECURITY_AND_DEPLOYMENT.md:96-108` (projects live in `global.sqlite`), `21_MULTI_USER.md`, `CONFIGURATION_REFERENCE.md`, `v2/README.md`; `docs/DEPLOY.md:969-977,1010,1563,1900`; docstrings `interfaces/run.py:1-21`, `interfaces/project_config.py:319`, `worker_ipc.py:12`, `duckdb/backend.py:6`, `storage/manager.py:167-185`; `CHANGELOG.md` (Unreleased)

- [ ] **Step 1: Update the documents** so none describes the global store as holding projects or a live `runs`/`tasks` ledger (`grep -rnE "global\.duckdb|runs table|tasks table|lazy mirror|mirror row" docs src/ghsci/storage`). One CHANGELOG entry: projects now live in the control plane (`global.sqlite`, already backed up); a one-time import at first start; incident pages now show workflow incidents; pre-cutover run history is gone; **rolling back to the previous release loses projects and drafts created or saved since, so restore the pre-deploy backup instead**. Same rollback warning in `DEPLOY.md`.
- [ ] **Step 2: Run** `make lint type-check test-fast`, `make test-pre-merge`, `pytest tests/e2e`, `python deploy/migration_lint.py`. Expected: all PASS, no destructive migration reported, Postgres suites run (not skipped).
- [ ] **Step 3: Commit** `docs: the control plane owns projects (ADR 0026)`.
