# PostgreSQL runtime roles

The server has two explicit backend dependencies and one offline schema owner.
DuckDB and SQLite responsibilities are unchanged. This is an opt-in restricted
deployment profile; existing owner deployments keep their current behavior.

## Credentials and startup

| Process/dependency | Credential | Authority |
| --- | --- | --- |
| Offline schema migrator | Schema owner | Apply and verify immutable migrations |
| API request backend / computation worker | Member of `ghsci_app` | Principal-scoped DML; narrow authorized lifecycle functions |
| Trusted background/admin backend | Member of `ghsci_maintenance` | Deployment-wide DML and fixed maintenance functions, no ownership/arbitrary DDL |

Provision logins and passwords through the operator's secret mechanism. Keep
application and maintenance credentials distinct. Neither runtime login may be
superuser, BYPASSRLS, CREATEROLE, CREATEDB, a deployment-table owner, a role able to
assume one, or a member of privileged server-file/global-data roles. Do not grant
the application role membership in the maintenance role. Use password/peer
authentication appropriate to the host; trust authentication in isolated tests
is not a production recommendation.

Migration 0024 creates the maintenance role if absent but does not set passwords
or alter an existing cluster role. A migrator without CREATEROLE needs the role
provisioned beforehand, just as the existing application role does. Privileges
are scoped by grants, but these role groups are cluster-global; independently
trusted installations need separate role/cluster boundaries.

Run schema migration with the API/workers drained and stopped, using the new
release's locked Python environment. Supply its credential only to this command:

```sh
python -m ghsci_server.tools.migrate --dsn-env GHSCI_MIGRATION_DSN --schema ghsci
```

The secret value must come from a protected environment/secret provider, never
argv or committed files. This command applies schema migrations; the existing
`ghsci_server.migrate` command instead imports DuckDB project data and is not an
equivalent operation. Follow the existing backup/restore requirements before
migration. Do not repair checksum drift by disabling verification or editing
applied files.

Preserve role/ACL provisioning and the secret configuration alongside the data
backup. A database-only dump is not a complete application recovery artifact.
Keep the previous configuration for rollback: a release predating these settings
cannot consume the restricted profile unchanged. Follow a qualified rollback
procedure rather than silently falling back to owner credentials.

The service's restricted profile is:

```dotenv
GHSCI_EDITION=server
GHSCI_STORAGE__BACKEND=postgres
GHSCI_STORAGE__RUNTIME_ROLE=application
GHSCI_STORAGE__MIGRATE_ON_START=false
# GHSCI_STORAGE__DSN: application login, supplied by the secret provider
# GHSCI_STORAGE__MAINTENANCE_DSN: maintenance login, supplied separately
```

Do not put the schema-owner credential or `GHSCI_MIGRATION_DSN` in the service's
environment. Leave `GHSCI_STORAGE__APP_DSN` unset in this profile. Enforce the
existing authentication configuration; anonymous requests have no principal and
therefore see no project rows. Both backends must pass startup role and migration
checks. Missing/stale/unverified migration entries refuse startup without DDL;
entries newer than the release are accepted, which is what a rollback leaves.

For compatibility, `runtime_role=owner` and `migrate_on_start=true` preserve the
old bootstrap behavior. The older `app_dsn` split is still accepted with a
maintenance DSN; worker transport removes its bootstrap credential. That profile
still retains the owner credential in the API and is not full separation.

Under `runtime_role=owner` without `app_dsn` the API's login owns the tables, and
the row security policies do not apply to their owner. With sign-in on, startup
writes an error line that says so (logger `ghsci.api.startup`); it does not stop.

## Resource and behavior checks

Budget the request pool, a maintenance pool capped at two connections, and each
worker's existing pool. Do not infer
server-wide memory or connection capacity from one successful request. No memory,
timeout, engine-version or query-plan tuning is introduced here.

Before activation, verify real non-owner logins, owner/outsider/missing-principal
worker behavior, creation, populated reset/delete, idempotent deletion,
transaction rollback, publication/statistics and administrative operations.
Maintain current ownership/adoption semantics. Requests and workers receive no
automatic maintenance fallback. Endpoint authorization and maintenance leases are
still the front door to destructive operations.

Trusted services deliberately use the maintenance dependency; they must never
infer global deletion success from an application connection seeing zero rows.
Only fixed authorized functions receive DDL ownership. The migration ledger is
SELECT-only to both runtime roles. Historical migrations 0001–0023 are untouched.

## Remaining release gates

This is not a complete tenant-isolation or commercial-readiness certificate.
Review custom role memberships, functions/extensions, host access and secret
handling. Worker processes are not OS security sandboxes. Already-running-job
revocation, ownership changes concurrent with work, cross-store stale-writer
fencing and full PostgreSQL/SQLite/artifact recovery require their own tests and
operational qualification. No production role change or version upgrade is
performed automatically by this implementation.

## Implementation verification (2026-10-29)

Local verification used an isolated PostgreSQL 17/PostGIS Docker cluster with
real application and maintenance logins; the native development database was not
modified. Application logins are denied cross-project writes, global purge,
maintenance-role assumption and ledger mutation. Startup rejects elevated login
substitutes, inherited server-file access, database CREATE, direct partition
grants and ledger-write grants. Populated reset/delete, rollback, preserved
foreign keys, scoped statistics for all seven partitions and the full API factory
are covered. Child processes test owner, outsider and absent-principal writes.

- Fast tiers: 6,385 passed, 15 expected skips, 110 passing subtests.
- Integration/E2E selection: 1,112 passed, one expected skip.
- Final worker subprocess/replay selection: 24 passed.
- Final role/identity/migration-guard regressions: 26 passed.
- Ruff, formatting, strict mypy (483 source files), eight import-boundary contracts,
  migration safety and append-only checksum checks passed.

The routine full selections excluded network, slow, pipeline and scaling markers;
they are not whole-city performance or disaster-recovery certification. Focused
tests were rerun after final role and identity hardening. CI remains the PR gate.
