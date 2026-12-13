# 5. Single-worker API retained; concurrent multi-worker deferred

- **Status:** Accepted — 2026-08-07
- **Date:** 2026-08-07
- **Deciders:** Rossano (owner)
- **Context for:** `docs/architecture/21_MULTI_USER.md` §8
- **Note:** Superseded in part by [ADR 0026](0026-control-plane-owns-projects.md): projects, drafts and snapshots now live in the control plane, and the global `runs`/`tasks` ledger is gone.
- **Related:** ADR 0003 (which names a second API process as a topology trigger),
  ADR 0004 (multi-user authentication)

## Context

Multi-user support (ADR 0004) raises the obvious follow-on question: can the API
serve N concurrent uvicorn workers so that more users can work at once? This ADR
records the investigation and the decision, so it is answered from evidence rather
than re-investigated each time it is asked.

The current deployment runs exactly one worker, deliberately. `Dockerfile:169-170`:
*"ONE uvicorn worker, deliberately: the API is the sole writer of the global
database, and the drain barrier's lease count lives in this process's memory."*

## Findings

**Heavy compute is already parallel.** Every analysis run executes in its own OS
subprocess (`orchestration/worker_runner.py:522-638`) with its own interpreter,
its own DuckDB instance and its own project file. Two users analysing two cities
are genuinely concurrent today. Per-user project ownership improves this further:
one user's apply can no longer lock a project another user wants to read.

**What serializes is the API process, and separate databases do not help.**
`_GLOBAL_LOCK` (`storage/duckdb/transactions.py:44`) is not a lock on a database.
It guards the DuckDB spatial extension's process-global GEOS/GDAL/PROJ state — two
*different* connections to two *different* files running spatial SQL concurrently
still race in that shared native state and trip malloc heap corruption / SIGABRT
(`transactions.py:29-37`; `threadsafe.py:12-16`: *"Per-connection isolation cannot
protect process-global native state."*). It is a crash fix, not a tuning knob.

**More processes would fix that, and are blocked by the storage engine at three
independent points**, verified against the code:

1. **Worker 2 does not boot.** `DuckdbBackend.__init__` opens `global.duckdb`
   read-write (`storage/duckdb/backend.py:375`). DuckDB permits one process
   read-write and refuses every other open; `create_app` fails at construction.
2. **Reads would 409, not queue.** `ProjectDbLease` is `flock(LOCK_EX)` per open
   file description (`storage/project_lease.py:337-348`). Worker A holding project
   P makes Worker B's *read* of P raise `ProjectDbBusy`. Under round-robin,
   ~(N−1)/N of project reads fail — 87% at 8 workers.
3. **Cross-worker data destruction.** Every first open of a project in any process
   runs `ingestion_run.reconcile_orphaned()` + `indicator_result.reconcile_orphaned()`
   — blanket `UPDATE … SET status='failed' WHERE status='running'` with no
   predicate on process, host or age (`storage/duckdb/backend.py:571-573`).
   `settings/deployment.py:134-139` already documents the consequence.

**"Read-only API workers" does not rescue it.** The API writes on GET routes:
`GET /projects/{id}/indicators` issues `INSERT … ON CONFLICT`
(`routes/indicators.py:204-205`) and is the SPA's polling endpoint;
`GET /projects/{id}/layers` writes the global tier (`routes/layers.py:276`);
`MigrationRunner` issues `CREATE TABLE IF NOT EXISTS` on every first open. DuckDB
also forbids mixing modes across processes.

Also in-process, and therefore wrong across workers: `MaintenanceCoordinator`
leases, the `OrchestrationEventBus` cancellation flags, `DbExecutionGate`'s
semaphore, and `WorkerSupervisor.is_tracked()`.

## Decision

**Retain the single-worker API.** Ship multi-user authentication and per-user
project isolation (ADR 0004) on the current stack; do not pursue N workers now.

**Identity is stored in one dedicated SQLite file** (`data/auth.sqlite`), not a new
database server and not inside the workflow control plane — SQLite in WAL supports
concurrent readers independent of the writer, which is what a per-request session
lookup needs, while DuckDB is one-process-exclusive. Rationale for the separate
file is in ADR 0004. The per-project DuckDB files are unchanged: one identity
database, many project databases.

**Close the achievable gaps instead** (`21_MULTI_USER.md` §8.4): raise
`db_max_pending_requests` / `db_max_concurrent_execution` /
`db_admission_timeout_s`, lower `executor.indicator_workers`, add a global
`max_concurrent_applies` semaphore, and back off the frontend's workflow-state
poll when no workflow is active.

## Consequences

- Operating envelope: 5–20 registered users; ~5–10 simultaneously active;
  2–3 simultaneous applies (memory-bound, and to be enforced rather than hoped for).
- A user whose project is mid-apply loses Explore for that project for ~15 minutes.
  The UI's existing "building" state should say so.
- Nothing in ADR 0004's design makes multi-worker harder later. Authentication is
  orthogonal to the storage constraint.

## When to revisit

- **DuckDB Quack** — DuckDB's client-server protocol (released May 2026) lets
  multiple processes read and write one database, and benchmarks above PostgreSQL
  up to 8 parallel threads. **Beta in v1.5.3, breaking changes expected, production
  planned with DuckDB v2.0 in fall 2026.** The repo pins `duckdb==1.5.5`, so this
  would be a version bump rather than a migration. Open question: it addresses file
  locking, but not obviously `_GLOBAL_LOCK`. **Re-evaluate at v2.0 GA.**
- **PostgreSQL/PostGIS** — the fallback if Quack does not deliver. ADR 0003 names
  this trigger; `docs/architecture/v2/README.md` designs it for the cloud edition.
  Months of work, and not required to ship multi-user.
