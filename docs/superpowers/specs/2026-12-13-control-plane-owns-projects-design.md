# The control plane owns projects — design

Date: 2026-12-13. Status: proposed (owner chose "option A" in the 2026-12-13 architecture review).
ADR: `docs/adr/0026-control-plane-owns-projects.md`.

## Why

A project (identity, owner, draft settings, frozen config snapshots) is written by one
17-method `ProjectConfigRepository` with three implementations, about 1,950 lines:

| Store | File | Role today |
|---|---|---|
| global DuckDB (community edition) | `storage/duckdb/project_config.py` (600) | source of truth |
| Postgres (server edition) | `ghsci_server/storage_postgres/project_config.py` (658) | source of truth |
| SQLite control plane (both editions, `data_dir/global.sqlite`) | `storage/sqlite/repositories/project_config.py` (687) | one-way mirror |

The mirror exists so workflow rows have a project and a snapshot to reference
(ADR 0003). Keeping it in step costs:

- a lazy copy at workflow start (`api/workflow_service.py:91-104,158`) and an eager one,
  with reconciliation and `MirrorReconciliationError`, at template instantiation
  (`api/template_instantiation.py:113-229`);
- double writes in owner transfer (`api/transfer_service.py`), adoption (`auth/bootstrap.py:140-146`),
  upload migration and GTFS key rewrites; an agreement check at activation (`auth/activate.py:217-242`);
- readers that must pick a side: the admin page reads the global store because the mirror is
  lazy (`api/routes/admin/users.py:336-341`); startup lease probing reads the mirror and so
  sees only projects that ran (`api/workflow_wiring.py:73`);
- a deletion that spans both stores in five resumable stages (`api/deletion_service.py`);
- drift, already present: rows the lazy copy creates carry no owner
  (`workflow_service.py:98`, `transfer_service.py:139`; the plane stamps the owner on
  INSERT only, `sqlite/repositories/project_config.py:481-495`), and the snapshot data
  preparation creates is never copied (`workflow/phase_thunks.py:580`).

A second, older ledger sits beside it: the global `runs`/`tasks` tables and their
repositories. Nothing writes them since the workflow cutover (`storage/interfaces/run.py:13-21`);
all progress goes through `workflow/progress.py::WorkflowProgressBackend`. They survive only
through readers (startup reconcile, the diagnostics fallback, delete/reset/verify/purge,
the Postgres busy guard) and tests. The global `incidents` table is in the same state, and it
hides a live bug: workflow incidents are written to the plane (`phase_thunks.py:171,271,686`),
but `GET /incidents/{id}`, `GET /runs/{id}/incidents` and `GET /projects/{id}/incidents`
read the global table (`api/routes/incidents.py:205,230,368`), so they never show a
post-cutover incident.

## Goal

One owner for projects, drafts and snapshots in both editions: the SQLite control plane.
No mirror, no double write, no reconciliation. The legacy run/task/incident ledger is gone.

## Non-goals

- Removing the global DuckDB file. After this change it still holds `project_layers_manifest`
  (live) and the frozen `projects`/`project_config_snapshot`/`runs`/`tasks`/`incidents`
  tables. Moving the manifest to the plane (its repository already exists there and is
  contract-tested) and deleting `global.duckdb` with `_GLOBAL_LOCK` is the follow-up release.
- Dropping tables. Every frozen table (the ledger's and the old project tables) is dropped in
  the follow-up release, in one destructive migration per edition, together with the import
  code. This release only stops using them, so it passes `deploy/migration_lint.py` with no
  destructive approval, and one release holds the whole destructive step instead of two.
- Moving the control plane to Postgres in the server edition (ADR 0008 D3: when the API goes
  multi-worker).

## Decisions

**D1. The plane is the only project store.** Every read and write of a project, draft or
snapshot goes to `SqliteControlPlane.project_config`. The DuckDB and Postgres
`ProjectConfigRepository` implementations and `GlobalBackend.project_config` are deleted.
`mirror_snapshot` is deleted.

**D2. The plane is a required dependency.** `create_app(backend, *, control_plane, ...)`
takes it as a required keyword; `get_control_plane(request)` returns `SqliteControlPlane`,
never `None`. Every service that reads projects takes the plane as a required constructor
argument (`AccountDeletionService`, `MaintenanceService`, built-in examples, the phase thunk
factories). There is no partial app without one.

**D3. Postgres keeps a project anchor, written by the privileged role.** About 25 Postgres
tables reference `projects(id)`, curated tables are partitioned per project (0011), and
row-level security is keyed on `projects.owner_id` (0006:73-90; its WITH CHECK refuses a
write with no principal or for another owner). One port, one method:

```python
class ProjectAnchor(Protocol):
    def ensure(self, record: ProjectRecord) -> None: ...
```

Postgres: `INSERT … ON CONFLICT (id) DO UPDATE SET codename, name, owner_id` on the existing
`projects` table plus `create_project_partitions(conn, id)`, in one transaction (draft and
origin columns stay NULL from now on). DuckDB: a no-op (per-project files reference no global
row). The port lives on the **maintenance backend** (`StorageManager.open_maintenance_backend()`,
`app.state.maintenance_backend`), whose owner role is not subject to row-level security, so
startup, CLI tools, the background reconciler, admins and transfers all write it the same way.
Owner changes (transfer, adoption) call `ensure` again. Deletion needs no anchor call:
`delete_project_data` (0024) already removes the Postgres `projects` row in `global_records`.

Callers write the plane first, then `ensure`. Every project-creating path calls it (draft PUT
with `create_if_absent`, template, duplicate, built-in example clone, upload migration), and
workflow start calls it again after the workflow row commits, so a crash between the two
writes heals on the next run.

**D4. A project with an active deletion is invisible.** Today the deletion's first stage
removes the global row, which is what hides the project. Under D1 the plane row must stay
until the last stage (`assert_not_busy` and the deletion ledger read the plane). So the
plane's project reads (`get_project`, `list_projects`, `list_projects_for_owner`,
`get_draft`, `find_project_from_template`, `find_instantiation`) exclude a project with a
`project_deletion_operation` row whose stage is in `ACTIVE_DELETION_STAGES`
(`storage/interfaces/deletion.py`: everything but `done` and `failed`). A terminally
`failed` deletion makes the project visible again, so the owner can retry it and account
deletion still finds it. Not filtered: the codename collision check (a new `x` while `x` is
being deleted becomes `x_2`, as for any taken codename) and the deletion's `verified` check,
which uses an unfiltered existence query.

Workflow start and deletion are serialised in the plane: the workflow row is created in the
same plane transaction as a check that no active deletion exists for the project (refused
with `UnknownProjectError` → 404), and the anchor `ensure` runs only after that commit.

**D5. Backends stop checking project existence.** `delete_project`, `reset_project`,
`delete_indicator_results`, `delete_all_indicator_results` and `verify_project_absent` in
both backends call `project_config.get_project` today. Existence becomes the caller's check
(the route or service, which has the plane). `verify_project_absent` checks the Postgres
`projects` row and the directories (DuckDB); the deletion's `verified` stage also checks the
plane row is gone. The DuckDB global `delete_project_records_if_present` stops touching the
frozen project tables (the import never runs again, so a frozen row cannot come back). The
inline delete path in `routes/projects.py:493-505`, used when no deletion service is wired,
is deleted: D2 makes the service always present.

**D6. The legacy ledger code goes.** Deleted: `RunRepository`, `TaskRepository`, their
DuckDB and Postgres implementations, `IncidentCompletionMixin`, `RunTaskBackend`, the global
incident repositories, `GlobalBackend.run`/`.task`/`.incident` and its
`OrchestrationProgressBackend` base, startup reconcile of runs/tasks, the diagnostics
fallback, and every statement that deletes, counts or copies `runs`/`tasks`/`incidents`
(delete/reset/verify/purge, `_PROJECT_TABLES_CHILD_FIRST`, `ghsci_server/migrate.py`). The
Postgres SQL functions in 0024 that delete those rows keep doing so until the tables go
(harmless on empty tables). Kept: the progress protocols the executor writes through
(`RunProgressWriter`, `TaskProgressWriter`, `RunRow`, `TaskRow`, `TaskWrite`, `RunStatus`,
`RunKind`, `TaskStatus`, `TaskKind`, `OrchestrationProgressBackend`). The incident routes
read the plane. The Postgres busy guard (`storage_postgres/backend.py:295-330`, a `runs`
query nothing feeds) is replaced by a check in the deletion service before `global_records`:
a non-terminal workflow for the project in the plane raises `ProjectInUseError`, which the
service already parks as `blocked` (`api/deletion_service.py:221,419-421`). DuckDB keeps its
file claim as well.

**D7. Existing projects are imported once, by whichever process opens the plane first.**
`StorageManager.open_control_plane()` runs `import_global_projects(global_backend, plane)`
before returning the plane, so the API, the CLI tools (`ghsci.auth.*`, `scripts/*`) and
`ghsci_server/migrate.py` all see imported projects before their first read or write. A
marker table (`control_plane_import(name TEXT PRIMARY KEY, completed_at TEXT NOT NULL)`,
`control_sqlite/0014_control_plane_import.sql`) makes it run once. The import:

- runs in **one plane transaction** with the marker set inside it: all or nothing, so an
  interrupted import leaves the plane as it was and the next process redoes it, and unique
  indexes are only checked against the final state of each row;
- **fails closed**: an error propagates and the process does not start (an empty plane would
  read as "every project is gone"; `gtfs_link_keys.move_out` would then drop every sealed key);
- takes the global store's values for a project the plane already mirrors (they were the
  truth), including owner, draft, codename and template origin (`origin_template_id`,
  `_version`, `_hash`), creation idempotency key and fingerprint;
- inserts snapshots by id when absent (workflow rows reference them by id);
- deletes plane project rows the global store does not have: those are mirror leftovers of
  projects whose deletion removed the global row and stopped before `control_records`;
- reads drafts after the global store's own migrations ran (DuckDB global 0002-0004,
  Postgres 0025), so they carry the pinned defaults;
- writes nothing to Postgres: the anchor is the existing row.

The global backends expose the rows through one read-only method,
`export_projects() -> list[ProjectExport]`, deleted in the follow-up release with the tables.
Future draft migrations are written against the plane (`migrations/v1/control_sqlite`).

**D8. Owner transfer and adoption write the plane, then `ensure` the anchor.** The transfer
ledger (`ownership_transfer_operation` in the plane) keeps its persisted state values, because
the column's CHECK lists them (`control_sqlite/0005_project_isolation.sql:55-58`) and a
transfer may be in flight across the deploy. Their meaning changes: `duck_updated` is "owner
and draft written to the plane", `mirrored` is "anchor ensured". The `TransferState`
docstring says so.

**D9. The DuckDB-to-Postgres port reads projects from the plane.** `ghsci_server/migrate.py`
lists project ids from the plane, calls `ensure` on the target Postgres for each instead of
copying `projects` and `project_config_snapshot`, and copies the remaining project data as
today. The plane file is carried over unchanged (it is the same file in both editions).

## What stays as is

- The plane schema for projects and snapshots: it already has every column, index and the
  idempotency key the global stores have (`control_sqlite/0001_control_plane.sql:23-95`),
  plus real foreign keys with `ON DELETE CASCADE`. The global stores' `owner_id` length CHECK
  (`= 36`) is not added: SQLite cannot add a CHECK without rebuilding a table five others
  reference, and owner ids only come from the identity store's UUIDs.
- The deletion ledger and its stage names; `global_records` now means "manifest and Postgres
  data", and `control_records` "the plane row and its cascade".
- `project_layers_manifest` stays on the global store (non-goal).
- Backups: `global.sqlite` is already in the hourly backup and Litestream
  (`auth/backup.py:93-100`, `docs/DEPLOY.md:1010,1563`); only the docs' reason changes.

## Risks

- **Rollback loses post-cutover work.** The previous release reads the frozen global tables,
  so rolling back after this one runs drops every project created and every draft saved
  since. CHANGELOG and `DEPLOY.md` say so; a rollback needs the pre-deploy backup.
- **Test churn.** About 48 test files build an app, about 87 call `.project_config.`, and
  about 18 run the orchestrator on a real global backend's `runs` table. All of it is
  mechanical, through shared seams: `tests/_support/workflow_plane.py`,
  `tests/_support/backends.py::open_project`, and a progress double for the orchestrator.
- **A crash between plane write and anchor write (Postgres).** Heals at the next workflow
  start (D3); until then the project's data cannot be written, the same state as a project
  that never ran.
