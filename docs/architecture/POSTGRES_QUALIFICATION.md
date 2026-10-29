# PostgreSQL/PostGIS hardening and qualification

Date: 2026-10-29. Source baseline: `226404c9` (PR #847).

## Scope and decision status

This implementation retains the current engines and ports. It adds no runtime
dependency and applies no production database upgrade, host tuning or role change.
The single PR contains only verified corrections, a measured viewport optimization,
and qualification tooling. It is NOT completion of the entire production-readiness
programme. Open gates must be resolved before claiming that broader outcome.

### Implemented

- Migration 0022 revokes restricted-role/PUBLIC DML on existing child and default
  partitions. A direct child query does not inherit parent RLS; regression tests
  demonstrated unrestricted access before the correction.
- Migration 0023 consolidates partition creation in a narrow SECURITY DEFINER
  function. Runtime callers are authorized by the existing principal/project rule;
  owner calls preserve managed single-tenant operation. It uses explicit schemas,
  a fixed table inventory, a project row lock and non-public EXECUTE. Newly created
  partitions are not granted direct runtime DML. No API schema CREATE is granted.
- CI provisions an actual restricted login on its private Unix-socket cluster.
  `GHSCI_REQUIRE_POSTGRES_APP_DSN=1` makes absent/nonfunctional/administrative
  substitute logins fail instead of silently skipping the dual-DSN tests.
- PostgreSQL scenario GeoJSON selects baseline and added rows with removals,
  spatial predicates, deterministic ordering and LIMIT in SQL. It no longer loads
  all baseline FeatureRows. Only selected WKB is converted using the existing
  projection/JSON codec. Scenario delta collections themselves are still read in
  Python; this does not promise bounded cost for arbitrarily large delta sets.
- A read-only catalog preflight records actual PostgreSQL, PostGIS, GEOS and PROJ
  versions, effective settings and deployment-scoped role/partition properties.

## Operator preflight

Use a DSN environment variable already supplied by the operator's secret mechanism.
Do not put credentials on argv or commit report output containing deployment names.

```sh
python -m ghsci_server.tools.postgres_qualification \
  --dsn-env GHSCI_QUALIFICATION_DSN --schema ghsci \
  --require-restricted --require-postgres-major 18
```

The command does not bootstrap the app, apply migrations, change settings, query
project datasets or collect SQL texts. Connections are read-only with bounded
statement/lock/connect waits. Driver failures are redacted. Exit codes: 0 means
the requested CATALOG PREFLIGHT passed, 1 means checks failed, 2 means the inventory
could not complete. Argument errors use argparse's exit code 2.

This is not a complete privilege audit, performance certificate or tenant-isolation
proof. In particular, unowned-project policies, worker authorization, deletion and
revocation behavior need separate tests. Do not infer production configuration from
the local development cluster or change its role based only on this command.

## Measured viewport improvement

Native local PostgreSQL 17.10/PostGIS 3.5.6, same medium synthetic fixture and
current code for both paths. Fixture: 4,900 cells, 29,400 sample points. Each query
returns one cell with its population observation. Ten warm rounds per case, three
fresh-process trials. Fixture setup is not timed. No remote-I/O or whole-city claim.

| Path | Per-process median milliseconds | Median of medians |
| --- | --- | --- |
| Unchanged baseline viewport | 1.278, 1.093, 1.182 | 1.182 |
| SQL-bounded scenario viewport | 2.232, 2.327, 2.500 | 2.327 |
| Materialized scenario reference | 66.660, 66.928, 64.789 | 66.660 |

The targeted scenario read is about 28.6x faster (96.5% lower median latency) in
this fixture, not a whole-workflow speedup. The reference executes the previous
materialize/filter algorithm on the same data. Every trial asserts exact result
equality. An initial SQL-only JSON conversion rounded coordinates differently;
that candidate was corrected, not accepted by relaxing the equality assertion.

Reproduce with:

```sh
GHSCI_BENCH_BACKEND=postgres GHSCI_BENCH_SCALE=medium \
  python -m pytest tests/perf/test_storage_map_reads.py \
  --benchmark-json=/absolute/path/outside-the-repo/map-reads.json
```

Declare GHSCI_TEST_POSTGRES_DSN for an isolated test database. Repeat with fresh
processes. This benchmark is not authorization to tune a production cluster.

## Engine candidates

Qualification uses separate Docker containers, 2 CPUs/2 GiB each, loopback-only
ephemeral ports and no host data volume. The host is Apple Silicon; these are
linux/amd64 images under emulation. Do not compare their absolute timings with
the native Postgres.app measurements above or infer production throughput.

| Candidate | PostgreSQL | PostGIS | Runtime GEOS / PROJ |
| --- | --- | --- | --- |
| Patched 17 comparison | 17.11 | 3.6.4 | 3.14.1 / 9.8.1 |
| 18 upgrade candidate | 18.6 | 3.6.4 | 3.14.1 / 9.8.1 |

Image identities:

- `postgis/postgis:17-3.6@sha256:1ac10b2551ba84ae05db8e7da477afcd0a3fede99bcb7705da2ee157390cb095`
- `postgis/postgis:18-3.6@sha256:4a43e3c3e5d55b9208240fc71db543b79c638766280c625a425bd0a2390989c4`

The `17-3.5` tag resolved to old 17.5/3.5.2/GEOS 3.9 libraries. It was rejected
as a fair current-major comparison rather than presented as an upgrade speedup.

Three fresh-process trials with the same medium fixture and ten warm rounds:

| Path | PostgreSQL 17.11 median of medians (ms) | PostgreSQL 18.6 median of medians (ms) |
| --- | --- | --- |
| Baseline viewport | 3.059 | 3.048 |
| SQL-bounded scenario | 8.742 | 8.531 |
| Materialized scenario reference | 69.963 | 69.882 |

These warm-read differences do not justify an engine upgrade. This comparison
does not measure cold I/O, AIO benefits, bulk computation or city-scale capacity.
Keep the deployed major until the remaining workload and operational gates pass.

## Verification evidence

- Initial 18 qualification exposed restricted-role project-creation DDL failures.
  After correction, the full PostgreSQL 18 contract/security selection passed
  1,403 tests with 14 expected skips. A final focused run including fractional
  coordinate precision and all seven historical partition-grant cases passed
  33 tests with one DuckDB-only skip.
- Native PostgreSQL/embedded fast tiers passed 6,386 tests with 15 expected skips
  and 110 passing subtests. Ruff, formatting, strict mypy (482 source files), all
  eight import-boundary contracts and migration safety checks passed.
- A PostgreSQL 17.11 custom-format logical dump of an isolated test deployment
  restored successfully into PostgreSQL 18.6. All three seeded feature rows and
  their ordered WKB hash matched (`01098e5e6200083d3595335d2589c6de`). After restore,
  the restricted role saw three rows as owner, zero as outsider, and had no direct
  child-partition DML. No production data or installed host cluster was changed.

The small restore probe does not qualify a production-sized migration, all data
domains, binary `pg_upgrade`, cross-store recovery, rollback after new writes,
backup encryption/off-host retention or the service RPO/RTO. Those gates remain.

## Remaining release gates (not silently implemented)

1. Obtain a current sanitized production inventory and a verified immutable city
   fixture. The London path recorded in the local experiment notes is absent.
   Revalidate the untracked fixture/report utilities before adopting them.
2. Complete worker/system-principal propagation, stale-writer fencing, lifecycle
   maintenance and bootstrap/runtime credential separation. Do NOT enable app_dsn
   across workers/deletion/reconciliation before those paths are covered. Project
   creation support alone does not resolve them. Preserve private/shared-project
   ownership semantics explicitly; do not silently reassign unowned data.
3. Qualify the actual release workload, scientific parity, map boundary behavior,
   concurrency, RSS/temp/WAL costs and cancellation on the chosen engine stack.
   PostgreSQL 18 AIO is a candidate, not a promise of gains for warm point queries.
4. Record computation-affecting server/library identity in the existing result and
   artifact identity scheme before adopting different native libraries. No per-row
   metadata queries or new independent cache system.
5. Benchmark larger columnar indicator inputs, bulk reconciliation and incremental
   publication only after attribution identifies their costs. Keep existing COPY,
   integrity checks, temporal history and generation invalidation. Do not introduce
   speculative staging/materialization/frameworks.
6. Derive per-process connection, memory, lock/statement and temp budgets from actual
   concurrency. Keep current settings until measured; no blind work_mem increase,
   forced query plan, extra pooler, index deletion or repartitioning.
7. Rehearse version upgrades, PostGIS extension changes, backup configuration,
   complete PostgreSQL/SQLite/artifact recovery and rollback. Use existing restore
   tooling. Preserve an independent pre-upgrade copy; do not treat a binary
   downgrade or hard-linked old cluster as a safe rollback after new writes.

Existing pilot minima remain RPO <= 1 hour and RTO <= 4 hours until an explicitly
approved service contract changes them. A running database is not a passed restore.
Do not promote this bounded implementation as full commercial readiness while
these gates remain open.
