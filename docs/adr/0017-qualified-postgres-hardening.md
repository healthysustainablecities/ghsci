# 17. Qualify PostgreSQL changes; do not enable incomplete runtime isolation

- Status: Accepted for the bounded hardening implementation; deployment gates below remain open
- Date: 2026-10-29
- Extends: ADR 0007 (two editions), ADR 0008 (managed server first)

## Decision

Keep PostgreSQL/PostGIS, psycopg and the existing repository ports. Implement
demonstrated defects and measured optimizations, not a database/framework rewrite.
Keep all changes in one PR with reviewable commits. Do not modify applied historical
migrations or enable new production roles/versions without qualification.

1. RLS-protected partitioned parents are the only runtime DML entry point. Revoke
   direct child/default partition grants, including grants inherited from default
   privileges when creating future partitions. Parent SQL continues to work.
2. Partition creation is one schema-qualified, fixed-inventory database operation.
   The owner retains the managed-server path. Restricted callers need the existing
   principal/project authorization, cannot supply SQL/table names, and receive no
   schema CREATE or table ownership. Serialize creation on the project row and
   retain the lifecycle's child-first table lock order.
3. Baseline scenario viewport selection belongs in PostgreSQL, including removals,
   additions, bbox and total ordering before LIMIT. Reuse existing overlay rules.
   Decode only selected WKB and retain the existing full coordinate precision and
   client-side CRS transformation. Do not replace canonical/scientific geometry.
4. Keep read-only inventory and version qualification outside application startup.
   No new metrics framework, global tuning defaults, ORM or storage layer.
5. Provision a restricted login in CI's isolated cluster and require its test DSN.
   An absent or privileged substitute is an error, not a green skipped test.

## Explicit limits

Implementation follow-up: [ADR 0018](0018-explicit-postgres-runtime-roles.md)
adds explicit maintenance dependencies, worker identity propagation and offline
migration credentials. The limits below record this ADR's original scope;
cross-store fencing and full operational recovery qualification remain open.

This does NOT complete worker/system-principal authorization, privilege-separated
bootstrap, privileged project deletion/reset, ownership/adoption policy changes or
cross-store recovery/fencing. `storage.app_dsn` remains unsupported for deployments
that require the documented background lifecycle paths. Passing the catalog
preflight is not permission to enable it fleet-wide or claim commercial readiness.

PostgreSQL 18/PostGIS 3.6 are isolated qualification candidates, not an automatic
production upgrade. Keep the actual deployed versions/settings until version,
workload, cache identity and restore/rollback gates pass. Do not change backup
cluster paths ahead of the real upgrade.

## Acceptance

- Cross-project direct-partition access is refused; protected parent reads/DML and
  scoped statistics work. Missing/wrong principals cannot invoke partition DDL.
- Fresh and historical partition grants are covered; native runtime logins and
  SET ROLE callers are both tested. Function search paths/grants are explicit.
- Viewport results equal the materialized reference, including coordinate values,
  IDs, properties, selection and ordering. Benchmark repeated fresh processes.
- Security changes may be performance-neutral; no optimization is retained by
  weakening scientific equality, isolation or failure/recovery behavior.
- Remaining production gates are tracked in POSTGRES_QUALIFICATION.md, not hidden
  by the passed subset. Broader changes wait for representative evidence.
