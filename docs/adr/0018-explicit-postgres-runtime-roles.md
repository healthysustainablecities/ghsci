# 18. Explicit PostgreSQL runtime and maintenance dependencies

- Status: implementation; release qualification required
- Date: 2026-10-29
- Extends: ADR 0007, ADR 0008 and ADR 0017

## Decision

Keep the existing backend/repository interfaces and drivers. Separate credentials
and dependencies at composition, not with a universal authorization proxy or a
special principal string. No additional package, broker or database is needed.

1. Requests use an application backend. Server-owned reconciliation, publication,
   account/project deletion, administrative transfer/reset and usage collection
   receive a distinct maintenance backend. Existing endpoint authorization and
   maintenance leases remain mandatory; selecting a backend is not authorization.
2. `ghsci_maintenance` is a non-owner, non-superuser, NOBYPASSRLS role with explicit
   RLS policies. It is not granted to `ghsci_app`. A maintenance pool is bounded
   to at most two connections. Embedded and
   compatibility-owner deployments reuse their sole handle.
3. Partition creation/statistics and project reset/deletion/purge use narrowly
   scoped SECURITY DEFINER functions with fixed schemas/table inventories,
   explicit authorization, pinned search paths and non-public execution grants.
   DETACH precedes DROP; foreign keys for other projects are retained. DDL and
   row changes remain in the caller's transaction. Application callers cannot
   purge globally or clean orphaned rows without surviving ownership evidence.
4. An offline migrator receives the migration credential separately. In the
   restricted profile, startup verifies migration history read-only, including
   checksums and the complete release migration set (newer migrations are
   accepted, so a rolled-back release still works). Application and maintenance
   logins can read, but cannot rewrite, the ledger. Owner startup remains a
   compatibility mode, not a claim of privilege separation.
5. The trusted launcher resolves the actual project owner. Worker IPC carries
   that principal, runtime credentials only, and disables schema migration.
   Storage/migration credential environment variables are not inherited. Worker
   execution, its progress reader and dedicated indicator/download pools bind the principal;
   no connection/unit-of-work context is copied across threads.
6. Runtime login assertions reject administrative substitutes, ownership/schema
   CREATE, direct child-partition DML, ledger writes and known elevated role
   memberships. They do not constitute a complete audit of arbitrary functions,
   extensions or operator-installed grants.

## Compatibility and boundaries

DuckDB analytical storage, SQLite control/identity state, scientific algorithms,
HTTP shapes and historical migrations remain unchanged. Migration 0024 replaces
the obsolete Python lifecycle DDL path; it does not reset project data at deploy.
The maintenance role is trusted and deployment-wide, not a tenant-facing login.
Role groups are cluster-global: do not share them between independently trusted
installations and assume schema names provide credential isolation.

The runtime process still holds a maintenance credential because the existing
single-server architecture performs trusted background/admin work there. Workers
are separate processes, not OS sandboxes; run them only with trusted code. The
strict profile removes the migration credential from the service environment,
not merely from its pool. The compatibility profile intentionally cannot make
that stronger claim.

This decision does not implement cross-store stale-writer fencing, change
unowned-project/adoption policy, prove revocation of an already-running job,
upgrade PostgreSQL/PostGIS or qualify a complete disaster-recovery workflow.
Those gates from ADR 0017 remain explicit.

## Operator activation

See [PostgreSQL runtime roles](../architecture/POSTGRES_RUNTIME_ROLES.md).
Activation requires tested credentials, enforced authentication, reviewed host
connection budgets and a maintenance window; no local or production environment
is switched automatically by this PR.
