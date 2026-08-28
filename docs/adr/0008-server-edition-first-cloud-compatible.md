# 8. Server edition first, cloud-compatible by construction

- **Status:** Accepted — 2026-08-28 (implemented: the server edition overlay
  registers the adapter, D1 single-schema layout shipped in migrations
  0001–0004; the deferred queue backend keeps its port, per this decision)
- **Date:** 2026-08-24
- **Deciders:** Rossano (owner)
- **Design reference:** [`docs/architecture/v2/README.md`](../architecture/v2/README.md)
- **Related:** ADR 0005 (single-worker API — names the in-process state below),
  ADR 0007 (two editions from one repository)

## Context

ADR 0007 committed to two editions, and `docs/architecture/v2/README.md` designs
the second as a multi-tenant SaaS: Postgres with row-level security, Redis
Streams, object storage, a Postgres-backed job queue, per-tier quotas.

The near-term deployment target is not that. It is a **managed single server** —
the machine already running the application — with cloud hosting as a later step.

Most of the cloud design is therefore not a requirement yet, and building it now
would be inventing requirements. But that is only half the question, and the two
halves have opposite economics:

- **Deferring infrastructure is cheap.** Every deferred component already has a
  port (`RunLauncher`, `EventPublisher`, `CancellationSignal`, the storage
  registry) or depends on exactly one decision below. Adding it later is an
  adapter, not a migration.
- **Baking in single-machine assumptions is expensive.** A shape chosen in the
  schema, or a value written into thousands of rows, is undone by a data
  migration under a running service — not by writing an adapter.

This ADR separates the two, so that "we are not doing cloud yet" never becomes
"we made cloud expensive".

Two things already favour us, verified in the code rather than assumed:
`projects.owner_id TEXT CHECK (length = 36)` exists with owner-scoped unique
indexes (`migrations/v1/global/0001_orchestration.sql`), so the tenancy column is
present and enabling row-level security later is a migration and a policy rather
than a reshape; and identity sits behind `IdentityRepository`, so its store can be
swapped without touching callers.

## Decision

Target the managed server. Defer cloud infrastructure. Take these four decisions
now, because each is nearly free today and a data migration later.

**D1 — Shared schema keyed by `project_id`. Never a database or schema per
project.** The DuckDB edition keeps one file per project because that is what an
embedded engine gives. A Postgres adapter mirroring it would put multi-tenancy
behind a migration across every project's data, and row-level security has nothing
to attach to. Shared tables cost nothing extra on one server. **This is the only
genuinely one-way decision here.**

**D2 — A stored asset location is a relative key resolved through a locator, never
an absolute filesystem URI.** Today `file_asset.storage_uri` holds
`destination.resolve().as_uri()` and `str(path)` — an absolute local path baked
into every row. Object storage later would mean rewriting every row *and* every
reader. One indirection now, while the table is small; a migration under load
otherwise. **Deliver this in P1 as written, not after it.**

**D3 — Coordination state moves into the database when the API goes multi-worker.
It does not stay in-process.** ADR 0005 names them: `MaintenanceCoordinator`
leases, the `DbExecutionGate` semaphore, `WorkerSupervisor.is_tracked()`,
cancellation flags. These break at two workers *on one machine*, so they are hit
the moment the concurrency win is taken — and putting that state in Postgres then
serves cloud at no extra cost.

**D4 — Identity stays in SQLite for now.** ADR 0005's reasoning holds on a single
machine, and `IdentityRepository` makes moving it cheap. The constraint this adds
is narrow: do not add *new* stores that assume a local filesystem.

## Explicitly deferred

Redis Streams, a Postgres-backed job queue, an object-storage backend, per-tier
quotas and fairness, and enabling row-level security. Each has a port already or
depends only on D1/D2. None may be built before something needs it.

## Consequences

- P1 is substantially smaller than v2 §7 describes: a Postgres adapter and the
  coordination changes, with no cloud services at all.
- The value of Postgres on the managed server is **not** multi-tenancy. It is
  removing the single-writer ceiling — `_GLOBAL_LOCK` serialising every DuckDB
  read as well as every write, and the ~15 minutes a project is unreadable
  mid-apply (ADR 0005).
- D2 adds an indirection to a path that does not need one today. That is the
  point, and it should not be optimised away by a later reader who sees only the
  single-machine case.
- The edition is named `server`, not `cloud`: it is what it is today, and the name
  stays accurate if hosting changes later.
- Licensing of the overlay tree (v2 §6 raises open-core) is **not** decided here.
  While the overlay registers nothing, it does not arise.

## Revisit conditions

- The deployment target stops being a single managed server. D1–D3 are what should
  make that a change of adapters rather than a change of shape; if any of them
  turns out not to, that failure is the interesting finding and belongs in a new
  ADR rather than a workaround.
- D2 proves impractical for a reason not visible today, at which point object
  storage should be re-costed honestly before it is promised.
