# 26. The control plane owns projects; the legacy run ledger is removed

- **Status:** Accepted — 2026-12-13 (option A of the 2026-12-13 architecture review, chosen by the owner).
  Follow-up shipped 2026-12-14: the frozen tables and the one-time import are gone (see "Follow-up" below).
- **Deciders:** Rossano (owner)
- **Related:** `docs/superpowers/specs/2026-12-13-control-plane-owns-projects-design.md` (the design);
  [ADR 0003](0003-server-owned-project-workflow.md) (the control plane and the workflow cutover);
  [ADR 0007](0007-two-editions-duckdb-and-postgis.md), [ADR 0008](0008-server-edition-first-cloud-compatible.md) (editions).

## Context

ADR 0003 moved execution into the SQLite control plane but left projects where they were: the global
store (DuckDB, or Postgres in the server edition) stayed authoritative and the plane kept a one-way
mirror so workflow rows had a foreign-key target. The mirror is copied lazily at workflow start and
eagerly at template instantiation, written twice on transfer and adoption, reconciled with its own
error type, and deleted in a separate stage. Readers pick a side: the admin page reads the global
store because the mirror is lazy. It has drifted (rows without an owner, a snapshot never copied).
The same 17-method repository exists three times, about 1,950 lines.

The global `runs`, `tasks` and `incidents` tables have had no writer since the cutover. They are
kept alive by readers only, and three incident routes still read the global table, so they miss
every incident a workflow records.

## Decision

1. **The control plane is the only store of projects, drafts and snapshots,** in both editions. The
   global stores' project repositories and the mirror are deleted. The plane is a required dependency
   of the app and of every service that reads projects.
2. **Postgres keeps a project anchor** (`id`, `codename`, `name`, `owner_id` in its `projects` table; the Follow-up below shrank it to `id`, `owner_id`, `created_at`)
   through a one-method `ProjectAnchor` port (`maintenance_backend.project_anchor.ensure(record)`) written by the privileged role, because its data tables reference `projects(id)` and row-level
   security is keyed on `owner_id`. DuckDB's anchor is a no-op: per-project files reference nothing.
   The plane is written first; the anchor write is idempotent and repeated at workflow start. The DuckDB-to-Postgres port (`ghsci_server.migrate`) writes each project's anchor inside that project's copy transaction and must be run with the owner/maintenance DSN, not `ghsci_app`.
3. **A project with an active deletion is invisible** in every plane read, so the deletion
   ledger keeps the plane row until its last stage, as it does today. A failed deletion makes the project visible again.
4. **The legacy run, task and incident ledger code is removed**; its tables are dropped in the following release with the old project tables. The progress
   protocols the executor writes through stay. Incident routes read the plane. Deletion parks while
   the plane has a non-terminal workflow for the project.
5. **Existing projects are imported once**, by the first process that opens the plane, in one transaction that fails closed,
   behind a marker; the old project tables are dropped in the following release together with the
   import.

### Approaches considered

| Approach | Why not |
|---|---|
| **B. The global store owns; the plane keeps ids only** | Smaller, but two databases still hold project rows, deletion stays two-step, the template idempotency check still spans both, and the global DuckDB lock stays. It shrinks the repair code instead of removing it. |
| **Move the control plane to Postgres in the server edition now** | ADR 0008 D3 ties that to the multi-worker API. Nothing needs it yet. |

## Consequences

- About 1,250 lines of project repository code, the mirror bookkeeping and about 1,100 lines of
  legacy ledger code go. Project and workflow rows share one transaction and one cascading delete.
- The global DuckDB file is left holding only the layers manifest and, until the next release, the
  imported project tables. The follow-up moves the manifest and removes `global.duckdb` and
  `_GLOBAL_LOCK` from the community edition.
- `global.sqlite` now holds every user's projects. It is already in the hourly backup and in
  Litestream; losing it now loses projects, not just workflow history.
- A crashed or orphaned workflow parks the project's deletion until the startup reconciler marks it
  terminal: deletion refuses while the plane holds a non-terminal workflow for the project.
- Pre-cutover run history and incidents are discarded, as ADR 0003 D3 already allowed.
- Rolling back to the previous release loses projects and drafts created or saved since: the old
  code reads the frozen global tables. A rollback needs the pre-deploy backup.

## Follow-up

The next release dropped what this ADR left frozen: the DuckDB `projects`, `project_config_snapshot`,
`runs`, `tasks` and `incidents` tables (`global.duckdb` keeps only `project_layers_manifest`), the
Postgres `runs`, `tasks`, `incidents` and `project_config_snapshot` tables with their enum types, and the
one-time import with its `control_plane_import` marker. The Postgres `projects` anchor keeps only `id`,
`owner_id` and `created_at`. A deployment that skipped the import release loses its pre-ADR-0026 projects.
Rolling back past that release needs a database restore, not a symlink flip.
